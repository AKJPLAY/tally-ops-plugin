#!/usr/bin/env python3
"""Unit tests for v2.5.0 CA / ICAI / Income Tax / GST compliance audit engine
and Section 40A(3) / 269ST cash payment/receipt guards."""

import os
import sys
import unittest
from unittest.mock import patch

SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import tally_mcp_server as srv  # noqa: E402


class TestV250CaComplianceAudit(unittest.TestCase):
    def test_payment_receipt_cash_compliance_warnings_and_strict_block(self):
        fake_resp = "<RESPONSE><CREATED>1</CREATED><ERRORS>0</ERRORS></RESPONSE>"
        with patch.object(srv, "tally_post", return_value=fake_resp):
            res_pay = srv.tool_post_payment_receipt(
                date="2026-05-15",
                party_name="Office Expense",
                amount=15000.0,
                voucher_type="Payment",
                contra_ledger="Cash",
                check_duplicate=False,
            )
            self.assertTrue(any("40A(3)" in w for w in res_pay.get("compliance_warnings", [])))

            res_rec = srv.tool_post_payment_receipt(
                date="2026-05-15",
                party_name="Big Customer",
                amount=250000.0,
                voucher_type="Receipt",
                contra_ledger="Cash",
                check_duplicate=False,
            )
            self.assertTrue(any("269ST" in w for w in res_rec.get("compliance_warnings", [])))

        with self.assertRaises(ValueError):
            srv.tool_post_payment_receipt(
                date="2026-05-15",
                party_name="Office Expense",
                amount=15000.0,
                voucher_type="Payment",
                contra_ledger="Cash",
                check_duplicate=False,
                strict_cash_limits=True,
            )

    def test_run_ca_compliance_audit_detects_all_flags(self):
        fake_ledgers = {
            "ledgers": [
                {"name": "Cash", "group": "Cash-in-Hand", "opening_balance": -5000.0, "closing_balance": 10000.0},
                {"name": "Suspense A/c", "group": "Suspense A/c", "opening_balance": 0.0, "closing_balance": 2500.0},
                {"name": "Vendor NoState", "group": "Sundry Creditors", "opening_balance": 0.0, "closing_balance": 120000.0, "state": "", "gstin": ""},
            ]
        }
        fake_payables = {
            "bills": [
                {"party": "MSME Supplier 1", "bill_ref": "M-1", "age_days": 52, "pending_amount": 40000.0},
                {"party": "MSME Supplier 2", "bill_ref": "M-2", "age_days": 22, "pending_amount": 15000.0},
            ]
        }
        vch_xml = """<ENVELOPE><BODY><DATA><COLLECTION>
          <VOUCHER>
            <MASTERID>1</MASTERID><DATE>20260510</DATE><VOUCHERTYPENAME>Payment</VOUCHERTYPENAME>
            <VOUCHERNUMBER>PY-1</VOUCHERNUMBER><PARTYLEDGERNAME>Cash Vendor</PARTYLEDGERNAME>
            <NARRATION>Cash paid</NARRATION><ISCANCELLED>No</ISCANCELLED><ISOPTIONAL>No</ISOPTIONAL>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Cash Vendor</LEDGERNAME><AMOUNT>-15000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Cash</LEDGERNAME><AMOUNT>15000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
          </VOUCHER>
          <VOUCHER>
            <MASTERID>2</MASTERID><DATE>20260511</DATE><VOUCHERTYPENAME>Receipt</VOUCHERTYPENAME>
            <VOUCHERNUMBER>RC-1</VOUCHERNUMBER><PARTYLEDGERNAME>Cash Buyer</PARTYLEDGERNAME>
            <NARRATION>Cash received</NARRATION><ISCANCELLED>No</ISCANCELLED><ISOPTIONAL>No</ISOPTIONAL>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Cash Buyer</LEDGERNAME><AMOUNT>220000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Cash</LEDGERNAME><AMOUNT>-220000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
          </VOUCHER>
          <VOUCHER>
            <MASTERID>3</MASTERID><DATE>20260512</DATE><VOUCHERTYPENAME>Purchase</VOUCHERTYPENAME>
            <VOUCHERNUMBER>P-1</VOUCHERNUMBER><REFERENCE>DUP-99</REFERENCE><PARTYLEDGERNAME>Vendor NoState</PARTYLEDGERNAME>
            <NARRATION>Purchase 1</NARRATION><ISCANCELLED>No</ISCANCELLED><ISOPTIONAL>No</ISOPTIONAL>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Vendor NoState</LEDGERNAME><AMOUNT>60000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Purchase GST</LEDGERNAME><AMOUNT>-60000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
          </VOUCHER>
          <VOUCHER>
            <MASTERID>4</MASTERID><DATE>20260513</DATE><VOUCHERTYPENAME>Purchase</VOUCHERTYPENAME>
            <VOUCHERNUMBER>P-2</VOUCHERNUMBER><REFERENCE>DUP-99</REFERENCE><PARTYLEDGERNAME>Vendor NoState</PARTYLEDGERNAME>
            <NARRATION>Purchase 2 duplicate</NARRATION><ISCANCELLED>No</ISCANCELLED><ISOPTIONAL>No</ISOPTIONAL>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Vendor NoState</LEDGERNAME><AMOUNT>60000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Purchase GST</LEDGERNAME><AMOUNT>-60000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
          </VOUCHER>
          <VOUCHER>
            <MASTERID>5</MASTERID><DATE>20260514</DATE><VOUCHERTYPENAME>Journal</VOUCHERTYPENAME>
            <VOUCHERNUMBER>JV-1</VOUCHERNUMBER><PARTYLEDGERNAME></PARTYLEDGERNAME>
            <NARRATION></NARRATION><ISCANCELLED>No</ISCANCELLED><ISOPTIONAL>No</ISOPTIONAL>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Office Expense</LEDGERNAME><AMOUNT>-25000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Vendor NoState</LEDGERNAME><AMOUNT>25000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
          </VOUCHER>
        </COLLECTION></DATA></BODY></ENVELOPE>"""

        with patch.object(srv, "tool_list_ledgers", return_value=fake_ledgers), \
             patch.object(srv, "tool_get_outstanding_bills", return_value=fake_payables), \
             patch.object(srv, "tally_post", return_value=vch_xml):
            res = srv.tool_run_ca_compliance_audit("2026-05-01", "2026-05-31")

        s = res["summary"]
        self.assertEqual(s["negative_cash_days_count"], 1)  # 5000 opening - 15000 paid = -10000 on May 10
        self.assertEqual(s["sec_40a3_cash_payment_flags"], 1)
        self.assertEqual(s["sec_269st_cash_receipt_flags"], 1)
        self.assertEqual(s["sec_43bh_payables_over_45d"], 1)
        self.assertEqual(s["sec_43bh_payables_16_to_45d"], 1)
        self.assertEqual(s["duplicate_purchase_invoices"], 1)
        self.assertEqual(s["tds_watchlist_parties"], 1)
        self.assertTrue(res["tds_watchlist"][0]["sec_206aa_20pct_risk"])
        self.assertEqual(s["suspense_non_zero_ledgers"], 1)
        self.assertEqual(s["blank_narration_high_value_journals"], 1)
        self.assertEqual(s["party_master_missing_state"], 1)


if __name__ == "__main__":
    unittest.main()
