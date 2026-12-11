#!/usr/bin/env python3
"""Unit tests for v2.4.0 professional accounting & GST hierarchy features:
GST Classification, Stock Group inheritance, UQC unit mapping,
GSTIN-vs-State cross-check, Duties & Taxes duty head, and Purchase/Sales GST guards."""

import os
import sys
import unittest
from unittest.mock import patch

SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import tally_mcp_server as srv  # noqa: E402


def _make_valid_gstin(prefix14: str) -> str:
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    factor, total = 1, 0
    for ch in prefix14:
        d = factor * chars.index(ch)
        factor = 1 if factor == 2 else 2
        total += (d // 36) + (d % 36)
    return prefix14 + chars[(36 - (total % 36)) % 36]


class TestV240ProfessionalAccounting(unittest.TestCase):
    def test_gst_classification_dry_run_xml(self):
        res = srv.tool_create_or_update_gst_classification(
            name="Solar Panels 5% (8541)",
            hsn_code="85414300",
            hsn_description="Photovoltaic Cells",
            gst_rate=5,
            dry_run=True,
        )
        self.assertTrue(res["dry_run"])
        self.assertIn('<GSTCLASSIFICATION NAME="Solar Panels 5% (8541)" ACTION="Create">', res["xml"])
        self.assertIn("<HSNCODE>85414300</HSNCODE>", res["xml"])
        self.assertIn("<GSTRATE>2.5</GSTRATE>", res["xml"])
        self.assertIn("<GSTRATE>5.0</GSTRATE>", res["xml"])

    def test_stock_group_linked_to_gst_classification(self):
        res = srv.tool_create_or_update_stock_group(
            name="Solar Modules",
            gst_source="gst_classification",
            gst_classification="Solar Panels 5% (8541)",
            dry_run=True,
        )
        self.assertTrue(res["dry_run"])
        self.assertIn('<STOCKGROUP NAME="Solar Modules" ACTION="Create">', res["xml"])
        self.assertIn("<SRCOFHSNDETAILS>Use GST Classification</SRCOFHSNDETAILS>", res["xml"])
        self.assertIn("<HSNCLASSIFICATIONNAME>Solar Panels 5% (8541)</HSNCLASSIFICATIONNAME>", res["xml"])
        self.assertIn("<SRCOFGSTDETAILS>Use GST Classification</SRCOFGSTDETAILS>", res["xml"])
        self.assertIn("<GSTCLASSIFICATIONNAME>Solar Panels 5% (8541)</GSTCLASSIFICATIONNAME>", res["xml"])

    def test_stock_item_inherits_stock_group_and_sets_uqc(self):
        res = srv.tool_create_or_update_stock_item(
            name="550W Mono PERC Panel",
            group="Solar Modules",
            base_unit="NOS",
            gst_source="stock_group",
            dry_run=True,
        )
        self.assertEqual(res["uqc"], "NOS-NUMBERS")
        self.assertEqual(res["gst_source"], "stock_group")
        self.assertIn("<GSTREPUOM>NOS-NUMBERS</GSTREPUOM>", res["xml"])
        self.assertIn("<REPORTINGUQCNAME>NOS-NUMBERS</REPORTINGUQCNAME>", res["xml"])
        self.assertIn("<GSTTYPEOFSUPPLY>Goods</GSTTYPEOFSUPPLY>", res["xml"])
        self.assertIn("<SRCOFHSNDETAILS>As per Company/Group</SRCOFHSNDETAILS>", res["xml"])
        self.assertIn("<SRCOFGSTDETAILS>As per Company/Group</SRCOFGSTDETAILS>", res["xml"])

    def test_ledger_blocks_state_vs_gstin_mismatch_and_sets_duty_head(self):
        rj_gstin = _make_valid_gstin("08AABCU9603R1Z")
        with self.assertRaises(ValueError):
            srv.tool_create_or_update_ledger(
                name="Wrong State Party",
                group="Sundry Creditors",
                gstin=rj_gstin,
                state="Gujarat",  # 08 is Rajasthan, NOT Gujarat!
            )

        fake_resp = "<RESPONSE><CREATED>1</CREATED><ERRORS>0</ERRORS></RESPONSE>"
        with patch.object(srv, "tally_post", return_value=fake_resp) as mock_post:
            srv.tool_create_or_update_ledger(
                name="Input IGST",
                group="Duties & Taxes",
                bill_wise=False,
            )
            xml = mock_post.call_args[0][0]
            self.assertIn("<TAXTYPE>GST</TAXTYPE>", xml)
            self.assertIn("<GSTDUTYHEAD>IGST</GSTDUTYHEAD>", xml)

        with patch.object(srv, "tally_post", return_value=fake_resp) as mock_post:
            srv.tool_create_or_update_ledger(
                name="Walk-in Customer",
                group="Sundry Debtors",
                state="Rajasthan",
            )
            xml = mock_post.call_args[0][0]
            self.assertIn("<GSTREGISTRATIONTYPE>Unregistered/Consumer</GSTREGISTRATIONTYPE>", xml)
            self.assertIn("<COUNTRYOFRESIDENCE>India</COUNTRYOFRESIDENCE>", xml)

    def test_purchase_voucher_gst_hygiene_and_mixed_tax_blocker(self):
        # Mixing IGST + CGST must be rejected
        with self.assertRaises(ValueError):
            srv._build_purchase_voucher_xml(
                date="2026-05-15",
                party_name="Test Supplier",
                invoice_no="INV-1",
                taxable_amount=10000.0,
                cgst_amount=900.0,
                igst_amount=1800.0,
            )

        rj_gstin = _make_valid_gstin("08AABCU9603R1Z")
        xml = srv._build_purchase_voucher_xml(
            date="2026-05-15",
            invoice_date="2026-05-12",
            party_name="Apex Solar",
            invoice_no="ASE-41",
            party_gstin=rj_gstin,
            taxable_amount=10000.0,
            cgst_amount=250.0,
            sgst_amount=250.0,
        )
        self.assertIn("<REFERENCEDATE>20260512</REFERENCEDATE>", xml)
        self.assertIn("<COUNTRYOFRESIDENCE>India</COUNTRYOFRESIDENCE>", xml)
        self.assertIn("<STATENAME>Rajasthan</STATENAME>", xml)
        self.assertIn("<PLACEOFSUPPLY>Rajasthan</PLACEOFSUPPLY>", xml)
        self.assertIn(f"<PARTYGSTIN>{rj_gstin}</PARTYGSTIN>", xml)
        self.assertIn("<GSTREGISTRATIONTYPE>Regular</GSTREGISTRATIONTYPE>", xml)


if __name__ == "__main__":
    unittest.main()
