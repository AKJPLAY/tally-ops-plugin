import csv
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import tally_mcp_server as tms


class TestV300SpeedTools(unittest.TestCase):
    def test_create_voucher_class_dry_run_and_live(self):
        res = tms.tool_create_voucher_class(
            class_name="GST Local Sales",
            voucher_type="Sales",
            default_account_ledger="GST Sales",
            tax_ledgers=["Output CGST", "Output SGST"],
            round_off_ledger="Round Off",
            tax_mode="exclusive",
            dry_run=True,
        )
        self.assertTrue(res["dry_run"])
        xml = res["xml_preview"]
        self.assertIn("<CLASSNAME>GST Local Sales</CLASSNAME>", xml)
        self.assertIn("<NAME>Output CGST</NAME>", xml)
        self.assertIn("<ROUNDINGMETHOD>Normal Rounding</ROUNDINGMETHOD>", xml)
        self.assertIn("<ISINCLUSIVEOFTAX>No</ISINCLUSIVEOFTAX>", xml)

        with patch.object(tms, "tally_post", return_value="<RESPONSE><ALTERED>1</ALTERED></RESPONSE>") as mp:
            live = tms.tool_create_voucher_class(
                class_name="GST Local Sales",
                voucher_type="Sales",
                default_account_ledger="GST Sales",
                tax_ledgers=["Output CGST", "Output SGST"],
                round_off_ledger="Round Off",
                dry_run=False,
            )
        self.assertTrue(live["created"])
        self.assertEqual(mp.call_count, 1)

    def test_batch_import_vouchers_chunking_duplicates_and_exceptions(self):
        with tempfile.TemporaryDirectory() as td:
            csv_path = os.path.join(td, "sales.csv")
            with open(csv_path, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["Bill Date", "Customer", "Inv No", "Taxable Val", "CGST", "SGST", "IGST"])
                w.writerow(["10-12-2026", "Alpha Solar", "INV-01", "10000", "900", "900", "0"])
                w.writerow(["10-12-2026", "Alpha Solar", "INV-01", "10000", "900", "900", "0"])  # dup in file
                w.writerow(["11-12-2026", "Beta Traders", "INV-02", "5000", "450", "450", "900"])  # mixed IGST+CGST
                w.writerow(["12-12-2026", "Gamma Corp", "INV-03", "20000", "0", "0", "3600"])

            orig_maps = tms.IMPORT_MAPS_DIR
            tms.IMPORT_MAPS_DIR = os.path.join(td, "import_maps")
            try:
                with patch.object(tms, "tool_list_ledgers", return_value={"ledgers": [{"name": "Alpha Solar"}]}), \
                     patch.object(tms, "tool_get_voucher_summary", return_value={"vouchers": []}), \
                     patch.object(tms, "tally_post", return_value="<RESPONSE><CREATED>2</CREATED></RESPONSE>") as mp:
                    # Dry run saves mapping template
                    dry = tms.tool_batch_import_vouchers(
                        file_path=csv_path,
                        voucher_type="Sales",
                        column_map={"date": "Bill Date", "party": "Customer", "invoice_no": "Inv No", "taxable": "Taxable Val"},
                        mapping_template_name="My Sales Sheet",
                        auto_create_missing_masters=True,
                        chunk_size=10,
                        dry_run=True,
                    )
                    self.assertEqual(dry["valid_vouchers"], 2)
                    self.assertEqual(dry["skipped_duplicates_count"], 1)
                    self.assertEqual(dry["exceptions_count"], 1)
                    self.assertEqual(len(dry["missing_masters_to_create"]), 1)
                    self.assertEqual(dry["missing_masters_to_create"][0]["name"], "Gamma Corp")
                    self.assertEqual(mp.call_count, 0)

                    # Live run reloads saved mapping template without passing column_map
                    live = tms.tool_batch_import_vouchers(
                        file_path=csv_path,
                        voucher_type="Sales",
                        mapping_template_name="My Sales Sheet",
                        auto_create_missing_masters=True,
                        chunk_size=10,
                        dry_run=False,
                    )
                    self.assertEqual(live["total_created"], 2)
                    # 1 HTTP call for missing masters + 1 HTTP call for chunked vouchers
                    self.assertEqual(mp.call_count, 2)
            finally:
                tms.IMPORT_MAPS_DIR = orig_maps

    def test_reconcile_bank_statement_matching_and_auto_post(self):
        with tempfile.TemporaryDirectory() as td:
            csv_path = os.path.join(td, "bank.csv")
            with open(csv_path, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["Txn Date", "Description", "Ref No", "Debit", "Credit"])
                w.writerow(["01-12-2026", "NEFT TO VENDOR A", "UTR111", "15000", ""])       # exact match
                w.writerow(["05-12-2026", "UPI FROM CLIENT B", "UTR222", "", "25000"])      # probable (+2 days)
                w.writerow(["06-12-2026", "SMS FEE CHGS", "CHG01", "118", ""])              # unmatched -> Bank Charges
                w.writerow(["07-12-2026", "ATM CASH WDL", "ATM09", "5000", ""])             # unmatched -> Contra Cash

            mock_stmt = {
                "transactions": [
                    {"date": "20261201", "credit": 15000.0, "debit": 0.0, "voucher_type": "Payment", "voucher_number": "1", "party": "Vendor A", "narration": "UTR111"},
                    {"date": "20261203", "credit": 0.0, "debit": 25000.0, "voucher_type": "Receipt", "voucher_number": "2", "party": "Client B", "narration": "Received"},
                    {"date": "20261208", "credit": 8000.0, "debit": 0.0, "voucher_type": "Payment", "voucher_number": "3", "party": "Vendor C", "narration": "Chq issued"},
                ]
            }
            with patch.object(tms, "tool_get_bank_statement", return_value=mock_stmt), \
                 patch.object(tms, "tally_post", return_value="<RESPONSE><CREATED>2</CREATED></RESPONSE>") as mp:
                res = tms.tool_reconcile_bank_statement(
                    csv_path=csv_path,
                    bank_ledger="HDFC Bank",
                    auto_post_unmatched=True,
                    dry_run=False,
                )
            self.assertEqual(res["summary"]["exact_matches"], 1)
            self.assertEqual(res["summary"]["probable_matches"], 1)
            self.assertEqual(res["summary"]["unmatched_in_bank"], 2)
            self.assertEqual(res["summary"]["unmatched_in_books"], 1)
            suggested = {(u["suggested_voucher_type"], u["suggested_counter_ledger"]) for u in res["unmatched_in_bank"]}
            self.assertIn(("Payment", "Bank Charges"), suggested)
            self.assertIn(("Contra", "Cash"), suggested)
            self.assertEqual(res["total_created"], 2)
            self.assertEqual(mp.call_count, 1)

    def test_duplicate_voucher_strips_unique_tags_and_scales_amount(self):
        sample_xml = (
            '<VOUCHER VCHTYPE="Journal" ACTION="Alter" REMOTEID="abc">'
            '<GUID>guid-123</GUID><MASTERID>99</MASTERID><ALTERID>5</ALTERID>'
            '<IRN>irn-hash</IRN><DATE>20261130</DATE><VOUCHERNUMBER>J-10</VOUCHERNUMBER>'
            '<VOUCHERTYPENAME>Journal</VOUCHERTYPENAME><NARRATION>Old</NARRATION>'
            '<ALLLEDGERENTRIES.LIST><LEDGERNAME>Rent</LEDGERNAME><AMOUNT>-10000.00</AMOUNT></ALLLEDGERENTRIES.LIST>'
            '<ALLLEDGERENTRIES.LIST><LEDGERNAME>Rent Payable</LEDGERNAME><AMOUNT>10000.00</AMOUNT></ALLLEDGERENTRIES.LIST>'
            '</VOUCHER>'
        )
        el = ET.fromstring(sample_xml)
        with patch.object(tms, "_fetch_voucher_by_master_id", return_value=el):
            res = tms.tool_duplicate_voucher(
                master_id="99",
                source_date="2026-11-30",
                new_date="2026-12-31",
                new_narration="December rent",
                amount_multiplier=1.1,
                dry_run=True,
            )
        xml = res["xml_preview"]
        self.assertNotIn("<GUID>", xml)
        self.assertNotIn("<MASTERID>", xml)
        self.assertNotIn("<IRN>", xml)
        self.assertIn('ACTION="Create"', xml)
        self.assertIn("<DATE>20261231</DATE>", xml)
        self.assertIn("-11000.00", xml)
        self.assertIn("11000.00", xml)

    def test_speed_diagnostics_scores_and_flags_issues(self):
        with tempfile.TemporaryDirectory() as td:
            comp = os.path.join(td, "10001")
            os.makedirs(comp, exist_ok=True)
            with open(os.path.join(comp, "Company.900"), "wb") as f:
                f.write(b"0" * 1024)
            orig_bak = tms.BACKUP_DIR
            tms.BACKUP_DIR = os.path.join(td, "backups")  # inside data_dir -> should warn
            try:
                with patch.object(tms, "tool_check_connection", return_value={"connected": True}):
                    res = tms.tool_speed_diagnostics(data_dir=td)
                self.assertTrue(res["tally_online"])
                self.assertFalse(res["backup_dir_separate"])
                self.assertEqual(res["company_folders_count"], 1)
                self.assertLess(res["speed_score"], 100)
                self.assertTrue(any("Backup folder" in r for r in res["recommendations"]))
            finally:
                tms.BACKUP_DIR = orig_bak


if __name__ == "__main__":
    unittest.main()
