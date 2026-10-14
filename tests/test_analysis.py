from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from analysis import figures
from analysis.metrics import (
    CLOCK_STEPPED,
    SMALLEST_SAMPLE_WORTH_SUMMARISING,
    InterfaceCost,
    MemoryBreakdown,
    NodeCost,
    analyse,
    describe,
    median_of,
    percentile,
)
from analysis.observations import (
    DnsAnswer,
    EndpointAddress,
    InterfaceSample,
    PartitionWindow,
    ProbeAttempt,
    ProcessSample,
    ReceivedPacket,
    ResourceSample,
    SentPacket,
    StateSample,
)
from analysis.queries import MixedProtocols, UnknownRun, read_run
from analysis.report import as_markdown
from conftest import START, an_observation, resource_samples


def at(second: float) -> datetime:
    return START + timedelta(seconds=second)


def sent_every_tenth(count: int) -> tuple[SentPacket, ...]:
    return tuple(SentPacket("UDP", 1, index, at(index / 10)) for index in range(count))


def delivered(packets, delay_seconds: float = 0.002) -> tuple[ReceivedPacket, ...]:
    return tuple(
        ReceivedPacket(p.protocol, p.flow, p.sequence, p.sent_at + timedelta(seconds=delay_seconds))
        for p in packets
    )


def partition(impaired: float, recovered: float, repetition: int = 1) -> PartitionWindow:
    return PartitionWindow(repetition, "edge", at(impaired), at(recovered))


def one_partition(survived, count: int = 300):
    sent = sent_every_tenth(count)
    kept = tuple(packet for packet in sent if survived(packet))
    return analyse(an_observation(sent=sent, received=delivered(kept), windows=(partition(10, 20),)))


def test_distributions_need_five_samples_percentiles_use_the_nearest_rank_and_the_median_skips_gaps() -> None:
    assert describe([1.0] * (SMALLEST_SAMPLE_WORTH_SUMMARISING - 1)) is None
    assert describe([1.0] * SMALLEST_SAMPLE_WORTH_SUMMARISING) is not None
    ordered = [float(n) for n in range(1, 11)]
    assert [percentile(ordered, f) for f in (0.5, 0.95, 0.0)] == [5.0, 10.0, 1.0]
    assert [median_of(values) for values in ([], [None, None], [None, 1.0, 2.0, 3.0])] == [None, None, 2.0]


def test_packets_match_by_protocol_flow_and_sequence_and_never_by_timestamp() -> None:
    sent = sent_every_tenth(10)
    late = tuple(ReceivedPacket("UDP", 1, p.sequence, at(9999)) for p in sent)
    over_tcp = tuple(ReceivedPacket("TCP", p.flow, p.sequence, p.sent_at) for p in sent)

    assert analyse(an_observation(sent=sent, received=late)).overall.delivered == 10
    assert analyse(an_observation(sent=sent, received=over_tcp)).overall.delivered == 0


def test_a_packet_is_assigned_to_a_phase_by_when_its_sender_emitted_it() -> None:
    outcome = one_partition(lambda p: p.sent_at < at(10) or p.sent_at > at(20)).windows[0]

    assert outcome.during.delivered == 0
    assert outcome.during.sent > 0
    assert outcome.before.delivered == outcome.before.sent
    assert outcome.after.delivered == outcome.after.sent


def test_an_outage_can_outlast_its_impairment_and_no_return_means_no_recovery() -> None:
    outcome = one_partition(lambda p: p.sent_at < at(10) or p.sent_at >= at(35), count=600).windows[0]
    never = one_partition(lambda p: p.sent_at < at(10))

    assert outcome.injected == 10.0
    assert outcome.outage == pytest.approx(25.1, abs=0.2)
    assert outcome.recovery == pytest.approx(15.0, abs=0.2)
    assert (never.windows[0].recovery, never.median_recovery) == (None, None)
    assert "never resumed" in as_markdown(never)


def test_a_packet_sent_just_before_a_partition_is_not_inside_it_and_the_phase_before_skips_the_last_one() -> (
    None
):
    just_before = SentPacket("UDP", 1, 0, at(9.5))
    alone = an_observation(
        sent=(just_before,), received=delivered([just_before], 0), windows=(partition(10, 30),)
    )
    sent = sent_every_tenth(1200)
    survived = tuple(p for p in sent if not at(10) <= p.sent_at <= at(20))
    twice = an_observation(
        sent=sent, received=delivered(survived), windows=(partition(10, 20), partition(60, 70, 2))
    )

    per_second = dict(analyse(alone).windows[0].per_second)
    second = analyse(twice).windows[1]

    assert (per_second[-1], per_second[0]) == (1, 0)
    assert second.before.sent > 0
    assert second.before.delivered == second.before.sent


def test_losses_are_counted_as_bursts_not_as_a_scatter() -> None:
    sent = sent_every_tenth(20)
    survived = tuple(p for p in sent if p.sequence not in range(5, 12))

    bursts = analyse(an_observation(sent=sent, received=delivered(survived))).loss_bursts

    assert (bursts.count, bursts.longest) == (1, 7)


def test_the_clock_offset_is_reported_apart_from_the_delay_and_a_stepped_clock_reports_no_delay() -> None:
    sent = sent_every_tenth(10)

    def received(delay):
        return tuple(
            ReceivedPacket("UDP", 1, p.sequence, p.sent_at + timedelta(seconds=delay(p))) for p in sent
        )

    offset = analyse(an_observation(sent=sent, received=received(lambda p: 55 + p.sequence / 1000)))
    stepped = analyse(
        an_observation(sent=sent, received=received(lambda p: 0.002 if p.sequence < 5 else 224))
    )

    assert offset.delay_variation.offset == pytest.approx(55.0, abs=0.001)
    assert offset.delay_variation.excess.minimum == pytest.approx(0.0, abs=1e-9)
    assert offset.delay_variation.excess.maximum == pytest.approx(0.009, abs=0.001)
    assert stepped.delay_variation.stepped
    assert stepped.delay_variation.excess is None


def jiffies(*rows: tuple[float, int, int]) -> tuple[ResourceSample, ...]:
    return tuple(
        ResourceSample("edge", at(second), busy, total, 1_000_000, 600_000) for second, busy, total in rows
    )


def test_cpu_is_a_fraction_of_the_jiffies_between_samples_and_a_backwards_counter_is_dropped() -> None:
    samples = jiffies(*((index * 10, index * 250, index * 1000) for index in range(1, 8)))
    rebooted = jiffies((0, 5_000, 20_000), (10, 10, 40))

    cost = analyse(an_observation(resources=samples)).node_costs[0]

    assert cost.intervals == 6
    assert cost.cpu.median == pytest.approx(0.25)
    assert cost.memory.median == pytest.approx(400_000)
    assert analyse(an_observation(resources=rebooted)).node_costs[0].cpu is None


def test_storage_used_is_the_size_minus_what_is_free() -> None:
    samples = resource_samples(START, storage_total_bytes=1_000_000_000, storage_free_bytes=400_000_000)

    cost = analyse(an_observation(resources=samples)).node_costs[0]

    assert (cost.storage.median, cost.storage_total) == (600_000_000, 1_000_000_000)


@pytest.mark.parametrize(
    ("storage", "phrase"),
    [
        ({}, "unmeasured rather than zero"),
        (
            {"storage_total_bytes": 10**9, "storage_free_bytes": lambda index: 4 * 10**8 - index * 10**6},
            "Read the level, not the slope",
        ),
    ],
)
def test_the_report_says_what_the_storage_number_does_and_does_not_mean(storage, phrase) -> None:
    observations = an_observation(resources=resource_samples(START, **storage))

    assert phrase in as_markdown(analyse(observations))


def test_interface_counters_become_rates_and_a_backwards_counter_is_dropped() -> None:
    samples = tuple(
        InterfaceSample("edge", "eth0", at(second), 0, 0, sent_bytes, 0)
        for second, sent_bytes in enumerate((0, 100, 300, 10, 110))
    )

    cost = analyse(an_observation(interfaces=samples)).interface_costs[0]

    assert cost.intervals == 4
    assert cost.sent is None


def process_samples() -> tuple[ProcessSample, ...]:
    programs = {"edgecore": 716_800_000, "edgemesh-agent": 41_000_000, "containerd": 90_000_000}
    return tuple(
        ProcessSample("edge", at(index * 5), program, 1, used, "pss")
        for index in range(1, 9)
        for program, used in programs.items()
    )


def test_memory_the_processes_do_not_explain_is_its_own_share_and_programs_are_ordered_by_use() -> None:
    resources = resource_samples(START, memory_available_bytes=1_000_000_000)

    breakdown = analyse(an_observation(resources=resources, processes=process_samples())).memory_breakdowns[0]
    without_node_total = analyse(an_observation(processes=process_samples())).memory_breakdowns[0]

    assert (breakdown.attributed, breakdown.unattributed) == (847_800_000, 152_200_000)
    assert [name for name, _, _ in breakdown.processes] == ["edgecore", "containerd", "edgemesh-agent"]
    assert without_node_total.unattributed is None


def attempt(second: float, *, outcome="success", responder=None, millis=None) -> ProbeAttempt:
    ip, pod = responder or (None, None)
    return ProbeAttempt(
        "sender", at(second), int(second * 1000) if millis is None else millis, outcome, pod, ip
    )


def endpoints(second: float, ready: dict[str, str]) -> StateSample:
    addresses = tuple(EndpointAddress("sender", at(second), ip, pod, True) for ip, pod in ready.items())
    return StateSample(
        "sender", "endpoints", at(second), int(second * 1000), None, endpoint_addresses=addresses
    )


def dns(second: float, answers: tuple[str, ...], millis: int | None = None) -> StateSample:
    return StateSample(
        "sender",
        "dns",
        at(second),
        int(second * 1000) if millis is None else millis,
        None,
        dns_answers=tuple(DnsAnswer("sender", at(second), answer) for answer in answers),
    )


def converged(attempts=(), states=()):
    window = PartitionWindow(1, "target", at(-5), at(0))
    return analyse(
        an_observation(windows=(window,), attempts=tuple(attempts), states=tuple(states))
    ).convergence


@pytest.mark.parametrize(
    ("listed_at", "ghost", "wrong", "unknown"),
    [(1, "ghost-pod", 1, 0), (0, "backend-a", 0, 1)],
    ids=["pod the node never listed", "no fresh endpoint view"],
)
def test_a_response_is_a_wrong_backend_or_unknown_and_never_the_recovery(
    listed_at, ghost, wrong, unknown
) -> None:
    ready = {"10.0.0.9": "good-pod"} if wrong else {"10.0.0.5": "backend-a"}

    ladder = converged([attempt(10, responder=("10.0.0.5", ghost))], [endpoints(listed_at, ready)]).ladders[0]

    assert (ladder.wrong, ladder.unknown) == (wrong, unknown)
    assert ladder.t_first_correct is None
    assert ladder.t_first_success is not None


@pytest.mark.parametrize(
    ("attempts", "expected"),
    [
        ([attempt(i / 10, outcome="failure" if 250 <= i < 260 else "success") for i in range(300)], None),
        ([attempt(i / 10) for i in range(25)], None),
        (
            [*(attempt(i / 10) for i in range(25)), attempt(20, outcome="failure")],
            pytest.approx(0.1, abs=0.05),
        ),
    ],
    ids=["failure burst before the span closes", "span shorter than the window", "window too thin to judge"],
)
def test_stability_needs_a_judged_window_that_holds_until_the_span_closes(attempts, expected) -> None:
    ladder = converged(attempts).ladders[0]

    assert ladder.t_first_success is not None
    assert ladder.t_stable == expected


def test_a_layer_that_flaps_settles_when_it_stops_flapping() -> None:
    flapping = [dns(1, ("a",)), dns(2, ("a", "b")), dns(3, ("a",)), dns(4, ("a", "b")), dns(5, ("a", "b"))]

    layers = {layer.layer: layer for layer in converged([attempt(0.5)], flapping).layers}

    assert layers["dns"].sender == pytest.approx(4.0)


def test_a_stepped_clock_blanks_what_it_measured_and_nothing_else() -> None:
    probe = converged([attempt(0.5, millis=500), attempt(1.0, millis=3000)], [dns(2, ("a",))])
    state = converged([attempt(0.5)], [dns(1, ("a",), millis=1000), dns(2, ("a",), millis=4000)])

    assert probe.ladders[0].t_first_success is None
    assert {layer.layer: layer.reason for layer in probe.layers}["dns"] is None
    assert state.ladders[0].t_first_success is not None
    assert {layer.layer: layer.reason for layer in state.layers}["dns"] == CLOCK_STEPPED


class FakeCursor:
    def __init__(self, answers: dict[str, list[tuple]]) -> None:
        self.answers, self.executed, self.rows = answers, [], []

    def execute(self, query: str, parameters: tuple = ()) -> None:
        self.executed.append((query, parameters))
        self.rows = next((rows for key, rows in self.answers.items() if key in query), [])

    def fetchall(self) -> list[tuple]:
        return self.rows


RUN_ROW = {"FROM experiment_run": [("unit", "staging", START, "edgemesh")]}


def test_a_run_needs_a_protocol_named_only_when_it_carries_two_and_an_idle_run_queries_no_packets() -> None:
    mixed = FakeCursor({**RUN_ROW, "SELECT DISTINCT protocol": [("TCP",), ("UDP",)]})
    single = FakeCursor({**RUN_ROW, "SELECT DISTINCT protocol": [("UDP",)]})
    idle = FakeCursor(RUN_ROW)

    with pytest.raises(MixedProtocols, match="\\['TCP', 'UDP'\\]"):
        read_run(mixed, "mixed")

    assert read_run(mixed, "mixed", protocol="TCP").protocol == "TCP"
    assert any(parameters == ("mixed", "SEND", "TCP") for _, parameters in mixed.executed)
    assert read_run(single, "plain").protocol == "UDP"
    assert (read_run(idle, "idle").protocol, read_run(idle, "idle").sent) == (None, ())
    assert not any(parameters[1:2] == ("SEND",) for _, parameters in idle.executed)
    with pytest.raises(UnknownRun):
        read_run(FakeCursor({}), "missing")


def test_rows_become_observations_and_state_children_attach_to_their_sample() -> None:
    cursor = FakeCursor(
        {
            **RUN_ROW,
            "FROM run_window": [(1, "edge", at(1), at(2))],
            "FROM state_sample": [("sender", "dns", at(3), 3000, None)],
            "FROM dns_answer": [("sender", at(3), "10.0.0.1"), ("sender", at(9), "10.0.0.2")],
        }
    )

    observations = read_run(cursor, "unit")

    assert observations.windows == (partition(1, 2),)
    assert observations.states[0].dns_answers == (DnsAnswer("sender", at(3), "10.0.0.1"),)


def one_partition_analysis():
    sent = sent_every_tenth(200)
    return analyse(
        an_observation(
            run_id="unit-run",
            sent=sent,
            received=delivered(sent[:50] + sent[150:]),
            windows=(partition(5, 15),),
            resources=resource_samples(
                START, storage_total_bytes=2 * 10**9, storage_free_bytes=lambda i: 16 * 10**8 - i * 10**6
            ),
        )
    )


def numbers_drawn_on(figure) -> list[str]:
    figure.canvas.draw()
    drawn = []
    for axes in figure.axes:
        labelled = [*axes.texts, *axes.get_xticklabels(), *axes.get_yticklabels()]
        drawn += [text.get_text().strip() for text in labelled]
    return [text for text in drawn if text and text.lstrip("<-")[:1].isdigit()]


def test_every_number_drawn_on_a_figure_carries_its_unit() -> None:
    analysis = one_partition_analysis()
    breakdown = MemoryBreakdown("edge", "pss", (("edgecore", 1, 1_200.0),), 4_000.0, 1_200.0, 2_800.0)
    drawings = [
        figures.delivery_timeline(analysis.windows[0]),
        figures.delivery_ratio_per_phase(analysis),
        figures.cpu_per_node(analysis.node_costs),
        figures.memory_per_node(analysis.node_costs),
        figures.cpu_over_time(analysis),
        figures.memory_over_time(analysis),
        figures.storage_over_time(analysis),
        figures.memory_per_program([breakdown]),
        figures.traffic_per_interface([InterfaceCost("edge", "eth0", 5, 1_200.0, 1_200.0, 0)]),
    ]

    for figure in drawings:
        for number in numbers_drawn_on(figure):
            assert number.endswith(("%", "MiB", "B/s", "pkt/s", "s")), number


def test_a_unit_label_states_a_bound_below_its_precision_and_keeps_its_symbol() -> None:
    assert figures.unit_label(0.04, figures.MEBIBYTES) == "<0.1 MiB"
    assert figures.unit_label(0.0, figures.MEBIBYTES) == "0.0 MiB"
    assert figures.unit_label(23.34, figures.PER_CENT) == "23.3%"
    assert figures.unit_label(23.34, figures.PER_CENT_WHOLE) == "23%"
    assert figures.unit_label(23.34, figures.PER_CENT_HUNDREDTHS) == "23.34%"


def test_an_empty_count_axis_repeats_no_label_and_an_unmeasured_node_is_not_drawn_as_zero() -> None:
    sent = sent_every_tenth(200)
    nothing_arrived = analyse(an_observation(run_id="unit-run", sent=sent, windows=(partition(5, 15),)))
    timeline = figures.delivery_timeline(nothing_arrived.windows[0])
    unmeasured = figures.cpu_per_node([NodeCost("edge-3", 2, None, None, 1_000.0, None, None)])
    timeline.canvas.draw()
    unmeasured.canvas.draw()
    labels = [text.get_text() for text in timeline.axes[0].get_yticklabels()]
    drawn = [text.get_text() for text in unmeasured.axes[0].texts]

    assert labels == sorted(set(labels), key=labels.index)
    assert not [label for label in labels if label.startswith("-0")]
    assert "n/a" in drawn
    assert not [text for text in drawn if text.startswith("0")]


def test_every_figure_is_written_beside_the_report_and_nothing_older_survives(tmp_path) -> None:
    stale = tmp_path / "figures" / "an-earlier-run-delivery-per-phase.png"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"an earlier run")
    analysis = one_partition_analysis()

    written = figures.write_figures(analysis, tmp_path / "figures")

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
    assert written[-1].read_text() == as_markdown(analysis)
    assert not stale.exists()
    (tmp_path / "figures" / "notes.txt").write_text("keep")
    with pytest.raises(figures.DestinationRefused):
        figures.write_figures(analysis, tmp_path / "figures")
    assert (tmp_path / "figures" / "notes.txt").read_text() == "keep"
