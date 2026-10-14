from __future__ import annotations

import re
from dataclasses import fields
from datetime import datetime, timedelta

import pytest
from analysis import (
    PartitionWindow,
    ReceivedPacket,
    ResourceSample,
    RunObservations,
    SentPacket,
    queries,
)
from analysis import (
    figures as drawing,
)
from analysis.convergence import (
    CLOCK_STEPPED_DURING_THE_RUN,
    derive_convergence,
)
from analysis.figures import write_figures
from analysis.metrics import (
    InterfaceCost,
    MemoryBreakdown,
    NodeCost,
    ProcessCost,
    _delivered_per_second,
    analyse,
    delay_variation_of,
    interface_costs_in,
    loss_bursts_in,
    memory_breakdowns_in,
    node_costs_in,
)
from analysis.observations import (
    DnsAnswer,
    EndpointAddress,
    InterfaceSample,
    ProbeAttempt,
    ProcessSample,
    StateSample,
)
from analysis.queries import MixedProtocols, read_run
from analysis.report import as_markdown
from analysis.statistics import (
    SMALLEST_SAMPLE_WORTH_SUMMARISING,
    describe,
    median_of,
    nearest_rank_percentile,
)
from analysis.units import MEBIBYTES, PER_CENT, PER_CENT_HUNDREDTHS, PER_CENT_WHOLE, unit_label
from conftest import START, AnsweringCursor, an_observation, resource_samples


def at(second: float) -> datetime:
    return START + timedelta(seconds=second)


def sent_every_tenth_of_a_second(count: int, first_sequence: int = 0) -> tuple[SentPacket, ...]:
    return tuple(
        SentPacket(
            protocol="UDP", flow=1, sequence=first_sequence + index, sent_at=at(index / 10), size_bytes=1024
        )
        for index in range(count)
    )


def delivered(packets: tuple[SentPacket, ...], delay_seconds: float = 0.002) -> tuple[ReceivedPacket, ...]:
    return tuple(
        ReceivedPacket(
            protocol=packet.protocol,
            flow=packet.flow,
            sequence=packet.sequence,
            received_at=packet.sent_at + timedelta(seconds=delay_seconds),
        )
        for packet in packets
    )


def test_a_distribution_below_the_minimum_sample_is_not_summarised() -> None:
    just_under = [1.0] * (SMALLEST_SAMPLE_WORTH_SUMMARISING - 1)
    assert describe(just_under) is None
    assert describe([*just_under, 1.0]) is not None


def test_percentiles_use_the_nearest_rank() -> None:
    ordered = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0]
    assert nearest_rank_percentile(ordered, 0.50) == 5.0
    assert nearest_rank_percentile(ordered, 0.95) == 10.0
    assert nearest_rank_percentile(ordered, 0.0) == 1.0


def test_the_median_of_nothing_is_none_not_a_zero_and_unmeasured_entries_are_skipped() -> None:
    assert median_of([]) is None
    assert median_of([None, None]) is None
    assert median_of([None, 1.0, 2.0, 3.0]) == 2.0


def test_a_phase_that_sent_nothing_has_no_delivery_ratio() -> None:
    observations = an_observation(
        windows=(PartitionWindow(repetition=1, target_node="edge", impaired_at=at(0), recovered_at=at(20)),),
    )

    outcome = analyse(observations).windows[0]

    assert outcome.during.delivery_ratio is None, (
        "a ratio of zero would claim total loss, and nothing was sent to lose"
    )


def test_packets_are_matched_by_sequence_and_not_by_timestamp() -> None:
    sent = sent_every_tenth_of_a_second(10)
    arrived_far_too_late = tuple(
        ReceivedPacket(protocol="UDP", flow=1, sequence=packet.sequence, received_at=at(9999))
        for packet in sent
    )

    observations = an_observation(sent=sent, received=arrived_far_too_late)

    assert analyse(observations).overall.delivered == 10, (
        "the receiver clock can be minutes off, so delivery must be decided by sequence number"
    )


def test_a_packet_is_assigned_to_a_phase_by_when_its_sender_emitted_it() -> None:
    sent = sent_every_tenth_of_a_second(300)
    survived = tuple(packet for packet in sent if packet.sent_at < at(10) or packet.sent_at > at(20))

    observations = an_observation(
        sent=sent,
        received=delivered(survived),
        windows=(PartitionWindow(repetition=1, target_node="edge", impaired_at=at(10), recovered_at=at(20)),),
    )

    outcome = analyse(observations).windows[0]

    assert outcome.during.delivered == 0
    assert outcome.during.delivery_ratio == 0.0
    assert outcome.before.delivery_ratio == 1.0
    assert outcome.after.delivery_ratio == 1.0


def test_the_observed_outage_can_outlast_the_impairment_that_caused_it() -> None:
    sent = sent_every_tenth_of_a_second(600)
    reconverged_at = at(35)
    survived = tuple(packet for packet in sent if packet.sent_at < at(10) or packet.sent_at >= reconverged_at)

    observations = an_observation(
        sent=sent,
        received=delivered(survived),
        windows=(PartitionWindow(repetition=1, target_node="edge", impaired_at=at(10), recovered_at=at(20)),),
    )

    outcome = analyse(observations).windows[0]

    assert outcome.injected_seconds == 10.0
    assert outcome.observed_outage_seconds == pytest.approx(25.1, abs=0.2)
    assert outcome.recovery_seconds == pytest.approx(15.0, abs=0.2), (
        "the tunnel stays down long after the link returns, and that gap is the result"
    )


def test_a_partition_that_never_recovers_reports_no_recovery_rather_than_zero() -> None:
    sent = sent_every_tenth_of_a_second(300)
    survived = tuple(packet for packet in sent if packet.sent_at < at(10))

    observations = an_observation(
        sent=sent,
        received=delivered(survived),
        windows=(PartitionWindow(repetition=1, target_node="edge", impaired_at=at(10), recovered_at=at(20)),),
    )

    analysis = analyse(observations)

    assert analysis.windows[0].recovery_seconds is None
    assert analysis.median_recovery_seconds is None


def test_losses_are_counted_as_bursts_not_as_a_scatter() -> None:
    sent = sent_every_tenth_of_a_second(20)
    survived = tuple(packet for packet in sent if packet.sequence not in range(5, 12))

    bursts = loss_bursts_in(sent, {packet.key: packet.sent_at for packet in survived})

    assert bursts.burst_count == 1
    assert bursts.longest_burst == 7


def test_the_clock_offset_is_reported_separately_from_the_delay_it_hides() -> None:
    sent = sent_every_tenth_of_a_second(10)
    offset = 55.0
    received = tuple(
        ReceivedPacket(
            protocol="UDP",
            flow=1,
            sequence=packet.sequence,
            received_at=packet.sent_at + timedelta(seconds=offset + packet.sequence / 1000),
        )
        for packet in sent
    )

    variation = delay_variation_of(sent, {packet.key: packet.received_at for packet in received})

    assert variation.clock_offset_estimate_seconds == pytest.approx(offset, abs=0.001)
    assert variation.excess_delay_seconds is not None
    assert variation.excess_delay_seconds.minimum == pytest.approx(0.0, abs=1e-9)
    assert variation.excess_delay_seconds.maximum == pytest.approx(0.009, abs=0.001)


def test_cpu_is_read_as_a_fraction_of_the_jiffies_between_two_samples() -> None:
    samples = tuple(
        ResourceSample(
            node="edge",
            observed_at=at(index * 10),
            cpu_busy_jiffies=index * 250,
            cpu_total_jiffies=index * 1000,
            memory_total_bytes=1_000_000,
            memory_available_bytes=600_000,
        )
        for index in range(1, 8)
    )

    cost = node_costs_in(samples)[0]

    assert cost.intervals == 6
    assert cost.cpu_busy_fraction is not None
    assert cost.cpu_busy_fraction.median == pytest.approx(0.25)
    assert cost.memory_used_bytes is not None
    assert cost.memory_used_bytes.median == pytest.approx(400_000)


def test_a_counter_that_went_backwards_is_dropped_rather_than_reported_as_negative() -> None:
    rebooted_between_samples = (
        ResourceSample(
            node="edge",
            observed_at=at(0),
            cpu_busy_jiffies=5_000,
            cpu_total_jiffies=20_000,
            memory_total_bytes=1_000_000,
            memory_available_bytes=600_000,
        ),
        ResourceSample(
            node="edge",
            observed_at=at(10),
            cpu_busy_jiffies=10,
            cpu_total_jiffies=40,
            memory_total_bytes=1_000_000,
            memory_available_bytes=600_000,
        ),
    )

    cost = node_costs_in(rebooted_between_samples)[0]

    assert cost.cpu_busy_fraction is None


@pytest.mark.parametrize(
    "phrase",
    [
        "n/a",
        "nearest-rank",
        "unmeasured rather than low",
        "unmeasured rather than absent",
        "no kube-proxy",
        "netem loss 100%",
        "matched by flow and sequence number, never by timestamp",
    ],
)
def test_the_report_names_what_it_did_not_measure_and_how_it_read_what_it_did(phrase: str) -> None:
    observations = an_observation(
        windows=(PartitionWindow(repetition=1, target_node="edge", impaired_at=at(0), recovered_at=at(20)),),
    )

    report = as_markdown(analyse(observations))

    assert phrase in report, (
        "a missing cost section reads as a cost of nothing, a zero reads as total loss, and a "
        "delivery ratio means nothing to a reader who does not know EdgeMesh proxies the service"
    )
    assert "0.0000" not in report


def test_a_stepped_clock_makes_the_run_report_no_delay_at_all() -> None:
    sent = sent_every_tenth_of_a_second(10)
    stepped_after_five = tuple(
        ReceivedPacket(
            protocol="UDP",
            flow=1,
            sequence=packet.sequence,
            received_at=packet.sent_at + timedelta(seconds=0.002 if packet.sequence < 5 else 224.0),
        )
        for packet in sent
    )

    variation = delay_variation_of(sent, {packet.key: packet.received_at for packet in stepped_after_five})

    assert variation.clock_stepped_during_the_run
    assert variation.excess_delay_seconds is None, (
        "percentiles over two clock regimes describe the step, not the network"
    )


def test_interface_counters_become_rates_and_a_backwards_counter_is_dropped() -> None:
    def sample(second: float, sent_bytes: int) -> InterfaceSample:
        return InterfaceSample(
            node="edge",
            interface="eth0",
            observed_at=at(second),
            received_bytes=0,
            received_packets=0,
            received_drops=0,
            sent_bytes=sent_bytes,
            sent_packets=0,
            sent_drops=0,
        )

    costs = interface_costs_in([sample(0, 0), sample(1, 100), sample(2, 300), sample(3, 10), sample(4, 110)])

    assert len(costs) == 1
    rates = costs[0].sent_bytes_per_second
    assert rates is None, "four intervals, one of them a counter reset, is too few to summarise"
    assert costs[0].intervals == 4


UNIT_SYMBOLS = ("%", "MiB", "B/s", "pkt/s", "s")


def observations_of_one_partition() -> RunObservations:
    sent = sent_every_tenth_of_a_second(200)
    return an_observation(
        run_id="unit-run",
        sent=sent,
        received=delivered(sent[:50] + sent[150:]),
        windows=(
            PartitionWindow(
                repetition=1,
                target_node="edge",
                impaired_at=at(5),
                recovered_at=at(15),
            ),
        ),
        resources=resource_samples(
            START,
            storage_total_bytes=2_000_000_000,
            storage_free_bytes=lambda index: 1_600_000_000 - index * 1_000_000,
        ),
    )


def numbers_drawn_on(figure) -> list[str]:
    figure.canvas.draw()
    drawn = []
    for axes in figure.axes:
        labelled = list(axes.texts) + axes.get_xticklabels() + axes.get_yticklabels()
        drawn += [text.get_text().strip() for text in labelled]
    return [text for text in drawn if text and text.lstrip("<-")[:1].isdigit()]


def test_every_number_drawn_on_a_figure_carries_its_unit() -> None:
    pytest.importorskip("matplotlib")
    spread = describe([1_000.0, 1_100.0, 1_200.0, 1_300.0, 1_400.0])
    analysis = analyse(observations_of_one_partition())
    every_figure = [
        drawing.delivery_timeline(analysis.windows[0]),
        drawing.delivery_ratio_per_phase(analysis),
        drawing.cpu_per_node(analysis.node_costs),
        drawing.memory_per_node(analysis.node_costs),
        drawing.cpu_over_time(analysis),
        drawing.memory_over_time(analysis),
        drawing.memory_per_program(
            [
                MemoryBreakdown(
                    node="edge",
                    metric="pss",
                    processes=(ProcessCost("edgecore", 1, spread),),
                    node_used_bytes=4_000.0,
                )
            ]
        ),
        drawing.traffic_per_interface(
            [InterfaceCost("edge", "eth0", 5, spread, spread, 0)],
        ),
        drawing.storage_over_time(analysis),
    ]

    for figure in every_figure:
        for number in numbers_drawn_on(figure):
            assert number.endswith(UNIT_SYMBOLS), (
                f"'{number}' is drawn on {figure.axes[0].get_title(loc='left')!r} without a unit, "
                "so a reader has to guess whether it is a percentage, a count or a size"
            )


def test_every_figure_is_written_as_its_own_file_beside_the_report_and_nothing_older(tmp_path) -> None:
    pytest.importorskip("matplotlib")
    stale = tmp_path / "figures" / "an-earlier-run-delivery-per-phase.png"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"an earlier run")
    analysis = analyse(observations_of_one_partition())

    written = write_figures(analysis, tmp_path / "figures")

    assert [path.name for path in written] == [
        "unit-run-timeline-repetition-1.png",
        "unit-run-delivery-per-phase.png",
        "unit-run-cpu-per-node.png",
        "unit-run-memory-per-node.png",
        "unit-run-storage-over-time.png",
        "unit-run-cpu-over-time.png",
        "unit-run-memory-over-time.png",
        "README.md",
    ]
    assert all(path.stat().st_size > 0 for path in written)
    readme = next(path for path in written if path.name == "README.md")
    assert readme.read_text() == as_markdown(analysis), (
        "the figures directory and the analyse command described the same run in two wordings, "
        "and only one of them can be the source a thesis cites"
    )
    assert not stale.exists()
    assert sorted(path.name for path in stale.parent.iterdir()) == sorted(path.name for path in written)


def test_a_packet_sent_just_before_the_partition_is_not_counted_inside_it() -> None:
    window = PartitionWindow(repetition=1, target_node="edge", impaired_at=at(10), recovered_at=at(30))
    just_before = SentPacket(protocol="UDP", flow=1, sequence=0, sent_at=at(9.5))
    delivered_at = {("UDP", 1, 0): at(9.5)}

    per_second = dict(_delivered_per_second(window, [just_before], delivered_at))

    assert per_second[-1] == 1, (
        "truncating a negative offset towards zero moved the half second before the "
        "impairment into the first second of it, which doubled the bar at zero"
    )
    assert per_second[0] == 0


def test_the_phase_before_a_partition_excludes_the_previous_partition() -> None:
    sent = sent_every_tenth_of_a_second(1200)
    lost_in_the_first_partition = {
        (packet.flow, packet.sequence) for packet in sent if at(10) <= packet.sent_at <= at(20)
    }
    observations = an_observation(
        sent=sent,
        received=delivered(
            tuple(
                packet for packet in sent if (packet.flow, packet.sequence) not in lost_in_the_first_partition
            )
        ),
        windows=(
            PartitionWindow(repetition=1, target_node="edge", impaired_at=at(10), recovered_at=at(20)),
            PartitionWindow(repetition=2, target_node="edge", impaired_at=at(60), recovered_at=at(70)),
        ),
    )

    second = analyse(observations).windows[1]

    assert second.before.delivery_ratio == 1.0, (
        "counting every packet since the run started puts the first partition inside the "
        "second window's baseline, which reads as a service that degrades with every cycle"
    )
    assert second.before.sent > 0


STORAGE_SAMPLED = {
    "storage_total_bytes": 1_000_000_000,
    "storage_free_bytes": lambda index: 400_000_000 - index * 1_000_000,
}


@pytest.mark.parametrize(
    ("storage", "phrase"),
    [
        pytest.param({}, "unmeasured rather than zero", id="collected before statfs was sampled"),
        pytest.param(STORAGE_SAMPLED, "Read the level, not the slope", id="storage sampled"),
    ],
)
def test_the_report_says_what_the_storage_number_does_and_does_not_mean(storage: dict, phrase: str) -> None:
    observations = an_observation(resources=resource_samples(START, **storage))

    report = as_markdown(analyse(observations))

    assert phrase in report, (
        "a run collected before statfs sampling existed has no storage number, and a zero would "
        "read as an empty disk; once sampled, the mgen packet log lands on the same filesystem, so "
        "a rising line reads as a KubeEdge cost when it is the instrument writing"
    )


def test_storage_used_is_the_size_minus_what_is_free() -> None:
    samples = resource_samples(START, storage_total_bytes=1_000_000_000, storage_free_bytes=400_000_000)

    cost = node_costs_in(samples)[0]

    assert cost.storage_used_bytes is not None
    assert cost.storage_used_bytes.median == 600_000_000
    assert cost.storage_total_bytes == 1_000_000_000


def _process_samples() -> tuple[ProcessSample, ...]:
    programs = {"edgecore": 716_800_000, "edgemesh-agent": 41_000_000, "containerd": 90_000_000}
    return tuple(
        ProcessSample(
            node="edge",
            observed_at=at(index * 5),
            process=program,
            process_count=1,
            memory_bytes=bytes_used,
            metric="pss",
        )
        for index in range(1, 9)
        for program, bytes_used in programs.items()
    )


def test_the_memory_the_processes_do_not_explain_is_reported_as_its_own_share() -> None:
    resources = resource_samples(START, memory_available_bytes=1_000_000_000)

    breakdown = memory_breakdowns_in(_process_samples(), node_costs_in(resources))[0]

    assert breakdown.attributed_bytes == 847_800_000
    assert breakdown.unattributed_bytes == 152_200_000, (
        "the node uses a gigabyte and the processes explain 848 MB, so the rest has to appear as "
        "kernel and cache rather than vanish and make the split look complete"
    )


def test_the_programs_are_ordered_by_how_much_they_use() -> None:
    breakdown = memory_breakdowns_in(_process_samples(), [])[0]

    assert [process.process for process in breakdown.processes] == [
        "edgecore",
        "containerd",
        "edgemesh-agent",
    ]
    assert breakdown.unattributed_bytes is None, (
        "without a node total there is nothing to subtract from, and zero would claim the "
        "processes explain everything"
    )


def test_a_unit_label_states_a_bound_below_its_precision_and_keeps_its_symbol_at_any_precision() -> None:
    assert unit_label(0.04, MEBIBYTES) == "<0.1 MiB"
    assert unit_label(0.0, MEBIBYTES) == "0.0 MiB"
    assert unit_label(23.34, PER_CENT) == "23.3%"
    assert unit_label(23.34, PER_CENT_WHOLE) == "23%"
    assert unit_label(23.34, PER_CENT_HUNDREDTHS) == "23.34%"


def test_an_axis_counting_packets_is_not_labelled_with_a_column_of_zeroes() -> None:
    pytest.importorskip("matplotlib")
    nothing_arrived = analyse(
        an_observation(
            run_id="unit-run",
            sent=sent_every_tenth_of_a_second(200),
            received=(),
            windows=observations_of_one_partition().windows,
        )
    )

    figure = drawing.delivery_timeline(nothing_arrived.windows[0])
    figure.canvas.draw()
    labels = [text.get_text() for text in figure.axes[0].get_yticklabels()]

    assert labels == sorted(set(labels), key=labels.index), (
        f"an all-zero count axis was labelled {labels}, which reads as several different values"
    )
    assert not [label for label in labels if label.startswith("-0")]


def test_a_node_with_too_few_samples_is_labelled_not_measured_never_zero() -> None:
    pytest.importorskip("matplotlib")
    figure = drawing.cpu_per_node(
        [NodeCost(node="edge-3", intervals=2, cpu_busy_fraction=None, memory_used_bytes=None)]
    )
    figure.canvas.draw()
    drawn = [text.get_text() for text in figure.axes[0].texts]

    assert "n/a" in drawn, (
        "a node sampled fewer than five times has no distribution; drawing a bar labelled "
        "0.00% claims the stack is free, which is a measurement the run never made"
    )
    assert not [text for text in drawn if text.startswith("0")]


def test_the_report_names_the_impairments_recovery_never_followed() -> None:
    sent = sent_every_tenth_of_a_second(200)
    analysis = analyse(
        an_observation(
            run_id="unit-run",
            sent=sent,
            received=delivered(sent[:50]),
            windows=observations_of_one_partition().windows,
        )
    )

    report = as_markdown(analysis)

    assert "never resumed" in report, (
        "a median taken only over the windows that recovered reads as the typical outcome; "
        "the windows delivery never returned from are the finding, not noise to filter out"
    )


def test_packets_with_the_same_flow_and_sequence_but_different_protocols_never_match() -> None:
    sent_over_udp = sent_every_tenth_of_a_second(10)
    received_over_tcp = tuple(
        ReceivedPacket(
            protocol="TCP",
            flow=packet.flow,
            sequence=packet.sequence,
            received_at=packet.sent_at + timedelta(seconds=0.002),
        )
        for packet in sent_over_udp
    )
    observations = an_observation(sent=sent_over_udp, received=received_over_tcp)

    assert analyse(observations).overall.delivered == 0, (
        "mgen numbers UDP and TCP flows independently, so a TCP packet with the same flow and "
        "sequence as a lost UDP packet would otherwise be counted as its delivery"
    )


def test_a_run_with_udp_and_tcp_is_refused_until_a_protocol_is_named() -> None:
    cursor = AnsweringCursor(
        {
            queries.RUN: [("unit", "staging", START, "edgemesh")],
            queries.PROTOCOLS: [("TCP",), ("UDP",)],
        }
    )

    with pytest.raises(MixedProtocols, match="\\['TCP', 'UDP'\\]"):
        read_run(cursor, "mixed")

    observations = read_run(cursor, "mixed", protocol="TCP")

    assert observations.protocol == "TCP"
    assert (queries.SENT, ("mixed", "TCP")) in cursor.executed, (
        "naming a protocol must filter the packets, not only label the report"
    )


def test_a_run_with_one_protocol_needs_no_protocol_named() -> None:
    cursor = AnsweringCursor(
        {
            queries.RUN: [("unit", "staging", START, "edgemesh")],
            queries.PROTOCOLS: [("UDP",)],
        }
    )

    assert read_run(cursor, "plain").protocol == "UDP"


def test_a_run_that_sent_nothing_has_no_protocol_and_no_packets() -> None:
    cursor = AnsweringCursor({queries.RUN: [("unit", "staging", START, "edgemesh")]})

    observations = read_run(cursor, "idle")

    assert observations.protocol is None
    assert observations.sent == ()
    assert all(query != queries.SENT for query, _ in cursor.executed), (
        "an idle run has no protocol to filter on and must not query packets with a null one"
    )


SENDER_NODE = "sender"


def probe_attempt(
    second: float,
    *,
    outcome: str = "success",
    responder: tuple[str, str] | None = None,
    sequence: int = 0,
    monotonic_millis: int | None = None,
) -> ProbeAttempt:
    ip, pod = responder if responder is not None else (None, None)
    return ProbeAttempt(
        node=SENDER_NODE,
        sequence=sequence,
        sent_at=at(second),
        monotonic_millis=int(second * 1000) if monotonic_millis is None else monotonic_millis,
        transport="tcp",
        outcome=outcome,
        failed_phase=None,
        responder_pod=pod,
        responder_ip=ip,
        responder_node=None,
    )


def endpoints_sample(
    second: float, ready: tuple[str, ...], *, node: str = "sender", pods: dict[str, str] | None = None
) -> StateSample:
    pods = pods or {}
    return StateSample(
        node=node,
        layer="endpoints",
        observed_at=at(second),
        monotonic_millis=int(second * 1000),
        error_class=None,
        endpoint_addresses=tuple(
            EndpointAddress(address=ip, pod=pods.get(ip, f"pod-{ip}"), endpoint_node=None, ready=True)
            for ip in ready
        ),
    )


def dns_sample(
    second: float,
    answers: tuple[str, ...],
    *,
    node: str = "sender",
    monotonic_millis: int | None = None,
) -> StateSample:
    return StateSample(
        node=node,
        layer="dns",
        observed_at=at(second),
        monotonic_millis=int(second * 1000) if monotonic_millis is None else monotonic_millis,
        error_class=None,
        dns_answers=tuple(DnsAnswer(address=answer) for answer in answers),
    )


def a_partition(recovered_second: float = 0.0, target: str = "target") -> PartitionWindow:
    return PartitionWindow(
        repetition=1,
        target_node=target,
        impaired_at=at(recovered_second - 5),
        recovered_at=at(recovered_second),
    )


def only_ladder(observations: RunObservations):
    convergence = derive_convergence(observations)
    assert convergence is not None
    return convergence.ladders[0]


def test_a_response_from_a_pod_the_node_never_listed_is_a_wrong_backend() -> None:
    ladder = only_ladder(
        an_observation(
            windows=(a_partition(),),
            attempts=(probe_attempt(2, responder=("10.0.0.5", "ghost-pod")),),
            states=(endpoints_sample(1, ("10.0.0.9",), pods={"10.0.0.9": "good-pod"}),),
        )
    )

    assert ladder.wrong_backend_attempts == 1
    assert ladder.t_first_correct is None, (
        "a success that reached a pod the node never listed as an endpoint is talking to the "
        "wrong backend, so it cannot count as the moment the service came back correctly"
    )
    assert ladder.t_first_success is not None


def test_a_response_with_no_fresh_endpoint_view_is_unknown_not_correct() -> None:
    ladder = only_ladder(
        an_observation(
            windows=(a_partition(),),
            attempts=(probe_attempt(10, responder=("10.0.0.5", "backend-a")),),
            states=(endpoints_sample(0, ("10.0.0.5",), pods={"10.0.0.5": "backend-a"}),),
        )
    )

    assert ladder.unknown_backend_attempts == 1
    assert ladder.wrong_backend_attempts == 0
    assert ladder.t_first_correct is None, (
        "with the newest endpoints view older than the freshness bound the node cannot say the "
        "backend was right, so the response is unmeasured rather than counted as a recovery"
    )


def test_stability_needs_the_window_to_hold_until_the_span_closes() -> None:
    attempts = tuple(
        probe_attempt(
            round(index / 10, 1), sequence=index, outcome="failure" if 250 <= index < 260 else "success"
        )
        for index in range(300)
    )

    ladder = only_ladder(an_observation(windows=(a_partition(),), attempts=attempts))

    assert ladder.t_first_success is not None
    assert ladder.t_stable is None, (
        "a failure burst inside the last window means the run was not yet stable when the span "
        "closed, so stability has no time to report rather than an early one"
    )


def test_a_span_shorter_than_the_window_reports_no_stability_rather_than_zero() -> None:
    attempts = tuple(probe_attempt(round(index / 10, 1), sequence=index) for index in range(25))

    ladder = only_ladder(an_observation(windows=(a_partition(),), attempts=attempts))

    assert ladder.t_first_success is not None
    assert ladder.t_stable is None, (
        "fewer than one window of attempts follow the first good one, so nothing confirmed the "
        "run held; a zero would claim it was stable the instant it recovered"
    )


def test_a_window_too_thin_to_judge_is_not_counted_as_bad() -> None:
    dense_and_good = tuple(probe_attempt(round(index / 10, 1), sequence=index) for index in range(25))
    lone_late_failure = probe_attempt(20, sequence=100, outcome="failure")

    ladder = only_ladder(
        an_observation(windows=(a_partition(),), attempts=(*dense_and_good, lone_late_failure))
    )

    assert ladder.t_stable == pytest.approx(0.1, abs=0.05), (
        "the single late failure sits in a window holding too few attempts to judge, so it must "
        "not be read as instability that pushes stability past the end of the run"
    )


def test_a_layer_that_flaps_settles_when_it_stops_flapping() -> None:
    flapping_then_steady = (
        dns_sample(1, ("a",)),
        dns_sample(2, ("a", "b")),
        dns_sample(3, ("a",)),
        dns_sample(4, ("a", "b")),
        dns_sample(5, ("a", "b")),
    )

    ladder = only_ladder(
        an_observation(
            windows=(a_partition(),),
            attempts=(probe_attempt(0.5),),
            states=flapping_then_steady,
        )
    )

    dns = ladder.layer("dns")
    assert dns is not None
    assert dns.sender_seconds == pytest.approx(4.0), (
        "the layer settles at the first sample every later sample agrees with, which is when the "
        "flapping stopped, not the earlier sample that happened to hold the final value once"
    )


def test_a_stepped_probe_clock_blanks_the_reconnect_times() -> None:
    ladder = only_ladder(
        an_observation(
            windows=(a_partition(),),
            attempts=(
                probe_attempt(0.5, sequence=0, monotonic_millis=500),
                probe_attempt(1.0, sequence=1, monotonic_millis=3000),
            ),
            states=(dns_sample(2, ("a",)),),
        )
    )

    assert ladder.blanked_reason == CLOCK_STEPPED_DURING_THE_RUN, (
        "the probe process's monotonic and wall clocks disagreed by more than a second, so every "
        "reconnect time measured from its attempts is untrustworthy and must be blanked"
    )
    assert ladder.t_first_success is None
    dns = ladder.layer("dns")
    assert dns is not None
    assert dns.sender_blanked_reason is None, (
        "the state sampler is a separate process with its own steady clock, so the probe's step "
        "must not blank the layer attribution the state samples carry"
    )


def test_a_stepped_state_clock_blanks_that_nodes_attribution() -> None:
    ladder = only_ladder(
        an_observation(
            windows=(a_partition(),),
            attempts=(probe_attempt(0.5, sequence=0),),
            states=(
                dns_sample(1, ("a",), monotonic_millis=1000),
                dns_sample(2, ("a",), monotonic_millis=4000),
            ),
        )
    )

    assert ladder.blanked_reason is None, (
        "the probe process kept a steady clock, so the reconnect times stay measured even though "
        "the state sampler on that node stepped"
    )
    dns = ladder.layer("dns")
    assert dns is not None
    assert dns.sender_blanked_reason == CLOCK_STEPPED_DURING_THE_RUN, (
        "the state sampler's monotonic and wall clocks disagreed by more than a second on that "
        "node, so every layer time measured on it is untrustworthy and must be blanked"
    )


def test_each_query_names_its_columns_in_the_order_of_the_dataclass_it_fills() -> None:
    filled_by = (
        (queries.SENT, SentPacket),
        (queries.RECEIVED, ReceivedPacket),
        (queries.WINDOWS, PartitionWindow),
        (queries.RESOURCES, ResourceSample),
        (queries.INTERFACES, InterfaceSample),
        (queries.PROCESSES, ProcessSample),
    )

    for query, dataclass in filled_by:
        selected = re.search(r"SELECT\s+(.*?)\s+FROM", query, re.DOTALL).group(1)
        columns = [column.split()[-1] for column in selected.split(",")]

        assert columns == [field.name for field in fields(dataclass)], (
            f"{dataclass.__name__} is built positionally from the rows of its query, so a column "
            "out of order would land in the wrong field without an error"
        )
