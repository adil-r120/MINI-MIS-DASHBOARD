"""Indian Rupee (INR) formatting and month label helpers."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

_RUPEE_QUANT = Decimal("0.01")


def format_inr(value: Decimal | int | float | str) -> str:
    """Format a numeric amount with ₹ symbol, Indian digit grouping, and 2 decimals."""
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"Invalid monetary value for INR formatting: {value!r}") from exc

    if not dec.is_finite():
        raise ValueError(f"Non-finite monetary value: {value!r}")

    quantized = dec.quantize(_RUPEE_QUANT, rounding=ROUND_HALF_UP)
    negative = quantized < 0
    abs_val = abs(quantized)
    int_part, frac_part = f"{abs_val:.2f}".split(".")

    if len(int_part) <= 3:
        grouped = int_part
    else:
        last_three = int_part[-3:]
        rest = int_part[:-3]
        pairs: list[str] = []
        while len(rest) > 2:
            pairs.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            pairs.append(rest)
        grouped = ",".join(reversed(pairs)) + "," + last_three

    prefix = "-₹" if negative else "₹"
    return f"{prefix}{grouped}.{frac_part}"


def format_month_label(ym: str) -> str:
    """Convert YYYY-MM key to human-readable label (e.g., '2026-07' -> 'July 2026')."""
    dt = datetime.strptime(ym, "%Y-%m")
    return dt.strftime("%B %Y")
