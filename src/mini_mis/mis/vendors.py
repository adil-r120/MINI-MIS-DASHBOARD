"""Top-five vendor ranking by monthly SAP net purchase amount."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Sequence

from mini_mis.database.models import Party, SapInvoice
from mini_mis.mis.periods import ReportingPeriod


@dataclass(frozen=True)
class VendorSpend:
    """Canonical vendor name and monthly net purchase amount in paise."""

    vendor: str
    net_amount_paise: int


def calculate_top_5_vendors(
    invoices: Sequence[SapInvoice],
    parties_by_id: dict[str, Party],
    period: ReportingPeriod,
) -> list[VendorSpend]:
    """Rank vendors by monthly SAP Purchase Net Amount (highest first, top 5)."""
    totals_by_party: dict[str, int] = defaultdict(int)
    for inv in invoices:
        if (
            inv.document_type == "Purchase"
            and period.start_date <= inv.posting_date <= period.end_date
        ):
            totals_by_party[inv.party_id] += inv.net_amount_paise

    ranked = sorted(
        (
            VendorSpend(
                vendor=parties_by_id[pid].party_name if pid in parties_by_id else pid,
                net_amount_paise=amt,
            )
            for pid, amt in totals_by_party.items()
        ),
        key=lambda vs: (-vs.net_amount_paise, vs.vendor),
    )
    return ranked[:5]
