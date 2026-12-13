"""Evidence-supported TDS calculation and settlement amount matching."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from mini_mis.config import paise_to_rupees, rupees_to_paise

# Confirmed rates observed in company brief and July dataset:
# Sales: 0% (no TDS), 2%
# Purchase: 0% (no TDS), 0.1%, 1%, 2%, 10%
SALES_TDS_RATES: tuple[Decimal, ...] = (Decimal("0"), Decimal("0.02"))
PURCHASE_TDS_RATES: tuple[Decimal, ...] = (
    Decimal("0"),
    Decimal("0.001"),
    Decimal("0.01"),
    Decimal("0.02"),
    Decimal("0.10"),
)

# Small rounding tolerance (in paise) when comparing cash amounts
DEFAULT_ROUNDING_TOLERANCE_PAISE = 200  # INR 2.00


@dataclass(frozen=True)
class TdsMatchResult:
    """Result of comparing an invoice against a candidate cash settlement."""

    matched: bool
    rate: Decimal | None
    expected_tds_paise: int
    expected_cash_paise: int
    residual_paise: int
    is_exact_gross: bool


def calculate_tds_paise(net_amount_paise: int, rate: Decimal) -> int:
    """Calculate TDS rounded to the nearest rupee (confirmed company convention)."""
    if rate == 0:
        return 0
    net_rupees = paise_to_rupees(net_amount_paise)
    tds_rupees = (net_rupees * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return rupees_to_paise(tds_rupees)


def supported_rates_for_doc_type(document_type: str) -> tuple[Decimal, ...]:
    """Return evidence-supported TDS rates for Sales or Purchase invoices."""
    if document_type == "Sales":
        return SALES_TDS_RATES
    if document_type == "Purchase":
        return PURCHASE_TDS_RATES
    raise ValueError(f"Unsupported SAP document_type: {document_type}")


def match_settlement_amount(
    *,
    document_type: str,
    net_amount_paise: int,
    gross_amount_paise: int,
    cash_amount_paise: int,
    tolerance_paise: int = DEFAULT_ROUNDING_TOLERANCE_PAISE,
) -> TdsMatchResult:
    """Check if cash_amount_paise matches gross_amount_paise or gross minus supported TDS."""
    if cash_amount_paise == gross_amount_paise:
        return TdsMatchResult(
            matched=True,
            rate=Decimal("0"),
            expected_tds_paise=0,
            expected_cash_paise=gross_amount_paise,
            residual_paise=0,
            is_exact_gross=True,
        )

    best: TdsMatchResult | None = None
    for rate in supported_rates_for_doc_type(document_type):
        if rate == 0:
            continue
        tds_paise = calculate_tds_paise(net_amount_paise, rate)
        expected_cash = gross_amount_paise - tds_paise
        residual = cash_amount_paise - expected_cash
        if abs(residual) <= tolerance_paise:
            candidate = TdsMatchResult(
                matched=True,
                rate=rate,
                expected_tds_paise=tds_paise,
                expected_cash_paise=expected_cash,
                residual_paise=residual,
                is_exact_gross=False,
            )
            if best is None or abs(residual) < abs(best.residual_paise):
                best = candidate

    if best is not None:
        return best

    return TdsMatchResult(
        matched=False,
        rate=None,
        expected_tds_paise=0,
        expected_cash_paise=gross_amount_paise,
        residual_paise=cash_amount_paise - gross_amount_paise,
        is_exact_gross=False,
    )
