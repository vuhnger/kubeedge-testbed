from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from testbed.metrics import CLOCK_STEPPED, Delivery, analyse, describe, median_of, percentile
from testbed.report import as_markdown
from testbed.results import (
    FaultWindow,
    InterfaceSample,
    ProbeAttempt,
    ProcessSample,
    ReceivedPacket,
    ResourceSample,
    RunObservations,
    SentPacket,
    StateSample,
)

START = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)


def at(second: float) -> datetime:
    return START + timedelta(seconds=second)


def observe(**fields) -> RunObservations:
    return RunObservations(**{"run_id": "unit", "experiment": "unit", **fields})


def sent_every_tenth(count: int) -> tuple[SentPacket, ...]:
    return tuple(SentPacket("UDP", 1, index, at(index / 10)) for index in range(count))


def delivered(packets, delay: float = 0.002) -> tuple[ReceivedPacket, ...]:
    return tuple(
        ReceivedPacket(p.protocol, p.flow, p.sequence, p.sent_at + timedelta(seconds=delay)) for p in packets
    )


def partition(impaired: float, recovered: float, repetition: int = 1) -> FaultWindow:
    return FaultWindow(repetition, "edge", at(impaired), at(recovered))


def jiffies(*rows: tuple[float, int, int], **extra) -> tuple[ResourceSample, ...]:
    return tuple(
        ResourceSample("edge", at(s), busy, total, 1_000_000, 600_000, **extra) for s, busy, total in rows
    )


def test_distributions_need_five_samples_percentiles_use_the_nearest_rank_and_the_median_skips_gaps() -> None:
    assert describe([1.0] * 4) is None
    assert describe([1.0] * 5) is not None
    ordered = [float(n) for n in range(1, 11)]
    assert [percentile(ordered, f) for f in (0.5, 0.95, 0.0)] == [5.0, 10.0, 1.0]
    assert [median_of(values) for values in ([], [None, None], [None, 1.0, 2.0, 3.0])] == [None, None, 2.0]


def test_packets_match_by_protocol_flow_and_sequence_and_never_by_timestamp() -> None:
    sent = sent_every_tenth(10)
    late = tuple(ReceivedPacket("UDP", 1, p.sequence, at(9999)) for p in sent)
    over_tcp = tuple(ReceivedPacket("TCP", p.flow, p.sequence, p.sent_at) for p in sent)

    assert analyse(observe(sent=sent, received=late)).overall.delivered == 10
    assert analyse(observe(sent=sent, received=over_tcp)).overall.delivered == 0


def test_a_packet_is_assigned_to_a_phase_by_when_its_sender_emitted_it() -> None:
    sent = sent_every_tenth(1200)
    survived = delivered(tuple(p for p in sent if not at(10) <= p.sent_at <= at(20)))
    just_before = SentPacket("UDP", 1, 0, at(9.5))

    first, second = analyse(
        observe(sent=sent, received=survived, windows=(partition(10, 20), partition(60, 70, 2)))
    ).windows
    alone = analyse(
        observe(sent=(just_before,), received=delivered([just_before], 0), windows=(partition(10, 30),))
    )

    assert (first.during.delivered, first.during.sent > 0) == (0, True)
    assert first.before.delivered == first.before.sent and first.after.delivered == first.after.sent
    assert second.before.sent > 0 and second.before.delivered == second.before.sent
    assert (alone.windows[0].before, alone.windows[0].during) == (Delivery(1, 1), Delivery(0, 0))


def test_cpu_memory_storage_and_interface_costs_drop_a_backwards_counter() -> None:
    rows = ((index * 10, index * 250, index * 1000) for index in range(1, 8))
    steady = jiffies(*rows, storage_total_bytes=10**9, storage_free_bytes=4 * 10**8)
    rebooted = jiffies((0, 5_000, 20_000), (10, 10, 40))
    wrapped = tuple(
        InterfaceSample("edge", "eth0", at(s), 0, 0, sent, 0) for s, sent in enumerate((0, 100, 300, 10, 110))
    )

    cost = analyse(observe(resources=steady)).node_costs[0]

    assert cost.intervals == 6
    assert cost.cpu.median == pytest.approx(0.25)
    assert cost.memory.median == pytest.approx(400_000)
    assert cost.storage.median == 6 * 10**8
    assert analyse(observe(resources=rebooted)).node_costs[0].cpu is None
    interface = analyse(observe(interfaces=wrapped)).interface_costs[0]
    assert (interface.intervals, interface.sent) == (4, None)


def test_memory_the_processes_do_not_explain_is_its_own_share_and_programs_are_ordered_by_use() -> None:
    programs = {"edgecore": 716_800_000, "edgemesh-agent": 41_000_000, "containerd": 90_000_000}
    processes = tuple(
        ProcessSample("edge", at(i * 5), name, 1, used, "pss")
        for i in range(1, 9)
        for name, used in programs.items()
    )
    resources = tuple(
        ResourceSample("edge", at(i * 5), i * 20, i * 500, 2_000_000_000, 1_000_000_000) for i in range(1, 9)
    )

    breakdown = analyse(observe(resources=resources, processes=processes)).memory_breakdowns[0]

    assert (breakdown.attributed, breakdown.unattributed) == (847_800_000, 152_200_000)
    assert [name for name, _, _ in breakdown.processes] == ["edgecore", "containerd", "edgemesh-agent"]
    assert analyse(observe(processes=processes)).memory_breakdowns[0].unattributed is None


def attempt(second: float, *, outcome="success", responder=None, millis=None) -> ProbeAttempt:
    ip, pod = responder or (None, None)
    return ProbeAttempt(
        "sender", at(second), int(second * 1000) if millis is None else millis, outcome, pod, ip
    )


def state(layer: str, second: float, items: tuple = (), millis: int | None = None) -> StateSample:
    return StateSample(
        "sender", layer, at(second), int(second * 1000) if millis is None else millis, None, items
    )


def endpoints(second: float, ready: dict[str, str]) -> StateSample:
    return state(
        "endpoints", second, tuple({"address": ip, "pod": pod, "ready": True} for ip, pod in ready.items())
    )


def dns(second: float, answers: tuple[str, ...], millis: int | None = None) -> StateSample:
    return state("dns", second, tuple({"address": answer} for answer in answers), millis)


def converged(attempts=(), states=()):
    window = FaultWindow(1, "target", at(-5), at(0))
    return analyse(observe(windows=(window,), attempts=tuple(attempts), states=tuple(states))).convergence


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


def test_a_repetition_still_failing_when_the_next_fault_starts_has_no_stable_time() -> None:
    windows = (FaultWindow(1, "target", at(-5), at(0)), FaultWindow(2, "target", at(30), at(35)))
    attempts = [attempt(s, outcome="failure") for s in range(1, 30)] + [attempt(s) for s in range(31, 70)]

    assert analyse(observe(windows=windows, attempts=tuple(attempts))).convergence.ladders[0].t_stable is None


def test_a_layer_that_flaps_settles_when_it_stops_flapping() -> None:
    flapping = [dns(1, ("a",)), dns(2, ("a", "b")), dns(3, ("a",)), dns(4, ("a", "b")), dns(5, ("a", "b"))]

    layers = {layer.layer: layer for layer in converged([attempt(0.5)], flapping).layers}

    assert layers["dns"].sender == pytest.approx(4.0)


def test_a_stepped_clock_blanks_what_it_measured_and_nothing_else() -> None:
    probe = converged([attempt(0.5, millis=500), attempt(1.0, millis=3000)], [dns(2, ("a",))])
    states = converged([attempt(0.5)], [dns(1, ("a",), millis=1000), dns(2, ("a",), millis=4000)])

    assert probe.ladders[0].t_first_success is None
    assert {layer.layer: layer.reason for layer in probe.layers}["dns"] is None
    assert states.ladders[0].t_first_success is not None
    assert {layer.layer: layer.reason for layer in states.layers}["dns"] == CLOCK_STEPPED


def test_the_report_has_every_section_and_names_the_fault() -> None:
    sent = (SentPacket("UDP", 1, 1, at(2)),)
    churn = FaultWindow(1, "edge", at(0), at(5), "pod-churn")
    full = observe(
        sent=sent,
        protocol="UDP",
        windows=(churn,),
        attempts=(attempt(6),),
        states=(dns(7, ("a",)),),
        resources=jiffies((0, 0, 0), (5, 5, 50), (10, 10, 100)),
        interfaces=tuple(InterfaceSample("edge", "eth0", at(s), 0, 0, s * 10, 0) for s in range(6)),
        processes=(ProcessSample("edge", at(5), "edgecore", 1, 5, "pss"),),
    )

    report = as_markdown(analyse(full))

    headings = ("Delivery", "Cost on the nodes", "Memory per program", "Traffic on the node interfaces")
    assert all(
        f"## {heading}" in report
        for heading in (*headings, "Reconnect to a correct answer", "Which layer settled last")
    )
    assert "repetition 1, pod replaced" in report
    assert "repetition 1, partitioned" in as_markdown(
        analyse(observe(sent=sent, protocol="UDP", windows=(partition(0, 5),)))
    )
    probe_only = as_markdown(analyse(observe(attempts=(attempt(1),))))
    assert "traffic `probe`" in probe_only and "## Delivery" not in probe_only
