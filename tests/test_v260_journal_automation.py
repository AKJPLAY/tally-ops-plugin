#!/usr/bin/env python3
"""Unit tests for v2.6.0 Journal Automation features:
- Smart auto-narration in tally_post_journal_voucher
- Retroactive blank-narration fixer (tally_auto_fill_journal_narrations)
- Month-end recurring Due/Provision Journal poster (tally_post_month_end_accruals)"""

import os
import sys
import unittest
from unittest.mock import patch

SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import tally_mcp_server as srv  # noqa: E402


class TestV260JournalAutomation(unittest.TestCase):
    def test_smart_auto_narration_in_post_journal(self):
        res = srv.tool_post_journal_voucher(
            date="2026-05-31",
            entries=[
                {"ledger": "Salary Expense", "amount": 45000.0, "drcr": "Dr"},
                {"ledger": "Salary Payable", "amount": 45000.0, "drcr": "Cr"},
            ],
            narration="",  # blank -> should auto-generate!
            dry_run=True,
        )
        self.assertIn("Salary", res["narration"])
        self.assertIn("May 2026", res["narration"])
        self.assertIn("45,000.00", res["narration"])
        self.assertIn(srv.xml_escape(res["narration"]), res["xml"])

        res_rent = srv.tool_post_journal_voucher(
            date="2026-05-31",
            entries=[
                {"ledger": "Office Rent", "amount": 15000.0, "drcr": "Dr"},
                {"ledger": "Landlord Payable", "amount": 15000.0, "drcr": "Cr"},
            ],
            dry_run=True,
        )
        self.assertIn("Rent", res_rent["narration"])
        self.assertIn("May 2026", res_rent["narration"])

    def test_auto_fill_journal_narrations_preview_and_apply(self):
        jrn_xml = """<ENVELOPE><BODY><DATA><COLLECTION>
          <VOUCHER>
            <MASTERID>901</MASTERID><DATE>20260531</DATE><VOUCHERTYPENAME>Journal</VOUCHERTYPENAME>
            <VOUCHERNUMBER>JV-10</VOUCHERNUMBER><NARRATION></NARRATION>
            <ISCANCELLED>No</ISCANCELLED><ISOPTIONAL>No</ISOPTIONAL>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Salary Expense</LEDGERNAME><AMOUNT>-40000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Salary Payable</LEDGERNAME><AMOUNT>40000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
          </VOUCHER>
          <VOUCHER>
            <MASTERID>902</MASTERID><DATE>20260531</DATE><VOUCHERTYPENAME>Journal</VOUCHERTYPENAME>
            <VOUCHERNUMBER>JV-11</VOUCHERNUMBER><NARRATION>Already has narration</NARRATION>
            <ISCANCELLED>No</ISCANCELLED><ISOPTIONAL>No</ISOPTIONAL>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Office Rent</LEDGERNAME><AMOUNT>-10000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Rent Payable</LEDGERNAME><AMOUNT>10000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
          </VOUCHER>
        </COLLECTION></DATA></BODY></ENVELOPE>"""

        with patch.object(srv, "tally_post", return_value=jrn_xml):
            prev = srv.tool_auto_fill_journal_narrations("2026-05-01", "2026-05-31", dry_run=True)
        self.assertEqual(prev["total_missing_found"], 1)
        self.assertEqual(prev["previews"][0]["master_id"], "901")
        self.assertIn("Salary", prev["previews"][0]["generated_narration"])

        with patch.object(srv, "tally_post", return_value=jrn_xml), \
             patch.object(srv, "tool_alter_or_cancel_voucher", return_value={"altered": 1}) as mock_alter:
            applied = srv.tool_auto_fill_journal_narrations("2026-05-01", "2026-05-31", dry_run=False)
        self.assertEqual(applied["updated_count"], 1)
        self.assertEqual(applied["failed_count"], 0)
        mock_alter.assert_called_once()

    def test_post_month_end_accruals_from_previous_month_and_duplicate_skip(self):
        # Target month (May 2026) already has Rent Due posted, but NOT Salary Due
        may_journals = [
            {
                "master_id": "801",
                "date": "20260531",
                "voucher_number": "JV-50",
                "narration": "Being Office Rent due for May 2026",
                "entries": [
                    {"ledger": "Office Rent", "amount": 15000.0, "drcr": "Dr"},
                    {"ledger": "Rent Payable", "amount": 15000.0, "drcr": "Cr"},
                ],
            }
        ]
        # Previous month (April 2026) has Salary Due, Rent Due, and a non-recurring Random Adjustment
        apr_journals = [
            {
                "master_id": "701",
                "date": "20260430",
                "voucher_number": "JV-1",
                "narration": "Being Salary due for April 2026",
                "entries": [
                    {"ledger": "Salary Expense", "amount": 45000.0, "drcr": "Dr"},
                    {"ledger": "Salary Payable", "amount": 45000.0, "drcr": "Cr"},
                ],
            },
            {
                "master_id": "702",
                "date": "20260430",
                "voucher_number": "JV-2",
                "narration": "Being Office Rent due for April 2026",
                "entries": [
                    {"ledger": "Office Rent", "amount": 15000.0, "drcr": "Dr"},
                    {"ledger": "Rent Payable", "amount": 15000.0, "drcr": "Cr"},
                ],
            },
            {
                "master_id": "703",
                "date": "20260415",
                "voucher_number": "JV-3",
                "narration": "One-time party transfer",
                "entries": [
                    {"ledger": "Party A", "amount": 5000.0, "drcr": "Dr"},
                    {"ledger": "Party B", "amount": 5000.0, "drcr": "Cr"},
                ],
            },
        ]

        def fake_fetch(fd, td, company=""):
            return may_journals if fd.startswith("202605") else apr_journals

        with patch.object(srv, "_fetch_journal_vouchers", side_effect=fake_fetch):
            res = srv.tool_post_month_end_accruals(year=2026, month=5, mode="from_previous_month", dry_run=True)

        self.assertEqual(res["posting_date"], "2026-05-31")
        self.assertEqual(res["planned_count"], 1)  # Only Salary Due!
        self.assertEqual(res["skipped_duplicate_count"], 1)  # Rent Due skipped!
        self.assertEqual(res["entries_processed"][0]["narration"], "Being Salary due for May 2026")

    def test_post_month_end_accruals_custom_leap_year(self):
        with patch.object(srv, "_fetch_journal_vouchers", return_value=[]):
            res = srv.tool_post_month_end_accruals(
                year=2028,
                month=2,
                mode="custom",
                accruals=[
                    {"expense_ledger": "Staff Salary", "payable_ledger": "Salary Payable", "amount": 50000, "label": "Staff Salary"},
                ],
                dry_run=True,
            )
        self.assertEqual(res["posting_date"], "2028-02-29")
        self.assertEqual(res["planned_count"], 1)
        self.assertIn("February 2028", res["entries_processed"][0]["narration"])


if __name__ == "__main__":
    unittest.main()
