from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from analysis import PartitionWindow, ReceivedPacket, ResourceSample, RunObservations, SentPacket
from analysis.metrics import analyse, delay_variation_of, loss_bursts_in, node_costs_in
from analysis.report import as_markdown
from analysis.statistics import (
    SMALLEST_SAMPLE_WORTH_SUMMARISING,
    EmptySample,
    describe,
    median_of,
    nearest_rank_percentile,
)

START = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)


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


def test_taking_a_percentile_of_nothing_is_an_error_not_a_zero() -> None:
    with pytest.raises(EmptySample):
        nearest_rank_percentile([], 0.5)
    assert median_of([]) is None


def test_a_phase_that_sent_nothing_has_no_delivery_ratio() -> None:
    observations = RunObservations(
        run_id="empty",
        plan="unit",
        environment="staging",
        started_at=START,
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

    observations = RunObservations(
        run_id="offset-clock",
        plan="unit",
        environment="staging",
        started_at=START,
        sent=sent,
        received=arrived_far_too_late,
    )

    assert analyse(observations).overall.delivered == 10, (
        "the receiver clock can be minutes off, so delivery must be decided by sequence number"
    )


def test_a_packet_is_assigned_to_a_phase_by_when_its_sender_emitted_it() -> None:
    sent = sent_every_tenth_of_a_second(300)
    survived = tuple(packet for packet in sent if packet.sent_at < at(10) or packet.sent_at > at(20))

    observations = RunObservations(
        run_id="phases",
        plan="unit",
        environment="staging",
        started_at=START,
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

    observations = RunObservations(
        run_id="backoff",
        plan="unit",
        environment="staging",
        started_at=START,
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

    observations = RunObservations(
        run_id="never-came-back",
        plan="unit",
        environment="staging",
        started_at=START,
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


def test_the_report_names_every_undefined_number_instead_of_printing_a_zero() -> None:
    observations = RunObservations(
        run_id="nothing-happened",
        plan="unit",
        environment="staging",
        started_at=START,
        windows=(PartitionWindow(repetition=1, target_node="edge", impaired_at=at(0), recovered_at=at(20)),),
    )

    report = as_markdown(analyse(observations))

    assert "n/a" in report
    assert "0.0000" not in report
    assert "nearest-rank" in report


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
    from analysis.metrics import interface_costs_in
    from analysis.observations import InterfaceSample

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


def test_a_run_without_node_samples_says_so_instead_of_omitting_the_cost() -> None:
    observations = RunObservations(
        run_id="unit",
        plan="unit",
        environment="unit",
        started_at=START,
        sent=sent_every_tenth_of_a_second(10),
    )

    report = as_markdown(analyse(observations))

    assert "unmeasured rather than low" in report, (
        "a missing cost section reads as a cost of nothing, which is the opposite of what no samples means"
    )
    assert "unmeasured rather than absent" in report


UNIT_SYMBOLS = ("%", "MiB", "B/s", "pkt/s", "s")


def observations_of_one_partition() -> RunObservations:
    sent = sent_every_tenth_of_a_second(200)
    return RunObservations(
        run_id="unit-run",
        plan="unit",
        environment="unit",
        started_at=START,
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
        resources=tuple(
            ResourceSample(
                node="edge",
                observed_at=at(index * 5),
                cpu_busy_jiffies=index * 20,
                cpu_total_jiffies=index * 500,
                memory_total_bytes=2_000_000_000,
                memory_available_bytes=1_400_000_000,
                storage_total_bytes=2_000_000_000,
                storage_free_bytes=1_600_000_000 - index * 1_000_000,
            )
            for index in range(1, 9)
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
    from analysis import figures as drawing
    from analysis.metrics import InterfaceCost, MemoryBreakdown, ProcessCost
    from analysis.statistics import describe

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
                    processes=(ProcessCost("edgecore", 1, spread, "pss"),),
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


def test_every_figure_is_written_as_its_own_file(tmp_path) -> None:
    pytest.importorskip("matplotlib")
    from analysis.figures import write_figures

    written = write_figures(analyse(observations_of_one_partition()), tmp_path / "figures")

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


def test_a_packet_sent_just_before_the_partition_is_not_counted_inside_it() -> None:
    from analysis.metrics import _delivered_per_second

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
    observations = RunObservations(
        run_id="unit",
        plan="unit",
        environment="unit",
        started_at=START,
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


def test_the_context_file_says_why_the_service_path_needs_edgemesh() -> None:
    from analysis.figures import context_of

    observations = RunObservations(
        run_id="unit",
        plan="unit",
        environment="unit",
        started_at=START,
        sent=sent_every_tenth_of_a_second(10),
    )

    context = context_of(analyse(observations))

    assert "no kube-proxy" in context, (
        "a figure of a delivery ratio means nothing to a reader who does not know that the "
        "service name only resolves because EdgeMesh proxies it"
    )
    assert "netem loss 100%" in context


def test_storage_is_reported_as_unmeasured_when_the_collector_did_not_sample_it() -> None:
    started_at = datetime(2026, 8, 25, 9, 0, tzinfo=UTC)
    observations = RunObservations(
        run_id="no-storage",
        plan="plan",
        environment="staging",
        started_at=started_at,
        resources=tuple(
            ResourceSample(
                node="edge",
                observed_at=started_at + timedelta(seconds=index * 5),
                cpu_busy_jiffies=index * 20,
                cpu_total_jiffies=index * 500,
                memory_total_bytes=2_000_000_000,
                memory_available_bytes=1_400_000_000,
            )
            for index in range(1, 9)
        ),
    )

    report = as_markdown(analyse(observations))

    assert "unmeasured rather than zero" in report, (
        "a run collected before statfs sampling existed has no storage number, and a zero would "
        "read as an empty disk"
    )


def test_the_report_says_the_storage_slope_belongs_to_the_traffic_generator() -> None:
    started_at = datetime(2026, 8, 25, 9, 0, tzinfo=UTC)
    observations = RunObservations(
        run_id="with-storage",
        plan="plan",
        environment="staging",
        started_at=started_at,
        resources=tuple(
            ResourceSample(
                node="edge",
                observed_at=started_at + timedelta(seconds=index * 5),
                cpu_busy_jiffies=index * 20,
                cpu_total_jiffies=index * 500,
                memory_total_bytes=2_000_000_000,
                memory_available_bytes=1_400_000_000,
                storage_total_bytes=1_000_000_000,
                storage_free_bytes=400_000_000 - index * 1_000_000,
            )
            for index in range(1, 9)
        ),
    )

    report = as_markdown(analyse(observations))

    assert "Read the level, not the slope" in report, (
        "the mgen packet log lands on the same filesystem, so a rising line reads as a KubeEdge "
        "cost when it is the instrument writing"
    )


def test_storage_used_is_the_size_minus_what_is_free() -> None:
    started_at = datetime(2026, 8, 25, 9, 0, tzinfo=UTC)
    samples = [
        ResourceSample(
            node="edge",
            observed_at=started_at + timedelta(seconds=index * 5),
            cpu_busy_jiffies=index * 20,
            cpu_total_jiffies=index * 500,
            memory_total_bytes=2_000_000_000,
            memory_available_bytes=1_400_000_000,
            storage_total_bytes=1_000_000_000,
            storage_free_bytes=400_000_000,
        )
        for index in range(1, 9)
    ]

    cost = node_costs_in(samples)[0]

    assert cost.storage_used_bytes is not None
    assert cost.storage_used_bytes.median == 600_000_000
    assert cost.storage_total_bytes == 1_000_000_000


def _process_samples(started_at: datetime) -> tuple:
    from analysis.observations import ProcessSample

    programs = {"edgecore": 716_800_000, "edgemesh-agent": 41_000_000, "containerd": 90_000_000}
    return tuple(
        ProcessSample(
            node="edge",
            observed_at=started_at + timedelta(seconds=index * 5),
            process=program,
            process_count=1,
            memory_bytes=bytes_used,
            metric="pss",
        )
        for index in range(1, 9)
        for program, bytes_used in programs.items()
    )


def test_the_memory_the_processes_do_not_explain_is_reported_as_its_own_share() -> None:
    from analysis.metrics import memory_breakdowns_in, node_costs_in

    started_at = datetime(2026, 8, 25, 9, 0, tzinfo=UTC)
    resources = [
        ResourceSample(
            node="edge",
            observed_at=started_at + timedelta(seconds=index * 5),
            cpu_busy_jiffies=index * 20,
            cpu_total_jiffies=index * 500,
            memory_total_bytes=2_000_000_000,
            memory_available_bytes=1_000_000_000,
        )
        for index in range(1, 9)
    ]

    breakdown = memory_breakdowns_in(_process_samples(started_at), node_costs_in(resources))[0]

    assert breakdown.attributed_bytes == 847_800_000
    assert breakdown.unattributed_bytes == 152_200_000, (
        "the node uses a gigabyte and the processes explain 848 MB, so the rest has to appear as "
        "kernel and cache rather than vanish and make the split look complete"
    )


def test_the_programs_are_ordered_by_how_much_they_use() -> None:
    from analysis.metrics import memory_breakdowns_in

    started_at = datetime(2026, 8, 25, 9, 0, tzinfo=UTC)

    breakdown = memory_breakdowns_in(_process_samples(started_at), [])[0]

    assert [process.process for process in breakdown.processes] == [
        "edgecore",
        "containerd",
        "edgemesh-agent",
    ]
    assert breakdown.unattributed_bytes is None, (
        "without a node total there is nothing to subtract from, and zero would claim the "
        "processes explain everything"
    )


def test_a_size_too_small_to_round_is_stated_as_a_bound_rather_than_zero() -> None:
    from analysis.units import MEBIBYTES

    assert MEBIBYTES.label(0.04) == "<0.1 MiB"
    assert MEBIBYTES.label(0.0) == "0.0 MiB"


def test_asking_for_fewer_decimals_keeps_the_unit() -> None:
    from analysis.units import PER_CENT

    assert PER_CENT.label(23.34) == "23.3%"
    assert PER_CENT.rounded_to(0).label(23.34) == "23%"
    assert PER_CENT.rounded_to(2).label(23.34) == "23.34%"


def test_an_axis_counting_packets_is_not_labelled_with_a_column_of_zeroes() -> None:
    pytest.importorskip("matplotlib")
    from analysis import figures as drawing

    nothing_arrived = analyse(
        RunObservations(
            run_id="unit-run",
            plan="unit",
            environment="unit",
            started_at=START,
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


def test_regenerating_a_run_leaves_no_figure_from_the_run_before(tmp_path) -> None:
    pytest.importorskip("matplotlib")
    from analysis.figures import write_figures

    stale = tmp_path / "figures" / "an-earlier-run-delivery-per-phase.png"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"an earlier run")

    written = write_figures(analyse(observations_of_one_partition()), tmp_path / "figures")

    assert not stale.exists()
    assert sorted(path.name for path in stale.parent.iterdir()) == sorted(path.name for path in written)


def test_a_node_with_too_few_samples_is_labelled_not_measured_never_zero() -> None:
    pytest.importorskip("matplotlib")
    from analysis import figures as drawing
    from analysis.metrics import NodeCost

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
    from analysis.report import as_markdown

    sent = sent_every_tenth_of_a_second(200)
    analysis = analyse(
        RunObservations(
            run_id="unit-run",
            plan="unit",
            environment="unit",
            started_at=START,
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
    observations = RunObservations(
        run_id="mixed",
        plan="unit",
        environment="staging",
        started_at=START,
        sent=sent_over_udp,
        received=received_over_tcp,
    )

    assert analyse(observations).overall.delivered == 0, (
        "mgen numbers UDP and TCP flows independently, so a TCP packet with the same flow and "
        "sequence as a lost UDP packet would otherwise be counted as its delivery"
    )


class CursorAnswering:
    def __init__(self, rows_by_query: dict[str, list[tuple]]) -> None:
        self._rows_by_query = rows_by_query
        self._last_query = ""
        self.executed: list[tuple[str, tuple[object, ...]]] = []

    def execute(self, query: str, parameters: tuple[object, ...] = ()) -> None:
        self._last_query = query
        self.executed.append((query, parameters))

    def fetchall(self) -> list[tuple]:
        return self._rows_by_query.get(self._last_query, [])


def test_a_run_with_udp_and_tcp_is_refused_until_a_protocol_is_named() -> None:
    from analysis import queries
    from analysis.queries import MixedProtocols, read_run

    cursor = CursorAnswering(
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
    from analysis import queries
    from analysis.queries import read_run

    cursor = CursorAnswering(
        {
            queries.RUN: [("unit", "staging", START, "edgemesh")],
            queries.PROTOCOLS: [("UDP",)],
        }
    )

    assert read_run(cursor, "plain").protocol == "UDP"


def test_a_run_that_sent_nothing_has_no_protocol_and_no_packets() -> None:
    from analysis import queries
    from analysis.queries import read_run

    cursor = CursorAnswering({queries.RUN: [("unit", "staging", START, "edgemesh")]})

    observations = read_run(cursor, "idle")

    assert observations.protocol is None
    assert observations.sent == ()
    assert all(query != queries.SENT for query, _ in cursor.executed), (
        "an idle run has no protocol to filter on and must not query packets with a null one"
    )
