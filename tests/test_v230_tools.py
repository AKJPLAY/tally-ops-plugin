#!/usr/bin/env python3
"""Unit tests for v2.3.0 features: multi-company OCR, cold backup, GSTR-2B reconciliation,
Receivables/Payables ageing, Ledger Statement, Trial Balance/P&L/BS summary,
batch uncertain-voucher fixer, and JSONL audit log."""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import tally_mcp_server as srv  # noqa: E402
import local_bill_ocr as ocr  # noqa: E402


class TestV230Tools(unittest.TestCase):
    def test_multi_company_ocr_config(self):
        with patch.dict(
            os.environ,
            {
                "TALLY_OWN_GSTINS": "08ADEPJ1064C1Z2, 08AABCP1234D1Z5",
                "TALLY_OWN_NAMES": "Padmanabh Traders, Padmanabh Solar Solution",
            },
            clear=False,
        ):
            gstins = ocr.get_own_gstins()
            names = ocr.get_own_names()
            self.assertIn("08ADEPJ1064C1Z2", gstins)
            self.assertIn("08AABCP1234D1Z5", gstins)
            self.assertIn("Padmanabh Solar Solution", names)

            sample_text = (
                "TAX INVOICE\n"
                "Supplier: ACME SOLAR LTD\n"
                "Supplier GSTIN: 27AABCA1234E1Z1\n"
                "Buyer GSTIN: 08AABCP1234D1Z5\n"
                "Invoice No: INV-2026-099\n"
                "Date: 15-05-2026\n"
                "Grand Total: 11800.00\n"
            )
            fields = ocr._extract_fields(sample_text)
            self.assertIn("27AABCA1234E1Z1", fields["party_gstins"])
            self.assertIn("08AABCP1234D1Z5", fields["own_gstins_matched"])

    def test_backup_company_dry_run_and_zip(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = os.path.join(tmpdir, "data")
            cdir = os.path.join(data_dir, "100064")
            bdir = os.path.join(tmpdir, "backups")
            os.makedirs(cdir)
            with open(os.path.join(cdir, "Company.1800"), "wb") as f:
                f.write(b"FAKE_COMPANY_DATA")
            with open(os.path.join(cdir, "TranMgr.1800"), "wb") as f:
                f.write(b"FAKE_TRAN_DATA")

            fake_ini = {
                "ini_path": os.path.join(tmpdir, "tally.ini"),
                "data_dir": data_dir,
                "default_companies": "Yes",
                "load_code": "100064",
            }
            with patch.object(srv, "_read_tally_ini", return_value=fake_ini):
                preview = srv.tool_backup_company(company_number="100064", backup_dir=bdir, dry_run=True)
                self.assertTrue(preview["dry_run"])
                self.assertEqual(preview["company_number"], "100064")

                res = srv.tool_backup_company(company_number="100064", backup_dir=bdir, dry_run=False)
                self.assertTrue(res["backed_up"])
                self.assertTrue(os.path.isfile(res["backup_zip_path"]))
                self.assertEqual(res["files_archived"], 2)
                with zipfile.ZipFile(res["backup_zip_path"], "r") as zf:
                    archived = set(zf.namelist())
                self.assertIn("100064/Company.1800", archived)
                self.assertIn("100064/TranMgr.1800", archived)

    def test_reconcile_gstr2b_json_and_csv(self):
        tally_purchases_xml = """<ENVELOPE><BODY><DATA><COLLECTION>
          <VOUCHER>
            <MASTERID>101</MASTERID>
            <DATE>20260510</DATE>
            <VOUCHERTYPENAME>Purchase</VOUCHERTYPENAME>
            <VOUCHERNUMBER>P-1</VOUCHERNUMBER>
            <REFERENCE>INV-100</REFERENCE>
            <PARTYLEDGERNAME>Alpha Suppliers</PARTYLEDGERNAME>
            <PARTYGSTIN>27AABCA1111A1Z1</PARTYGSTIN>
            <ISCANCELLED>No</ISCANCELLED>
            <ISOPTIONAL>No</ISOPTIONAL>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Alpha Suppliers</LEDGERNAME><AMOUNT>11800.00</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Purchase GST 18%</LEDGERNAME><AMOUNT>-10000.00</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Input IGST</LEDGERNAME><AMOUNT>-1800.00</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
          </VOUCHER>
          <VOUCHER>
            <MASTERID>102</MASTERID>
            <DATE>20260512</DATE>
            <VOUCHERTYPENAME>Purchase</VOUCHERTYPENAME>
            <VOUCHERNUMBER>P-2</VOUCHERNUMBER>
            <REFERENCE>INV-200</REFERENCE>
            <PARTYLEDGERNAME>Beta Traders</PARTYLEDGERNAME>
            <PARTYGSTIN>08AABCB2222B1Z2</PARTYGSTIN>
            <ISCANCELLED>No</ISCANCELLED>
            <ISOPTIONAL>No</ISOPTIONAL>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Beta Traders</LEDGERNAME><AMOUNT>5900.00</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Purchase GST 18%</LEDGERNAME><AMOUNT>-5000.00</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Input CGST</LEDGERNAME><AMOUNT>-450.00</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Input SGST</LEDGERNAME><AMOUNT>-450.00</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
          </VOUCHER>
          <VOUCHER>
            <MASTERID>103</MASTERID>
            <DATE>20260515</DATE>
            <VOUCHERTYPENAME>Purchase</VOUCHERTYPENAME>
            <VOUCHERNUMBER>P-3</VOUCHERNUMBER>
            <REFERENCE>ONLY-BOOK-1</REFERENCE>
            <PARTYLEDGERNAME>Gamma Corp</PARTYLEDGERNAME>
            <PARTYGSTIN>08AABCG3333G1Z3</PARTYGSTIN>
            <ISCANCELLED>No</ISCANCELLED>
            <ISOPTIONAL>No</ISOPTIONAL>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Gamma Corp</LEDGERNAME><AMOUNT>2360.00</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Purchase GST 18%</LEDGERNAME><AMOUNT>-2000.00</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
            <ALLLEDGERENTRIES.LIST>
              <LEDGERNAME>Input IGST</LEDGERNAME><AMOUNT>-360.00</AMOUNT>
            </ALLLEDGERENTRIES.LIST>
          </VOUCHER>
        </COLLECTION></DATA></BODY></ENVELOPE>"""

        gstr2b_payload = {
            "data": {
                "docdata": {
                    "b2b": [
                        {
                            "ctin": "27AABCA1111A1Z1",
                            "trdnm": "Alpha Suppliers",
                            "inv": [
                                {"inum": "INV-100", "dt": "10-05-2026", "txval": 10000.0, "igst": 1800.0, "cgst": 0.0, "sgst": 0.0}
                            ],
                        },
                        {
                            "ctin": "08AABCB2222B1Z2",
                            "trdnm": "Beta Traders",
                            "inv": [
                                {"inum": "INV-200", "dt": "12-05-2026", "txval": 5000.0, "igst": 0.0, "cgst": 500.0, "sgst": 500.0}
                            ],
                        },
                        {
                            "ctin": "09AABCD4444D1Z4",
                            "trdnm": "Delta Missing",
                            "inv": [
                                {"inum": "PORTAL-99", "dt": "18-05-2026", "txval": 1000.0, "igst": 180.0, "cgst": 0.0, "sgst": 0.0}
                            ],
                        },
                    ]
                }
            }
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            jpath = os.path.join(tmpdir, "gstr2b.json")
            with open(jpath, "w", encoding="utf-8") as f:
                json.dump(gstr2b_payload, f)

            cpath = os.path.join(tmpdir, "gstr2b.csv")
            with open(cpath, "w", encoding="utf-8") as f:
                f.write("gstin,supplier_name,invoice_no,invoice_date,taxable_value,igst,cgst,sgst\n")
                f.write("27AABCA1111A1Z1,Alpha Suppliers,INV-100,2026-05-10,10000,1800,0,0\n")

            with patch.object(srv, "tally_post", return_value=tally_purchases_xml):
                res_json = srv.tool_reconcile_gstr2b(jpath, "2026-05-01", "2026-05-31")
                self.assertEqual(res_json["summary"]["matched_count"], 1)
                self.assertEqual(res_json["summary"]["mismatch_count"], 1)
                self.assertEqual(res_json["summary"]["only_in_gstr2b_count"], 1)
                self.assertEqual(res_json["summary"]["only_in_tally_books_count"], 1)

                res_csv = srv.tool_reconcile_gstr2b(cpath, "2026-05-01", "2026-05-31")
                self.assertEqual(res_csv["summary"]["matched_count"], 1)
                self.assertEqual(res_csv["summary"]["only_in_tally_books_count"], 2)

    def test_get_outstanding_bills_ageing(self):
        bills_xml = """<ENVELOPE><BODY><DATA><COLLECTION>
          <BILL>
            <NAME>B-10</NAME><PARENT>Party A</PARENT><BILLDATE>20260520</BILLDATE><CLOSINGBALANCE>-1000.00</CLOSINGBALANCE>
          </BILL>
          <BILL>
            <NAME>B-45</NAME><PARENT>Party B</PARENT><BILLDATE>20260415</BILLDATE><CLOSINGBALANCE>-2000.00</CLOSINGBALANCE>
          </BILL>
          <BILL>
            <NAME>B-75</NAME><PARENT>Party C</PARENT><BILLDATE>20260315</BILLDATE><CLOSINGBALANCE>-3000.00</CLOSINGBALANCE>
          </BILL>
          <BILL>
            <NAME>B-120</NAME><PARENT>Party D</PARENT><BILLDATE>20260115</BILLDATE><CLOSINGBALANCE>-4000.00</CLOSINGBALANCE>
          </BILL>
        </COLLECTION></DATA></BODY></ENVELOPE>"""

        with patch.object(srv, "tally_post", return_value=bills_xml):
            res = srv.tool_get_outstanding_bills(bill_type="Receivables", as_of_date="2026-05-30")
        self.assertEqual(res["bill_count"], 4)
        self.assertEqual(res["total_pending"], 10000.0)
        self.assertEqual(res["ageing_buckets"]["0_30"], 1000.0)
        self.assertEqual(res["ageing_buckets"]["31_60"], 2000.0)
        self.assertEqual(res["ageing_buckets"]["61_90"], 3000.0)
        self.assertEqual(res["ageing_buckets"]["90_plus"], 4000.0)

        with self.assertRaises(ValueError):
            srv.tool_get_outstanding_bills(bill_type="InvalidType")

    def test_get_ledger_statement_running_balance(self):
        fake_ledgers = {
            "ledgers": [
                {"name": "Party A", "opening_balance": -1000.0, "closing_balance": -2500.0}
            ]
        }
        vch_xml = """<ENVELOPE><BODY><DATA><COLLECTION>
          <VOUCHER>
            <MASTERID>1</MASTERID><DATE>20260505</DATE><VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>
            <VOUCHERNUMBER>S-1</VOUCHERNUMBER><NARRATION>Inv 1</NARRATION>
            <ISCANCELLED>No</ISCANCELLED><ISOPTIONAL>No</ISOPTIONAL>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Party A</LEDGERNAME><AMOUNT>-2000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
          </VOUCHER>
          <VOUCHER>
            <MASTERID>2</MASTERID><DATE>20260510</DATE><VOUCHERTYPENAME>Receipt</VOUCHERTYPENAME>
            <VOUCHERNUMBER>R-1</VOUCHERNUMBER><NARRATION>Part payment</NARRATION>
            <ISCANCELLED>No</ISCANCELLED><ISOPTIONAL>No</ISOPTIONAL>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>Party A</LEDGERNAME><AMOUNT>500.00</AMOUNT></ALLLEDGERENTRIES.LIST>
          </VOUCHER>
        </COLLECTION></DATA></BODY></ENVELOPE>"""

        with patch.object(srv, "tool_list_ledgers", return_value=fake_ledgers), \
             patch.object(srv, "tally_post", return_value=vch_xml):
            res = srv.tool_get_ledger_statement("Party A", "2026-05-01", "2026-05-31")
        self.assertEqual(res["opening_balance"], 1000.0)
        self.assertEqual(res["opening_drcr"], "Dr")
        self.assertEqual(res["transaction_count"], 2)
        self.assertEqual(res["period_total_debit"], 2000.0)
        self.assertEqual(res["period_total_credit"], 500.0)
        self.assertEqual(res["transactions"][0]["running_balance"], 3000.0)
        self.assertEqual(res["transactions"][0]["running_drcr"], "Dr")
        self.assertEqual(res["transactions"][1]["running_balance"], 2500.0)
        self.assertEqual(res["closing_balance"], 2500.0)

    def test_get_financial_summary(self):
        fake_ledgers = {
            "ledgers": [
                {"name": "Sales GST", "group": "Sales Accounts", "closing_balance": 500000.0},
                {"name": "Purchases GST", "group": "Purchase Accounts", "closing_balance": -300000.0},
                {"name": "Office Rent", "group": "Indirect Expenses", "closing_balance": -50000.0},
                {"name": "SBI Bank", "group": "Bank Accounts", "closing_balance": -150000.0},
                {"name": "Sundry Debtor 1", "group": "Sundry Debtors", "closing_balance": -100000.0},
                {"name": "Capital A/c", "group": "Capital Account", "closing_balance": 100000.0},
            ]
        }
        with patch.object(srv, "tool_list_ledgers", return_value=fake_ledgers):
            res = srv.tool_get_financial_summary()
        self.assertEqual(res["trial_balance"]["total_debit"], 600000.0)
        self.assertEqual(res["trial_balance"]["total_credit"], 600000.0)
        self.assertEqual(res["trial_balance"]["difference"], 0.0)
        self.assertEqual(res["profit_and_loss_summary"]["gross_profit"], 200000.0)
        self.assertEqual(res["profit_and_loss_summary"]["estimated_net_profit"], 150000.0)
        self.assertEqual(res["balance_sheet_snapshot"]["cash_and_bank"]["amount"], 150000.0)

    def test_batch_fix_uncertain_vouchers_limit_and_partial_skip(self):
        too_many = [{"master_id": str(i), "date": "2026-05-01"} for i in range(11)]
        with self.assertRaises(ValueError):
            srv.tool_batch_fix_uncertain_vouchers(too_many)

        def fake_fix(**kw):
            if kw.get("master_id") == "501":
                raise ValueError("Refusing to alter voucher with existing IRN/E-Way Bill.")
            return {"fixed": True, "master_id": kw.get("master_id")}

        with patch.object(srv, "tool_fix_voucher_for_gst_return", side_effect=fake_fix):
            res = srv.tool_batch_fix_uncertain_vouchers(
                [
                    {"master_id": "501", "date": "2026-05-01", "place_of_supply": "Rajasthan"},
                    {"master_id": "502", "date": "2026-05-02", "place_of_supply": "Rajasthan"},
                ],
                dry_run=True,
            )
        self.assertEqual(res["total_requested"], 2)
        self.assertEqual(res["succeeded"], 1)
        self.assertEqual(res["skipped_or_failed"], 1)
        self.assertEqual(res["results"][0]["status"], "skipped_or_error")
        self.assertEqual(res["results"][1]["status"], "ok")

    def test_audit_log_append_jsonl(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = os.path.join(tmpdir, "logs", "tally_audit.jsonl")
            with patch.object(srv, "AUDIT_LOG_PATH", log_path):
                srv._append_audit_log(
                    "tally_post_journal_voucher",
                    {"company": "Padmanabh Traders", "date": "2026-05-31", "dry_run": True},
                    status="ok",
                    summary={"balanced": True},
                )
            self.assertTrue(os.path.isfile(log_path))
            with open(log_path, "r", encoding="utf-8") as f:
                lines = [json.loads(line) for line in f if line.strip()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["tool"], "tally_post_journal_voucher")
            self.assertEqual(lines[0]["status"], "ok")
            self.assertTrue(lines[0]["dry_run"])


if __name__ == "__main__":
    unittest.main()
