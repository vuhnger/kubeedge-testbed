from __future__ import annotations

from collections.abc import Iterable, Sequence

from .statistics import Distribution

UNDEFINED = "n/a"
BYTES_IN_A_MEBIBYTE = 1024 * 1024

WHAT_THE_STORAGE_NUMBER_MEANS = (
    "Read the level, not the slope. The traffic generator writes its own packet log to this same "
    "filesystem, and that log accounts for almost all of the growth inside a run, so the rise is "
    "the instrument rather than a cost KubeEdge or EdgeMesh imposes."
)


def seconds(value: float | None) -> str:
    return UNDEFINED if value is None else f"{value:.3f}"


def mebibytes(value: float | None) -> str:
    return UNDEFINED if value is None else f"{value / BYTES_IN_A_MEBIBYTE:.0f}"


def median_of(distribution: Distribution | None) -> float | None:
    return None if distribution is None else distribution.median


def number(value: float | None) -> str:
    return UNDEFINED if value is None else f"{value:.6g}"


def distribution_summary(distribution: Distribution | None) -> str:
    if distribution is None:
        return f"{UNDEFINED} (too few samples)"
    return (
        f"n={distribution.count}, min {distribution.minimum:.6g}, "
        f"median {distribution.median:.6g}, p95 {distribution.ninety_fifth_percentile:.6g}, "
        f"p99 {distribution.ninety_ninth_percentile:.6g}, max {distribution.maximum:.6g}"
    )


def table(headers: Sequence[str], rows: Iterable[Sequence[object]], numeric_from: int | None = None) -> str:
    text_columns = len(headers) if numeric_from is None else numeric_from
    alignment = ["---"] * text_columns + ["---:"] * (len(headers) - text_columns)
    lines = [headers, alignment, *rows]
    return "\n".join(f"| {' | '.join(map(str, cells))} |" for cells in lines)
