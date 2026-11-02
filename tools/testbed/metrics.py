from __future__ import annotations

import math
from collections import Counter, defaultdict, namedtuple
from datetime import timedelta
from itertools import groupby, pairwise
from operator import attrgetter

SMALLEST_SAMPLE_WORTH_SUMMARISING = 5
LARGEST_CREDIBLE_CLOCK_SPREAD_SECONDS = 1.0
STABLE_WINDOW_SECONDS = 10.0
STABLE_SUCCESS_RATIO = 0.99
SMALLEST_WINDOW_WORTH_JUDGING = 20
ENDPOINT_VIEW_MAX_AGE_SECONDS = 5.0
CLOCK_STEPPED = "clock_stepped_during_the_run"

Distribution = namedtuple("Distribution", "count minimum median p95 p99 maximum")
Delivery = namedtuple("Delivery", "sent delivered")
WindowOutcome = namedtuple("WindowOutcome", "repetition kind before during after")
NodeCost = namedtuple("NodeCost", "node intervals cpu memory storage")
InterfaceCost = namedtuple("InterfaceCost", "node interface intervals sent received dropped")
MemoryBreakdown = namedtuple("MemoryBreakdown", "node metric processes node_used attributed unattributed")
Ladder = namedtuple("Ladder", "repetition target_node t_first_success t_first_correct t_stable wrong unknown")
LayerMedian = namedtuple("LayerMedian", "layer sender target reason")
ConvergenceSummary = namedtuple("ConvergenceSummary", "ladders first_success first_correct stable layers")
RunAnalysis = namedtuple(
    "RunAnalysis",
    "run_id experiment stack traffic overall windows node_costs interface_costs memory_breakdowns "
    "convergence",
)

LAYER_KEYS = {
    "dns": lambda s: sorted(a.address for a in s.dns_answers if a.address),
    "endpoints": lambda s: sorted(a.address for a in s.endpoint_addresses if a.ready and a.address),
    "mesh": lambda s: sorted((p.peer, p.direction) for p in s.mesh_peers if p.retransmits == 0),
    "conntrack": lambda s: sorted(
        (e.original_source, e.original_source_port, e.original_destination, e.original_destination_port)
        for e in s.conntrack_entries
        if e.unreplied
    ),
}


def percentile(ordered, fraction):
    return ordered[max(1, math.ceil(fraction * len(ordered))) - 1]


def describe(values):
    if len(values) < SMALLEST_SAMPLE_WORTH_SUMMARISING:
        return None
    ordered = sorted(values)
    return Distribution(
        len(ordered),
        ordered[0],
        percentile(ordered, 0.50),
        percentile(ordered, 0.95),
        percentile(ordered, 0.99),
        ordered[-1],
    )


def median_of(values):
    present = sorted(value for value in values if value is not None)
    return percentile(present, 0.50) if present else None


def _median(values):
    found = describe(values)
    return found and found.median


def _seconds(later, earlier):
    return (later - earlier).total_seconds()


def _by_node(samples):
    ordered = sorted(samples, key=attrgetter("node", "observed_at"))
    return [(node, list(group)) for node, group in groupby(ordered, key=attrgetter("node"))]


def _delivery(sent, arrived):
    return Delivery(len(sent), sum(1 for packet in sent if packet[:3] in arrived))


def analyse(observations):
    sent = observations.sent
    arrived = {}
    for packet in observations.received:
        if packet[:3] not in arrived or packet.received_at < arrived[packet[:3]]:
            arrived[packet[:3]] = packet.received_at

    ordered = sorted(observations.windows, key=attrgetter("impaired_at"))
    opens = [None, *(window.recovered_at for window in ordered)]
    closes = [*(window.impaired_at for window in ordered[1:]), None]
    windows = tuple(
        _outcome(window, opened, closed, sent, arrived)
        for window, opened, closed in zip(ordered, opens, closes, strict=False)
    )
    costs = _node_costs(observations.resources)
    return RunAnalysis(
        run_id=observations.run_id,
        experiment=observations.experiment,
        stack=observations.stack,
        traffic=observations.protocol or ("probe" if observations.attempts else "none"),
        overall=_delivery(sent, arrived),
        windows=windows,
        node_costs=costs,
        interface_costs=_interface_costs(observations.interfaces),
        memory_breakdowns=_memory_breakdowns(observations.processes, costs),
        convergence=_convergence(observations, ordered),
    )


def _outcome(window, quiet_from, quiet_to, sent, arrived):
    impaired_at, recovered_at = window.impaired_at, window.recovered_at
    before = [p for p in sent if p.sent_at < impaired_at and (quiet_from is None or p.sent_at > quiet_from)]
    during = [p for p in sent if impaired_at <= p.sent_at <= recovered_at]
    after = [p for p in sent if p.sent_at > recovered_at and (quiet_to is None or p.sent_at < quiet_to)]
    return WindowOutcome(
        repetition=window.repetition,
        kind=window.kind,
        before=_delivery(before, arrived),
        during=_delivery(during, arrived),
        after=_delivery(after, arrived),
    )


def _node_costs(resources):
    costs = []
    for node, samples in _by_node(resources):
        cpu = [
            (later.observed_at, (later.cpu_busy_jiffies - earlier.cpu_busy_jiffies) / total)
            for earlier, later in pairwise(samples)
            if (total := later.cpu_total_jiffies - earlier.cpu_total_jiffies) > 0
            and later.cpu_busy_jiffies >= earlier.cpu_busy_jiffies
        ]
        memory = [(s.observed_at, float(s.memory_total_bytes - s.memory_available_bytes)) for s in samples]
        storage = [
            (s.observed_at, float(s.storage_total_bytes - s.storage_free_bytes))
            for s in samples
            if s.storage_total_bytes is not None and s.storage_free_bytes is not None
        ]
        costs.append(
            NodeCost(
                node=node,
                intervals=max(0, len(samples) - 1),
                cpu=describe([value for _, value in cpu]),
                memory=describe([value for _, value in memory]),
                storage=describe([value for _, value in storage]),
            )
        )
    return tuple(costs)


def _interface_costs(samples):
    ordered = sorted(samples, key=attrgetter("node", "interface", "observed_at"))
    costs = []
    for (node, interface), group in groupby(ordered, key=attrgetter("node", "interface")):
        rows = list(group)
        rates = {"sent_bytes": [], "received_bytes": []}
        for earlier, later in pairwise(rows):
            seconds = _seconds(later.observed_at, earlier.observed_at)
            for counter, found in rates.items():
                grew = getattr(later, counter) - getattr(earlier, counter)
                if seconds > 0 and grew >= 0:
                    found.append(grew / seconds)
        drops = [sample.sent_drops + sample.received_drops for sample in rows]
        costs.append(
            InterfaceCost(
                node=node,
                interface=interface,
                intervals=max(0, len(rows) - 1),
                sent=_median(rates["sent_bytes"]),
                received=_median(rates["received_bytes"]),
                dropped=sum(max(0, later - earlier) for earlier, later in pairwise(drops)),
            )
        )
    return tuple(costs)


def _memory_breakdowns(samples, costs):
    used_by_node = {cost.node: cost.memory.median for cost in costs if cost.memory}
    breakdowns = []
    for node, on_node in _by_node(samples):
        processes = []
        for process, group in groupby(sorted(on_node, key=attrgetter("process")), key=attrgetter("process")):
            seen = list(group)
            processes.append(
                (process, max(s.process_count for s in seen), _median([float(s.memory_bytes) for s in seen]))
            )
        processes.sort(key=lambda process: process[2] or 0.0, reverse=True)
        metrics = {s.metric for s in on_node}
        used = used_by_node.get(node)
        attributed = sum(median for _, _, median in processes if median is not None)
        breakdowns.append(
            MemoryBreakdown(
                node=node,
                metric=metrics.pop() if len(metrics) == 1 else "mixed",
                processes=tuple(processes),
                node_used=used,
                attributed=attributed,
                unattributed=None if used is None else max(0.0, used - attributed),
            )
        )
    return tuple(breakdowns)


def _stepped(pairs):
    offsets = [moment.timestamp() - millis / 1000.0 for moment, millis in pairs]
    return max(offsets, default=0.0) - min(offsets, default=0.0) > LARGEST_CREDIBLE_CLOCK_SPREAD_SECONDS


def _stable(mine, recovered, closes, status):
    def is_bad(trailing):
        successes = sum(1 for a in trailing if a.outcome == "success")
        return successes / len(trailing) < STABLE_SUCCESS_RATIO or any(status(a) == "wrong" for a in trailing)

    judged, last_bad = False, None
    for edge in (a for a in mine if recovered <= a.sent_at <= closes):
        opens = edge.sent_at - timedelta(seconds=STABLE_WINDOW_SECONDS)
        trailing = [a for a in mine if opens <= a.sent_at <= edge.sent_at]
        if len(trailing) >= SMALLEST_WINDOW_WORTH_JUDGING:
            judged = True
            last_bad = edge.sent_at if is_bad(trailing) else last_bad
    if not judged:
        return None
    first_good = next((a for a in mine if (last_bad or recovered) < a.sent_at <= closes), None)
    if first_good is None:
        return None
    following = [a for a in mine if first_good.sent_at <= a.sent_at <= closes]
    if _seconds(following[-1].sent_at, first_good.sent_at) < STABLE_WINDOW_SECONDS:
        return None
    return _seconds(first_good.sent_at, recovered)


def _settled(states, layer, node, recovered, closes):
    if node is None:
        return None
    samples = sorted(
        (s for s in states if s.layer == layer and s.node == node and recovered < s.observed_at <= closes),
        key=attrgetter("observed_at"),
    )
    key = LAYER_KEYS[layer]
    tail = None
    for s in reversed(samples):
        if s.error or key(s) != key(samples[-1]):
            break
        tail = s
    return None if tail is None else _seconds(tail.observed_at, recovered)


def _convergence(observations, ordered):
    attempts, states = observations.attempts, observations.states
    if not ordered or (not attempts and not states):
        return None

    sender = Counter(a.node for a in attempts).most_common(1)[0][0] if attempts else None
    mine = sorted((a for a in attempts if a.node == sender), key=attrgetter("sent_at"))
    on_sender = sorted(
        (s for s in states if s.layer == "endpoints" and s.node == sender), key=attrgetter("observed_at")
    )
    ever_listed = {a.pod for s in states if s.layer == "endpoints" for a in s.endpoint_addresses if a.pod}
    probe_stepped = _stepped((a.sent_at, a.monotonic_millis) for a in attempts)
    offsets = defaultdict(list)
    for s in states:
        offsets[s.node].append((s.observed_at, s.monotonic_millis))
    state_stepped = {node for node, pairs in offsets.items() if _stepped(pairs)}

    def status(attempt):
        if not attempt.responder_ip:
            return "unknown"
        fresh = None
        for s in on_sender:
            if s.observed_at > attempt.sent_at:
                break
            fresh = s
        ready = None
        if (
            fresh is not None
            and _seconds(attempt.sent_at, fresh.observed_at) <= ENDPOINT_VIEW_MAX_AGE_SECONDS
        ):
            ready = {a.address for a in fresh.endpoint_addresses if a.ready and a.address}
        if ready is not None and attempt.responder_ip in ready:
            return "listed"
        return "wrong" if attempt.responder_pod not in ever_listed or ready is not None else "unknown"

    def ladder(window, closes):
        recovered = window.recovered_at

        def after(moment):
            return recovered < moment <= closes

        def first(matches):
            return next(
                (_seconds(a.sent_at, recovered) for a in mine if after(a.sent_at) and matches(a)), None
            )

        def settle(layer, node):
            if node in state_stepped:
                return None, CLOCK_STEPPED
            return _settled(states, layer, node, recovered, closes), None

        times = (None,) * 3
        if not probe_stepped:
            times = (
                first(lambda a: a.outcome == "success"),
                first(lambda a: a.outcome == "success" and status(a) == "listed"),
                _stable(mine, recovered, closes, status),
            )
        post = [status(a) for a in mine if after(a.sent_at) and a.outcome == "success"]
        rows = {layer: (settle(layer, sender), settle(layer, window.target_node)) for layer in LAYER_KEYS}
        return Ladder(
            window.repetition, window.target_node, *times, post.count("wrong"), post.count("unknown")
        ), rows

    last = max([a.sent_at for a in attempts] + [s.observed_at for s in states])
    ends = [*(window.impaired_at for window in ordered[1:]), last]
    results = [ladder(window, closes) for window, closes in zip(ordered, ends, strict=True)]
    ladders = tuple(found for found, _ in results)
    layers = tuple(
        LayerMedian(
            layer,
            median_of(rows[layer][0][0] for _, rows in results),
            median_of(rows[layer][1][0] for _, rows in results),
            CLOCK_STEPPED if any(why for _, rows in results for _, why in rows[layer]) else None,
        )
        for layer in LAYER_KEYS
    )
    return ConvergenceSummary(
        ladders,
        median_of(found.t_first_success for found in ladders),
        median_of(found.t_first_correct for found in ladders),
        median_of(found.t_stable for found in ladders),
        layers,
    )
