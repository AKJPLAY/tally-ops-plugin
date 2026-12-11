import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import tally_mcp_server as tms


class TestV320GlobalCfoTools(unittest.TestCase):
    def test_forensic_anomaly_scan_detects_split_near_dup_round_and_sunday(self):
        mock_vs = {
            "vouchers": [
                # Split below ₹10,000 on same day for same party (total 15,000 >= 10,000)
                {"date": "20261206", "voucher_type": "Payment", "voucher_number": "P-1", "party": "Cash Vendor", "amount": 7500.0},
                {"date": "20261206", "voucher_type": "Payment", "voucher_number": "P-2", "party": "Cash Vendor", "amount": 7500.0},
                # Round-number Journal on Sunday (2026-12-06 is a Sunday!)
                {"date": "20261206", "voucher_type": "Journal", "voucher_number": "J-1", "party": "Misc Exp", "amount": 50000.0},
                # Near duplicate payment 2 days apart
                {"date": "20261208", "voucher_type": "Payment", "voucher_number": "P-3", "party": "Acme Ltd", "amount": 18450.0},
                {"date": "20261210", "voucher_type": "Payment", "voucher_number": "P-4", "party": "Acme Ltd", "amount": 18450.0},
            ]
        }
        with patch.object(tms, "tool_get_voucher_summary", return_value=mock_vs):
            res = tms.tool_run_forensic_anomaly_scan("2026-12-01", "2026-12-31")
        self.assertEqual(res["vouchers_scanned"], 5)
        self.assertEqual(res["overall_risk"], "HIGH")
        self.assertEqual(len(res["split_transaction_flags"]), 1)
        self.assertIn("Sec 40A(3)", res["split_transaction_flags"][0]["threshold_breached"])
        self.assertGreaterEqual(len(res["near_duplicate_flags"]), 1)
        self.assertEqual(len(res["round_number_entries"]), 1)
        self.assertGreaterEqual(len(res["sunday_postings"]), 1)
        self.assertIn("1", res["benford_analysis"]["digits"])

    def test_compute_and_post_depreciation_180_day_rule_and_journal(self):
        # Computers 40%: Opening 100,000 (full 40% = 40,000) + Addition 50,000 on 2026-11-15 (<180 days -> half 20% = 10,000)
        # Total Dep = 50,000, Closing WDV = 100,000
        res = tms.tool_compute_and_post_depreciation(
            fy_end_date="2027-03-31",
            assets=[
                {
                    "ledger_name": "Computers & Printers",
                    "asset_class": "computers_and_software",
                    "opening_wdv": 100000.0,
                    "additions": [{"date": "2026-11-15", "amount": 50000.0}],
                    "deletions": 0.0,
                }
            ],
            dry_run=True,
        )
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["total_depreciation"], 50000.0)
        row = res["schedule"][0]
        self.assertEqual(row["depreciation_full_rate"], 40000.0)
        self.assertEqual(row["depreciation_half_rate"], 10000.0)
        self.assertEqual(row["closing_wdv"], 100000.0)
        self.assertEqual(len(res["journal_entries"]), 2)

    def test_cfo_ratio_scorecard(self):
        mock_fin = {
            "profit_and_loss": {"sales": 1000000.0, "purchases": 600000.0, "direct_expenses": 50000.0, "gross_profit": 350000.0, "net_profit": 120000.0},
            "balance_sheet": {"current_assets": 400000.0, "current_liabilities": 200000.0, "loans_liability": 150000.0, "capital_account": 500000.0, "cash_and_bank": 90000.0},
        }
        with patch.object(tms, "tool_get_financial_summary", return_value=mock_fin):
            res = tms.tool_get_cfo_ratio_scorecard()
        self.assertEqual(res["health_status"], "HEALTHY")
        self.assertEqual(res["ratios"]["gross_profit_margin_pct"], 35.0)
        self.assertEqual(res["ratios"]["net_profit_margin_pct"], 12.0)
        self.assertEqual(res["ratios"]["current_ratio"], 2.0)
        self.assertEqual(res["ratios"]["working_capital"], 200000.0)
        self.assertEqual(res["ratios"]["debt_to_equity"], 0.3)

    def test_analyze_inventory_health(self):
        mock_items = {
            "stock_items": [
                {"name": "550W Solar Panel", "closing_balance": "-2 Nos", "closing_value": 24000.0},
                {"name": "5kW Inverter", "closing_balance": "3 Nos", "closing_value": 90000.0},
                {"name": "DC Cable", "closing_balance": "0 Mtr", "closing_value": 0.0},
                {"name": "Earthing Kit", "closing_balance": "50 Nos", "closing_value": 25000.0},
            ]
        }
        with patch.object(tms, "tool_get_stock_items", return_value=mock_items):
            res = tms.tool_analyze_inventory_health(reorder_threshold=5.0)
        self.assertEqual(res["negative_stock_count"], 1)
        self.assertEqual(res["zero_stock_count"], 1)
        self.assertEqual(res["reorder_alerts_count"], 1)
        self.assertEqual(res["top_capital_locking_items"][0]["name"], "5kW Inverter")

    def test_generate_collection_reminders_and_cashflow(self):
        mock_rec = {"bills": [{"party": "Jaipur Solar", "bill_name": "INV-10", "closing_balance": 85000.0, "overdue_days": 45}]}
        mock_pay = {"bills": [{"party": "Module Supplier", "bill_name": "SUP-2", "closing_balance": 40000.0, "overdue_days": 10}]}
        mock_fin = {"balance_sheet": {"cash_and_bank": 55000.0}}
        with patch.object(tms, "tool_get_outstanding_bills", side_effect=[mock_rec, mock_pay]), \
             patch.object(tms, "tool_get_financial_summary", return_value=mock_fin):
            res = tms.tool_generate_collection_reminders_and_cashflow(overdue_days=30, language="hinglish", sender_name="Padmanabh Traders")
        self.assertEqual(res["cashflow_projection"]["projected_net_cash_after_settlements"], 100000.0)
        self.assertEqual(res["overdue_parties_count"], 1)
        self.assertIn("Namaste Jaipur Solar", res["collection_reminders"][0]["whatsapp_or_email_draft"])


if __name__ == "__main__":
    unittest.main()
