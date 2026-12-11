#!/usr/bin/env python3
"""Unit tests for v2.7.0 CA-style Monthly GST Closing & Bank Payment workflow
(tally_close_monthly_gst_ledgers)."""

import os
import sys
import unittest
from unittest.mock import patch

SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import tally_mcp_server as srv  # noqa: E402


class TestV270MonthlyGstClosing(unittest.TestCase):
    def test_close_monthly_gst_with_cash_payable_and_bank_payment_dry_run(self):
        # Output: IGST 10000, CGST 15000, SGST 15000 (Total 40,000)
        # Input:  IGST 12000, CGST 10000, SGST 8000  (Total 30,000)
        # Rule 88A:
        #  - Input IGST 12000 -> 10000 vs Out IGST, 2000 vs Out CGST (remaining Out CGST = 13000)
        #  - Input CGST 10000 -> 10000 vs Out CGST (remaining Out CGST = 3000 cash)
        #  - Input SGST 8000  -> 8000 vs Out SGST  (remaining Out SGST = 7000 cash)
        # Total Cash Payable = 10,000 + late_fee 500 = 10,500
        res = srv.tool_close_monthly_gst_ledgers(
            journal_date="2026-05-31",
            output_igst=10000,
            output_cgst=15000,
            output_sgst=15000,
            input_igst=12000,
            input_cgst=10000,
            input_sgst=8000,
            late_fee=500,
            bank_ledger="SBI Bank",
            payment_date="2026-06-20",
            cpin="26060800123456",
            dry_run=True,
        )
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["totals"]["total_output_tax"], 40000.0)
        self.assertEqual(res["totals"]["total_input_itc_used"], 30000.0)
        self.assertEqual(res["totals"]["total_cash_payable"], 10500.0)
        self.assertEqual(res["totals"]["bank_paid"], 10500.0)

        # Verify Journal is 100% balanced (Dr 40,500 == Cr 40,500)
        jres = res["entry_1_gst_closing_journal"]["result"]
        self.assertEqual(jres["total_dr"], 40500.0)
        self.assertEqual(jres["total_cr"], 40500.0)

        # Verify all Output ledgers & GST Payable close cleanly to 0.0
        cls = res["ledger_closing_summary"]
        self.assertEqual(cls["Output IGST"]["after_closing"], 0.0)
        self.assertEqual(cls["Output CGST"]["after_closing"], 0.0)
        self.assertEqual(cls["Output SGST"]["after_closing"], 0.0)
        self.assertEqual(cls["GST Payable"]["closing_balance"], 0.0)
        self.assertEqual(cls["GST Payable"]["status"], "Closed (Nil)")

        # Verify Entry 2 Bank Payment preview has CPIN
        pay = res["entry_2_bank_challan_payment"]
        self.assertEqual(pay["debit_ledger"], "GST Payable")
        self.assertEqual(pay["credit_ledger"], "SBI Bank")
        self.assertEqual(pay["amount"], 10500.0)
        self.assertIn("26060800123456", pay["narration"])

    def test_close_monthly_gst_excess_itc_nil_cash_and_live_posting(self):
        # Input ITC > Output -> Nil cash payable, carry-forward ITC preserved, no bank payment needed
        fake_resp = "<RESPONSE><CREATED>1</CREATED><ERRORS>0</ERRORS></RESPONSE>"
        with patch.object(srv, "tally_post", return_value=fake_resp):
            res = srv.tool_close_monthly_gst_ledgers(
                journal_date="2026-05-31",
                output_igst=0,
                output_cgst=5000,
                output_sgst=5000,
                input_igst=0,
                input_cgst=8000,
                input_sgst=7000,
                bank_ledger="SBI Bank",
                dry_run=False,
            )
        self.assertFalse(res["dry_run"])
        self.assertEqual(res["totals"]["total_cash_payable"], 0.0)
        self.assertIsNone(res["entry_2_bank_challan_payment"])
        self.assertEqual(res["ledger_closing_summary"]["Input CGST"]["closing_carry_forward"], 3000.0)
        self.assertEqual(res["ledger_closing_summary"]["Input SGST"]["closing_carry_forward"], 2000.0)


if __name__ == "__main__":
    unittest.main()
