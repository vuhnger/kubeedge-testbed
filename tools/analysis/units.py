from __future__ import annotations

from dataclasses import dataclass, replace

NO_SMALLEST_LABELLED_VALUE = 0.0


@dataclass(frozen=True)
class Unit:
    symbol: str
    decimals: int
    separated_from_the_number: bool
    smallest_labelled_value: float = NO_SMALLEST_LABELLED_VALUE

    def rounded_to(self, decimals: int) -> Unit:
        return replace(self, decimals=decimals)

    def label(self, value: float) -> str:
        if self._is_too_small_to_state(value):
            return f"<{self.smallest_labelled_value:g}{self._separator}{self.symbol}"
        return f"{self._rounded(value):,.{self.decimals}f}{self._separator}{self.symbol}"

    @property
    def counts_whole_things(self) -> bool:
        return self.decimals == 0

    def _rounded(self, value: float) -> float:
        rounded = round(value, self.decimals)
        return 0.0 if rounded == 0 else rounded

    @property
    def _separator(self) -> str:
        return " " if self.separated_from_the_number else ""

    def _is_too_small_to_state(self, value: float) -> bool:
        return 0 < value < self.smallest_labelled_value


PER_CENT = Unit(symbol="%", decimals=1, separated_from_the_number=False)
MEBIBYTES = Unit(
    symbol="MiB",
    decimals=1,
    separated_from_the_number=True,
    smallest_labelled_value=0.1,
)
BYTES_PER_SECOND = Unit(symbol="B/s", decimals=0, separated_from_the_number=True)
PACKETS_PER_SECOND = Unit(symbol="pkt/s", decimals=0, separated_from_the_number=True)
SECONDS = Unit(symbol="s", decimals=0, separated_from_the_number=True)
