#!/usr/bin/env python3
"""Comprehensive unit tests for v2.2.0 Accounting & GST Return Tools."""

import os
import sys
import unittest
from unittest.mock import patch

SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import tally_mcp_server as srv  # noqa: E402


def _valid_gstin(prefix14: str) -> str:
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    factor, total = 1, 0
    for ch in prefix14:
        d = factor * chars.index(ch)
        factor = 1 if factor == 2 else 2
        total += (d // 36) + (d % 36)
    return prefix14 + chars[(36 - (total % 36)) % 36]


class TestAccountingAndGstTools(unittest.TestCase):
    def test_journal_voucher_balanced_and_gst_stat_adjustment(self):
        res = srv.tool_post_journal_voucher(
            date="2026-11-30",
            entries=[
                {"ledger": "Ineligible ITC Expense", "amount": 1800.0, "drcr": "Dr"},
                {"ledger": "Input CGST", "amount": 900.0, "drcr": "Cr"},
                {"ledger": "Input SGST", "amount": 900.0, "drcr": "Cr"},
            ],
            gst_adjustment_type="Reversal of Input Tax Credit",
            gst_nature_of_return="GSTR-3B",
            dry_run=True,
        )
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["total_dr"], 1800.0)
        self.assertEqual(res["total_cr"], 1800.0)
        self.assertIn("<STATADJUSTMENTTYPE>GST</STATADJUSTMENTTYPE>", res["xml"])
        self.assertIn("<TAXADJUSTMENT>Reversal of Input Tax Credit</TAXADJUSTMENT>", res["xml"])
        self.assertIn("<GSTNATUREOFRETURN>GSTR-3B</GSTNATUREOFRETURN>", res["xml"])

    def test_journal_voucher_unbalanced_rejected(self):
        with self.assertRaises(ValueError):
            srv.tool_post_journal_voucher(
                date="2026-11-30",
                entries=[
                    {"ledger": "Salary Expense", "amount": 10000.0, "drcr": "Dr"},
                    {"ledger": "ICICI BANK", "amount": 9500.0, "drcr": "Cr"},
                ],
                dry_run=True,
            )

    def test_contra_voucher_and_validation(self):
        with self.assertRaises(ValueError):
            srv.tool_post_contra_voucher("2026-11-30", "Cash", "Cash", 5000.0, dry_run=True)

        res = srv.tool_post_contra_voucher("2026-11-30", "ICICI BANK", "Cash", 25000.0, dry_run=True)
        self.assertIn('VCHTYPE="Contra"', res["xml"])
        self.assertIn("<AMOUNT>-25000.00</AMOUNT>", res["xml"])
        self.assertIn("<AMOUNT>25000.00</AMOUNT>", res["xml"])

    def test_credit_and_debit_note_signs_and_gst_tags(self):
        rj_gstin = _valid_gstin("08AABCU9603R1Z")
        cn = srv.tool_post_credit_debit_note(
            voucher_type="Credit Note",
            date="2026-11-15",
            party_name="SHARMA SOLAR",
            note_number="CN-001",
            taxable_amount=10000.0,
            cgst_amount=900.0,
            sgst_amount=900.0,
            original_invoice_no="INV-101",
            original_invoice_date="2026-11-01",
            party_gstin=rj_gstin,
            dry_run=True,
        )
        self.assertEqual(cn["total"], 11800.0)
        self.assertIn('VCHTYPE="Credit Note"', cn["xml"])
        self.assertIn("<ORIGINALINVOICENO>INV-101</ORIGINALINVOICENO>", cn["xml"])
        self.assertIn(f"<PARTYGSTIN>{rj_gstin}</PARTYGSTIN>", cn["xml"])
        self.assertIn("<AMOUNT>11800.00</AMOUNT>", cn["xml"])  # Party Cr
        self.assertIn("<AMOUNT>-10000.00</AMOUNT>", cn["xml"])  # Sales Dr

        dn = srv.tool_post_credit_debit_note(
            voucher_type="Debit Note",
            date="2026-11-16",
            party_name="VENDOR CORP",
            note_number="DN-001",
            taxable_amount=5000.0,
            igst_amount=900.0,
            original_invoice_no="PUR-55",
            dry_run=True,
        )
        self.assertEqual(dn["total"], 5900.0)
        self.assertIn('VCHTYPE="Debit Note"', dn["xml"])
        self.assertIn("<AMOUNT>-5900.00</AMOUNT>", dn["xml"])  # Party Dr
        self.assertIn("<AMOUNT>5000.00</AMOUNT>", dn["xml"])  # Purchases Cr

    def test_stock_item_with_hsn_and_gst_rate(self):
        with self.assertRaises(ValueError):
            srv.tool_create_or_update_stock_item(name="BAD ITEM", base_unit="Not Applicable", dry_run=True)

        res = srv.tool_create_or_update_stock_item(
            name="550W SOLAR PANEL",
            base_unit="NOS",
            hsn_code="85414300",
            gst_rate=12.0,
            dry_run=True,
        )
        self.assertIn('<UNIT NAME="NOS" ACTION="Create">', res["xml"])
        self.assertIn("<HSNCODE>85414300</HSNCODE>", res["xml"])
        self.assertIn("<GSTRATE>6.0</GSTRATE>", res["xml"])
        self.assertIn("<GSTRATE>12.0</GSTRATE>", res["xml"])

    def test_audit_gstr1_vs_3b_detects_uncertain_and_tax_mismatch(self):
        sample_xml = """<ENVELOPE><BODY><DATA><COLLECTION>
          <VOUCHER>
            <MASTERID>101</MASTERID>
            <DATE>20261110</DATE>
            <VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>
            <VOUCHERNUMBER>INV-1</VOUCHERNUMBER>
            <PARTYLEDGERNAME>GOOD PARTY</PARTYLEDGERNAME>
            <STATENAME>Rajasthan</STATENAME>
            <PLACEOFSUPPLY>Rajasthan</PLACEOFSUPPLY>
            <GSTREGISTRATIONTYPE>Unregistered/Consumer</GSTREGISTRATIONTYPE>
            <VCHGSTSTATUSISINCLUDED>Yes</VCHGSTSTATUSISINCLUDED>
            <VCHGSTSTATUSISUNCERTAIN>No</VCHGSTSTATUSISUNCERTAIN>
            <VCHGSTSTATUSISEXCLUDED>No</VCHGSTSTATUSISEXCLUDED>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Output CGST</LEDGERNAME><AMOUNT>900.00</AMOUNT></ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Output SGST</LEDGERNAME><AMOUNT>900.00</AMOUNT></ALLLEDGERENTRIES.LIST>
          </VOUCHER>
          <VOUCHER>
            <MASTERID>102</MASTERID>
            <DATE>20261112</DATE>
            <VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>
            <VOUCHERNUMBER>INV-2</VOUCHERNUMBER>
            <PARTYLEDGERNAME>GUJARAT BUYER</PARTYLEDGERNAME>
            <STATENAME>Gujarat</STATENAME>
            <PLACEOFSUPPLY>Gujarat</PLACEOFSUPPLY>
            <GSTREGISTRATIONTYPE>Regular</GSTREGISTRATIONTYPE>
            <VCHGSTSTATUSISINCLUDED>No</VCHGSTSTATUSISINCLUDED>
            <VCHGSTSTATUSISUNCERTAIN>Yes</VCHGSTSTATUSISUNCERTAIN>
            <VCHGSTSTATUSISEXCLUDED>No</VCHGSTSTATUSISEXCLUDED>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Output CGST</LEDGERNAME><AMOUNT>1800.00</AMOUNT></ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Output SGST</LEDGERNAME><AMOUNT>1800.00</AMOUNT></ALLLEDGERENTRIES.LIST>
          </VOUCHER>
        </COLLECTION></DATA></BODY></ENVELOPE>"""
        with patch.object(srv, "tally_post", return_value=sample_xml):
            audit = srv.tool_audit_gstr1_vs_3b("2026-11-01", "2026-11-30", home_state="Rajasthan")

        self.assertTrue(audit["mismatch_detected"])
        self.assertEqual(audit["gstr1_vs_3b_output_variance"]["total"], 3600.0)
        self.assertEqual(audit["flagged_voucher_count"], 1)
        flagged = audit["flagged_vouchers"][0]
        self.assertEqual(flagged["master_id"], "102")
        self.assertTrue(any("TALLY_FLAGGED_UNCERTAIN" in i for i in flagged["issues"]))
        self.assertTrue(any("MISSING_GSTIN_FOR_REGULAR_PARTY" in i for i in flagged["issues"]))
        self.assertTrue(any("INTERSTATE_PARTY_CHARGED_CGST_SGST" in i for i in flagged["issues"]))

    def test_fix_voucher_for_gst_return_preserves_inventory_and_blocks_irn(self):
        rj_gstin = _valid_gstin("08AABCU9603R1Z")
        before_xml = """<VOUCHER>
          <MASTERID>205</MASTERID>
          <DATE>20261112</DATE>
          <VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>
          <VOUCHERNUMBER>INV-205</VOUCHERNUMBER>
          <PARTYLEDGERNAME>SOLAR CLIENT</PARTYLEDGERNAME>
          <VCHGSTSTATUSISINCLUDED>No</VCHGSTSTATUSISINCLUDED>
          <VCHGSTSTATUSISUNCERTAIN>Yes</VCHGSTSTATUSISUNCERTAIN>
          <ALLINVENTORYENTRIES.LIST>
            <STOCKITEMNAME>6 KW ON GRID SOLAR SYSTEM</STOCKITEMNAME>
            <BASICUSERDESCRIPTION.LIST><BASICUSERDESCRIPTION>SN-12345</BASICUSERDESCRIPTION></BASICUSERDESCRIPTION.LIST>
          </ALLINVENTORYENTRIES.LIST>
          <LEDGERENTRIES.LIST>
            <LEDGERNAME>ROUND OFF</LEDGERNAME>
            <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
            <AMOUNT>-0.40</AMOUNT>
          </LEDGERENTRIES.LIST>
        </VOUCHER>"""
        import xml.etree.ElementTree as ET
        before_el = ET.fromstring(before_xml)

        with patch.object(srv, "_fetch_voucher_by_master_id", return_value=before_el):
            dry = srv.tool_fix_voucher_for_gst_return(
                master_id="205",
                date="2026-11-12",
                party_gstin=rj_gstin,
                dry_run=True,
            )
        self.assertIn('TAGNAME="Master ID" TAGVALUE="205"', dry["xml"])
        self.assertIn(f"<PARTYGSTIN>{rj_gstin}</PARTYGSTIN>", dry["xml"])
        self.assertIn("<PLACEOFSUPPLY>Rajasthan</PLACEOFSUPPLY>", dry["xml"])
        self.assertIn("SN-12345", dry["xml"])  # Inventory description preserved!
        self.assertIn("<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>", dry["xml"])  # Round-off fixed!

        # IRN safety block test
        irn_el = ET.fromstring(before_xml.replace("</VOUCHER>", "<IRN>abc1234567890</IRN></VOUCHER>"))
        with patch.object(srv, "_fetch_voucher_by_master_id", return_value=irn_el):
            with self.assertRaises(RuntimeError):
                srv.tool_fix_voucher_for_gst_return(master_id="205", date="2026-11-12", party_gstin=rj_gstin)

    def test_compute_gst_setoff_rule_88a(self):
        # Input IGST = 10000, Input CGST = 5000, Input SGST = 1000
        # Output IGST = 4000, Output CGST = 4000, Output SGST = 4000
        # Rule 88A:
        # 1) Input IGST (10000): 4000 -> Output IGST (0 left), 4000 -> Output CGST (0 left), 2000 -> Output SGST (2000 left)
        # 2) Input CGST (5000): Output CGST=0, Output IGST=0 -> NEVER touches Output SGST! (5000 carried forward)
        # 3) Input SGST (1000): 1000 -> Output SGST (1000 cash payable!)
        res = srv.tool_compute_gst_setoff(
            output_igst=4000, output_cgst=4000, output_sgst=4000,
            input_igst=10000, input_cgst=5000, input_sgst=1000,
            post_journal=True,
            dry_run=True,
        )
        self.assertEqual(res["total_itc_utilized"], 11000.0)
        self.assertEqual(res["net_cash_payable_pmt06"], {"IGST": 0.0, "CGST": 0.0, "SGST": 1000.0})
        self.assertEqual(res["closing_itc_carryforward"], {"IGST": 0.0, "CGST": 5000.0, "SGST": 0.0})
        self.assertTrue(res["journal_result"]["dry_run"])
        self.assertEqual(res["journal_result"]["total_dr"], 11000.0)
        self.assertEqual(res["journal_result"]["total_cr"], 11000.0)


if __name__ == "__main__":
    unittest.main()
