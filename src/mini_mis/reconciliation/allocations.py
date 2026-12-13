"""Payment allocation tracking for exact paise capacity and partial/combined settlements."""

from __future__ import annotations

from dataclasses import dataclass

from mini_mis.database.models import SapInvoice, TallyVoucher


@dataclass(frozen=True)
class AllocationEntry:
    """Confirmed settlement allocation between one SAP invoice and one Tally voucher."""

    sap_document_no: str
    tally_voucher_no: str
    allocated_cash_paise: int
    allocated_tds_paise: int
    settled_gross_paise: int


class AllocationTracker:
    """Tracks remaining voucher cash and invoice gross settlement capacity in paise."""

    def __init__(
        self,
        invoices: dict[str, SapInvoice],
        vouchers: dict[str, TallyVoucher],
    ) -> None:
        self._invoices = invoices
        self._vouchers = vouchers
        self.remaining_invoice_gross: dict[str, int] = {
            doc_no: inv.gross_amount_paise for doc_no, inv in invoices.items()
        }
        self.remaining_voucher_cash: dict[str, int] = {
            vno: v.amount_paise for vno, v in vouchers.items()
        }
        self.invoice_cash_applied: dict[str, int] = {doc_no: 0 for doc_no in invoices}
        self.invoice_tds_applied: dict[str, int] = {doc_no: 0 for doc_no in invoices}
        self.entries: list[AllocationEntry] = []
        self._seen_pairs: set[tuple[str, str]] = set()

    def is_invoice_open(self, doc_no: str) -> bool:
        """Return True if the invoice still has remaining unsettled gross balance."""
        return self.remaining_invoice_gross.get(doc_no, 0) > 0

    def is_voucher_available(self, voucher_no: str) -> bool:
        """Return True if the voucher still has unallocated cash."""
        return self.remaining_voucher_cash.get(voucher_no, 0) > 0

    def allocate(
        self,
        *,
        sap_document_no: str,
        tally_voucher_no: str,
        cash_paise: int,
        tds_paise: int = 0,
    ) -> AllocationEntry:
        """Record a confirmed allocation, enforcing capacity and no double-counting."""
        if cash_paise <= 0:
            raise ValueError("Allocated cash must be positive")
        if tds_paise < 0:
            raise ValueError("Allocated TDS cannot be negative")
        pair = (sap_document_no, tally_voucher_no)
        if pair in self._seen_pairs:
            raise ValueError(f"Duplicate allocation pair: {pair}")

        rem_cash = self.remaining_voucher_cash[tally_voucher_no]
        if cash_paise > rem_cash:
            raise ValueError(
                f"Voucher {tally_voucher_no} cash over-allocated: {cash_paise} > {rem_cash}"
            )

        settled_gross = cash_paise + tds_paise
        rem_gross = self.remaining_invoice_gross[sap_document_no]
        if settled_gross > rem_gross:
            raise ValueError(
                f"Invoice {sap_document_no} over-settled: {settled_gross} > {rem_gross}"
            )

        self._seen_pairs.add(pair)
        self.remaining_voucher_cash[tally_voucher_no] -= cash_paise
        self.remaining_invoice_gross[sap_document_no] -= settled_gross
        self.invoice_cash_applied[sap_document_no] += cash_paise
        self.invoice_tds_applied[sap_document_no] += tds_paise

        entry = AllocationEntry(
            sap_document_no=sap_document_no,
            tally_voucher_no=tally_voucher_no,
            allocated_cash_paise=cash_paise,
            allocated_tds_paise=tds_paise,
            settled_gross_paise=settled_gross,
        )
        self.entries.append(entry)
        return entry
