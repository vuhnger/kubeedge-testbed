from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Unit:
    symbol: str
    decimals: int
    separated_from_the_number: bool

    def rounded_to(self, decimals: int) -> Unit:
        return replace(self, decimals=decimals)

    def label(self, value: float) -> str:
        rounded = round(value, self.decimals)
        if rounded == 0 and value > 0:
            return f"<{self._smallest_stated}{self._separator}{self.symbol}"
        if rounded == 0:
            rounded = 0.0
        return f"{rounded:,.{self.decimals}f}{self._separator}{self.symbol}"

    @property
    def counts_whole_things(self) -> bool:
        return self.decimals == 0

    @property
    def _smallest_stated(self) -> str:
        return f"{10**-self.decimals:.{self.decimals}f}"

    @property
    def _separator(self) -> str:
        return " " if self.separated_from_the_number else ""


PER_CENT = Unit(symbol="%", decimals=1, separated_from_the_number=False)
MEBIBYTES = Unit(symbol="MiB", decimals=1, separated_from_the_number=True)
BYTES_PER_SECOND = Unit(symbol="B/s", decimals=0, separated_from_the_number=True)
PACKETS_PER_SECOND = Unit(symbol="pkt/s", decimals=0, separated_from_the_number=True)
SECONDS = Unit(symbol="s", decimals=0, separated_from_the_number=True)
