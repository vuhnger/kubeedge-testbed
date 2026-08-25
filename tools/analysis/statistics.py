from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

SMALLEST_SAMPLE_WORTH_SUMMARISING = 5


@dataclass(frozen=True)
class Distribution:
    count: int
    minimum: float
    median: float
    ninety_fifth_percentile: float
    ninety_ninth_percentile: float
    maximum: float


def describe(values: Sequence[float]) -> Distribution | None:
    if len(values) < SMALLEST_SAMPLE_WORTH_SUMMARISING:
        return None

    ordered = sorted(values)
    return Distribution(
        count=len(ordered),
        minimum=ordered[0],
        median=nearest_rank_percentile(ordered, 0.50),
        ninety_fifth_percentile=nearest_rank_percentile(ordered, 0.95),
        ninety_ninth_percentile=nearest_rank_percentile(ordered, 0.99),
        maximum=ordered[-1],
    )


def nearest_rank_percentile(ordered_values: Sequence[float], fraction: float) -> float:
    if not ordered_values:
        raise EmptySample(fraction)
    rank = max(1, math.ceil(fraction * len(ordered_values)))
    return ordered_values[rank - 1]


def median_of(values: Sequence[float]) -> float | None:
    if not values:
        return None
    return nearest_rank_percentile(sorted(values), 0.50)


class EmptySample(ValueError):
    def __init__(self, fraction: float) -> None:
        super().__init__(f"no values to take the {fraction:.0%} percentile of")
