"""Transactional orchestration and persistence for SAP-to-Tally and Tally-to-Bank."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, select

from mini_mis.config import resolve_db_path
from mini_mis.database.connection import create_db_engine, get_session_factory
from mini_mis.database.models import (
    BankTransaction,
    Party,
    PaymentAllocation,
    ReconciliationLink,
    SapInvoice,
    TallyVoucher,
)
from mini_mis.reconciliation.bank_allocations import BankLinkDecision
from mini_mis.reconciliation.sap_tally import reconcile_sap_to_tally
from mini_mis.reconciliation.scoring import LinkDecision
from mini_mis.reconciliation.tally_bank import reconcile_tally_to_bank


@dataclass
class ReconciliationReport:
    """Summary statistics from a one- or two-stage reconciliation run."""

    db_path: Path
    total_links: int
    sap_tally_links: int
    tally_bank_links: int
    exact_links: int
    fuzzy_links: int
    review_links: int
    allocations_count: int
    resolved_tally_parties: int
    resolved_bank_parties: int
    bank_discrepancies_count: int


def _assign_unified_match_ids(
    sap_tally_links: list[LinkDecision],
    tally_bank_links: list[BankLinkDecision],
) -> dict[tuple[str, str, str, str], str]:
    """Assign deterministic M00001.. match_ids by payment connected components."""
    adj: dict[str, set[str]] = defaultdict(set)
    all_edges: list[tuple[str, str, str, str]] = []

    for ln in sap_tally_links:
        u = f"sap:{ln.sap_document_no}"
        v = f"tally:{ln.tally_voucher_no}"
        adj[u].add(v)
        adj[v].add(u)
        all_edges.append(("sap", ln.sap_document_no, "tally", ln.tally_voucher_no))

    for bl in tally_bank_links:
        u = f"tally:{bl.tally_voucher_no}"
        v = f"bank:{bl.bank_txn_id}"
        adj[u].add(v)
        adj[v].add(u)
        all_edges.append(("tally", bl.tally_voucher_no, "bank", bl.bank_txn_id))

    visited: set[str] = set()
    node_to_comp: dict[str, int] = {}
    comp_edges: dict[int, list[tuple[str, str, str, str]]] = defaultdict(list)
    comp_id = 0

    for node in sorted(adj.keys()):
        if node in visited:
            continue
        stack = [node]
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            node_to_comp[cur] = comp_id
            for nxt in adj[cur]:
                if nxt not in visited:
                    stack.append(nxt)
        comp_id += 1

    for edge in all_edges:
        ls, lid, rs, rid = edge
        cid = node_to_comp[f"{ls}:{lid}"]
        comp_edges[cid].append(edge)

    ordered_comps = sorted(
        comp_edges.values(),
        key=lambda edges: min((ls, lid, rs, rid) for (ls, lid, rs, rid) in edges),
    )

    mapping: dict[tuple[str, str, str, str], str] = {}
    for idx, edges in enumerate(ordered_comps, start=1):
        mid = f"M{idx:05d}"
        for edge in edges:
            mapping[edge] = mid
    return mapping


def run_full_reconciliation(
    output_dir: Path,
    db_path: Path | None = None,
    *,
    include_tally_bank: bool = True,
) -> ReconciliationReport:
    """Run deterministic SAP-to-Tally and (optionally) Tally-to-Bank reconciliation."""
    resolved_db = resolve_db_path(Path(output_dir), db_path)
    engine = create_db_engine(resolved_db)
    session_factory = get_session_factory(engine)

    try:
        with session_factory() as session:
            with session.begin():
                invoices = list(session.scalars(select(SapInvoice)).all())
                vouchers = list(session.scalars(select(TallyVoucher)).all())
                parties = list(session.scalars(select(Party)).all())
                bank_txns = list(session.scalars(select(BankTransaction)).all())

                sap_tally_links, sap_tracker = reconcile_sap_to_tally(
                    invoices, vouchers, parties, bank_txns
                )

                bank_decisions: list[BankLinkDecision] = []
                if include_tally_bank:
                    bank_tracker = reconcile_tally_to_bank(vouchers, bank_txns, parties)
                    bank_decisions = bank_tracker.decisions

                match_ids = _assign_unified_match_ids(sap_tally_links, bank_decisions)

                session.execute(delete(ReconciliationLink))
                session.execute(delete(PaymentAllocation))

                for ln in sorted(
                    sap_tally_links, key=lambda x: (x.tally_voucher_no, x.sap_document_no)
                ):
                    mid = match_ids[("sap", ln.sap_document_no, "tally", ln.tally_voucher_no)]
                    session.add(
                        ReconciliationLink(
                            match_id=mid,
                            left_source="sap",
                            left_id=ln.sap_document_no,
                            right_source="tally",
                            right_id=ln.tally_voucher_no,
                            match_type=ln.match_type,
                            confidence=ln.confidence,
                            reason=ln.reason,
                        )
                    )

                for bl in sorted(
                    bank_decisions, key=lambda x: (x.tally_voucher_no, x.bank_txn_id)
                ):
                    mid = match_ids[("tally", bl.tally_voucher_no, "bank", bl.bank_txn_id)]
                    session.add(
                        ReconciliationLink(
                            match_id=mid,
                            left_source="tally",
                            left_id=bl.tally_voucher_no,
                            right_source="bank",
                            right_id=bl.bank_txn_id,
                            match_type=bl.match_type,
                            confidence=bl.confidence,
                            reason=bl.reason,
                        )
                    )

                for alloc in sorted(
                    sap_tracker.entries, key=lambda x: (x.tally_voucher_no, x.sap_document_no)
                ):
                    session.add(
                        PaymentAllocation(
                            sap_document_no=alloc.sap_document_no,
                            tally_voucher_no=alloc.tally_voucher_no,
                            allocated_cash_paise=alloc.allocated_cash_paise,
                            allocated_tds_paise=alloc.allocated_tds_paise,
                            settled_gross_paise=alloc.settled_gross_paise,
                        )
                    )

                resolved_tally = sum(1 for v in vouchers if v.resolved_party_id is not None)
                resolved_bank = sum(1 for b in bank_txns if b.resolved_party_id is not None)
    finally:
        engine.dispose()

    all_types = [ln.match_type for ln in sap_tally_links] + [
        bl.match_type for bl in bank_decisions
    ]
    disc_cnt = sum(
        1 for bl in bank_decisions if bl.pass_name == "pass8_amount_discrepancy"
    )

    return ReconciliationReport(
        db_path=resolved_db,
        total_links=len(sap_tally_links) + len(bank_decisions),
        sap_tally_links=len(sap_tally_links),
        tally_bank_links=len(bank_decisions),
        exact_links=sum(1 for t in all_types if t == "exact"),
        fuzzy_links=sum(1 for t in all_types if t == "fuzzy"),
        review_links=sum(1 for t in all_types if t == "review"),
        allocations_count=len(sap_tracker.entries),
        resolved_tally_parties=resolved_tally,
        resolved_bank_parties=resolved_bank,
        bank_discrepancies_count=disc_cnt,
    )


def run_sap_tally_reconciliation(
    output_dir: Path,
    db_path: Path | None = None,
) -> ReconciliationReport:
    """Backward-compatible Phase 3 helper running only SAP-to-Tally reconciliation."""
    return run_full_reconciliation(output_dir, db_path=db_path, include_tally_bank=False)
