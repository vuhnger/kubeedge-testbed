from __future__ import annotations

PER_CENT = ("%", 1)
PER_CENT_WHOLE = ("%", 0)
PER_CENT_HUNDREDTHS = ("%", 2)
MEBIBYTES = ("MiB", 1)
MEBIBYTES_WHOLE = ("MiB", 0)
BYTES_PER_SECOND = ("B/s", 0)
PACKETS_PER_SECOND = ("pkt/s", 0)
SECONDS = ("s", 0)


def unit_label(value: float, unit: tuple[str, int]) -> str:
    symbol, decimals = unit
    separator = "" if symbol == "%" else " "
    rounded = round(value, decimals)
    if rounded == 0 and value > 0:
        return f"<{10**-decimals:.{decimals}f}{separator}{symbol}"
    return f"{rounded or 0.0:,.{decimals}f}{separator}{symbol}"
