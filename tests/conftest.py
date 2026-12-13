"""Shared Pytest fixtures using synthetic test data and temporary databases."""

from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture
def synthetic_input_dir(tmp_path: Path) -> Path:
    """Create a minimal synthetic input folder mimicking SAP, Tally, Bank, and opening balance."""
    inp = tmp_path / "input"
    inp.mkdir()

    (inp / "opening_balances.json").write_text(
        json.dumps(
            {
                "as_of": "2026-07-01",
                "tally_bank_ledger_opening_balance": 100000.0,
                "bank_statement_opening_balance": 100000.0,
                "note": "Synthetic opening balance",
            }
        ),
        encoding="utf-8",
    )

    (inp / "sap_invoices.csv").write_text(
        "Posting Date,Document No,Document Type,Customer/Vendor ID,Customer/Vendor Name,"
        "Reference,Net Amount,GST Amount,Gross Amount,Due Date\n"
        "21.05.2026,9000000001,Sales,C90001,Alpha Builders Pvt Ltd,"
        "INV-0001,10000.00,1800.00,11800.00,20.06.2026\n"
        "05.07.2026,5100000001,Purchase,V90001,Beta Cements Ltd,"
        "BCL/001/26-27,5000.00,900.00,5900.00,04.08.2026\n",
        encoding="utf-8",
    )

    (inp / "tally_vouchers.csv").write_text(
        "Date,Voucher Type,Voucher No,Party Ledger,Narration,Debit,Credit\n"
        '4-Jul-26,Receipt,RCT-0001,Alpha Builders,Against Inv 0001,"11,600.00",\n'
        '2026-07-06,Payment,PMT-0001,Beta Cements,Against BCL/001/26-27,,"5,895.00"\n'
        '2026-07-06,Payment,PMT-0002,Beta Cements,Against BCL/001/26-27,,"5,895.00"\n'
        '31-Jul-26,Journal,JNL-0001,Bank Charges,Monthly charges,,"59.00"\n',
        encoding="utf-8",
    )

    (inp / "bank_statement.csv").write_text(
        "Txn Date,Value Date,Description,Ref / Cheque No,Debit,Credit,Balance,Txn ID\n"
        "04/07/2026,04/07/2026,RTGS CR-ALPHA BUILDERS,REF001,,11600.00,111600.00,T0001\n"
        "06/07/2026,06/07/2026,NEFT DR-BETA CEMENTS,REF002,5895.00,,105705.00,T0002\n"
        "31/07/2026,31/07/2026,BANK CHARGES,,59.00,,105646.00,T0003\n",
        encoding="utf-8",
    )

    return inp
