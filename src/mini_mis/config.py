"""Configuration constants and monetary conversion helpers."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

PAISE_FACTOR = Decimal("100")
RUPEE_QUANTIZE = Decimal("0.01")
DEFAULT_DB_FILENAME = "mini_mis.db"


def rupees_to_paise(amount: Decimal) -> int:
    """Convert a Decimal rupee amount (exact to 2 decimal places) to integer paise."""
    quantized = amount.quantize(RUPEE_QUANTIZE, rounding=ROUND_HALF_UP)
    if quantized != amount and amount.as_tuple().exponent < -2:
        raise ValueError(f"Amount {amount} has more than 2 decimal places")
    return int(quantized * PAISE_FACTOR)


def paise_to_rupees(paise: int) -> Decimal:
    """Convert integer paise back to a 2-decimal Decimal rupee value."""
    return (Decimal(paise) / PAISE_FACTOR).quantize(RUPEE_QUANTIZE)


def resolve_db_path(output_dir: Path, db_path: Path | None = None) -> Path:
    """Resolve SQLite database path, defaulting inside output_dir."""
    if db_path is not None:
        return db_path
    return output_dir / DEFAULT_DB_FILENAME
