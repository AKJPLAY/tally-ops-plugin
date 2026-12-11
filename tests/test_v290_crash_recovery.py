#!/usr/bin/env python3
"""Unit tests for v2.9.0 automatic pre-mutation settings snapshot & crash recovery
(_maybe_auto_snapshot_profile and tally_recover_after_crash)."""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import tally_mcp_server as srv  # noqa: E402


class TestV290CrashRecovery(unittest.TestCase):
    def test_auto_snapshot_and_one_click_crash_recovery(self):
        fake_details = {
            "name": "Padmanabh Traders",
            "state": "Rajasthan",
            "features": {
                "enable_accounting": "Yes",
                "enable_inventory": "Yes",
                "enable_gst": "Yes",
                "enable_bill_wise": "Yes",
                "enable_cost_centres": "No",
                "enable_multi_godown": "No",
                "enable_payroll": "No",
            },
        }
        vtype_xml = """<ENVELOPE><BODY><DATA><COLLECTION>
          <VOUCHERTYPE NAME="Sales">
            <PARENT>Sales</PARENT>
            <VCHPRINTTITLE>TAX INVOICE</VCHPRINTTITLE>
            <VCHPRINTBANKNAME>HDFC Bank 9876</VCHPRINTBANKNAME>
          </VOUCHERTYPE>
        </COLLECTION></DATA></BODY></ENVELOPE>"""

        with tempfile.TemporaryDirectory() as tmpdir:
            tally_dir = os.path.join(tmpdir, "tally_app")
            prof_dir = os.path.join(tmpdir, "profiles")
            os.makedirs(tally_dir)
            cfg_file = os.path.join(tally_dir, "Tally.cfg")
            ini_file = os.path.join(tally_dir, "tally.ini")
            with open(cfg_file, "w", encoding="utf-8") as f:
                f.write("GOOD_PRINT_CONFIG=1\n")
            with open(ini_file, "w", encoding="utf-8") as f:
                f.write("Data=C:\\TallyData\n")

            fake_ini = {"ini_path": ini_file, "data_dir": tmpdir}
            with patch.object(srv, "tool_get_company_details", return_value=fake_details), \
                 patch.object(srv, "tally_post", return_value=vtype_xml), \
                 patch.object(srv, "_read_tally_ini", return_value=fake_ini):
                ok = srv._maybe_auto_snapshot_profile(force=True, profiles_dir=prof_dir)
                self.assertTrue(ok)
                # Second call without force should throttle (return False)
                self.assertFalse(srv._maybe_auto_snapshot_profile(force=False, profiles_dir=prof_dir))

            # Simulate TallyPrime crash wiping Tally.cfg and going offline
            with open(cfg_file, "w", encoding="utf-8") as f:
                f.write("WIPED_AFTER_CRASH=0\n")

            with patch.object(srv, "tool_check_connection", return_value={"connected": False}):
                prev = srv.tool_recover_after_crash(profiles_dir=prof_dir, dry_run=True)
            self.assertTrue(prev["dry_run"])
            self.assertFalse(prev["tally_currently_running"])
            self.assertEqual(len(prev["recovery_plan"]), 3)

            # Live crash recovery: restores Tally.cfg BEFORE relaunching, launches Tally, restores F11 & VoucherType
            call_order = []

            def fake_launch(wait_ready=True):
                # At launch time, Tally.cfg must ALREADY be restored!
                with open(cfg_file, "r", encoding="utf-8") as f:
                    content = f.read()
                self.assertIn("GOOD_PRINT_CONFIG=1", content)
                call_order.append("launch")
                return {"launched": True, "ready": True}

            def fake_restore(**kw):
                call_order.append("restore")
                return {"restored": True}

            with patch.object(srv, "tool_check_connection", return_value={"connected": False}), \
                 patch.object(srv, "_read_tally_ini", return_value=fake_ini), \
                 patch.object(srv, "tool_launch", side_effect=fake_launch), \
                 patch.object(srv, "tool_restore_company_profile", side_effect=fake_restore):
                rec = srv.tool_recover_after_crash(profiles_dir=prof_dir, dry_run=False)

            self.assertTrue(rec["recovered"])
            self.assertTrue(rec["tally_was_down"])
            self.assertIn("Tally.cfg", rec["config_files_restored_before_launch"])
            self.assertEqual(call_order, ["launch", "restore"])


if __name__ == "__main__":
    unittest.main()
