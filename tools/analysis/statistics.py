from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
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
    rank = max(1, math.ceil(fraction * len(ordered_values)))
    return ordered_values[rank - 1]


def median_of(values: Iterable[float | None]) -> float | None:
    present = sorted(value for value in values if value is not None)
    return nearest_rank_percentile(present, 0.50) if present else None
