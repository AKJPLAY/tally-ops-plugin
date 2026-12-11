#!/usr/bin/env python3
"""Unit tests for v2.8.0 Company Settings Snapshot & Restore Profile tools:
tally_save_company_profile, tally_list_company_profiles, tally_restore_company_profile."""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import tally_mcp_server as srv  # noqa: E402


class TestV280CompanyProfiles(unittest.TestCase):
    def test_save_list_and_restore_company_profile_with_tally_cfg(self):
        fake_details = {
            "name": "Padmanabh Solar Solution",
            "state": "Rajasthan",
            "features": {
                "enable_accounting": "Yes",
                "enable_inventory": "Yes",
                "enable_gst": "Yes",
                "enable_bill_wise": "Yes",
                "enable_cost_centres": "No",
                "enable_multi_godown": "Yes",
                "enable_payroll": "No",
            },
        }
        vtype_xml = """<ENVELOPE><BODY><DATA><COLLECTION>
          <VOUCHERTYPE NAME="Sales">
            <PARENT>Sales</PARENT>
            <NUMBERINGMETHOD>Automatic</NUMBERINGMETHOD>
            <PRINTAFTERSAVE>Yes</PRINTAFTERSAVE>
            <COMMONNARRATION>Yes</COMMONNARRATION>
            <PREVENTDUPLICATES>Yes</PREVENTDUPLICATES>
            <VCHPRINTTITLE>TAX INVOICE</VCHPRINTTITLE>
            <VCHPRINTJURISDICTION>Jaipur Jurisdiction</VCHPRINTJURISDICTION>
            <VCHPRINTBANKNAME>SBI Current A/c 1234</VCHPRINTBANKNAME>
            <VCHPRINTDECL>We declare that this invoice shows the actual price.</VCHPRINTDECL>
          </VOUCHERTYPE>
        </COLLECTION></DATA></BODY></ENVELOPE>"""

        with tempfile.TemporaryDirectory() as tmpdir:
            tally_dir = os.path.join(tmpdir, "tally_app")
            prof_dir = os.path.join(tmpdir, "profiles")
            os.makedirs(tally_dir)
            cfg_file = os.path.join(tally_dir, "Tally.cfg")
            ini_file = os.path.join(tally_dir, "tally.ini")
            with open(cfg_file, "w", encoding="utf-8") as f:
                f.write("PRINT_HEIGHT=11.69\nPRINT_WIDTH=8.27\n")
            with open(ini_file, "w", encoding="utf-8") as f:
                f.write("Data=C:\\TallyData\n")

            fake_ini = {"ini_path": ini_file, "data_dir": tmpdir}
            with patch.object(srv, "tool_get_company_details", return_value=fake_details), \
                 patch.object(srv, "tally_post", return_value=vtype_xml), \
                 patch.object(srv, "_read_tally_ini", return_value=fake_ini):
                saved = srv.tool_save_company_profile(
                    profile_name="Padmanabh Solar Master",
                    print_settings={"invoice_height_inches": 11.5, "invoice_width_inches": 8.0, "copies": 2},
                    profiles_dir=prof_dir,
                )

            self.assertTrue(saved["saved"])
            self.assertEqual(saved["profile_name"], "Padmanabh_Solar_Master")
            self.assertEqual(saved["voucher_types_saved"], 1)
            self.assertEqual(saved["print_settings"]["default_bank_ledger"], "SBI Current A/c 1234")
            self.assertIn("Tally.cfg", saved["config_files_backed_up"])

            # List profiles
            listed = srv.tool_list_company_profiles(profiles_dir=prof_dir)
            self.assertEqual(listed["count"], 1)
            self.assertEqual(listed["profiles"][0]["default_bank_ledger"], "SBI Current A/c 1234")
            self.assertEqual(listed["profiles"][0]["invoice_size_inches"], "8.0x11.5")

            # Restore dry_run preview onto a brand-new company
            preview = srv.tool_restore_company_profile(
                profile_name="Padmanabh Solar Master",
                target_company="Padmanabh New Branch",
                profiles_dir=prof_dir,
                dry_run=True,
            )
            self.assertTrue(preview["dry_run"])
            self.assertEqual(preview["target_company"], "Padmanabh New Branch")
            self.assertIn("<VCHPRINTBANKNAME>SBI Current A/c 1234</VCHPRINTBANKNAME>", preview["voucher_types_xml_preview"])
            self.assertIn("<VCHPRINTTITLE>TAX INVOICE</VCHPRINTTITLE>", preview["voucher_types_xml_preview"])
            self.assertTrue(preview["features_to_apply"]["enable_multi_godown"])

            # Live restore + Tally.cfg overwrite (creating .bak first)
            with open(cfg_file, "w", encoding="utf-8") as f:
                f.write("CORRUPTED_RESET_CFG\n")

            fake_ok = "<RESPONSE><ALTERED>1</ALTERED><ERRORS>0</ERRORS></RESPONSE>"
            with patch.object(srv, "tool_configure_company_features", return_value={"result": {"altered": 1}}) as mock_feat, \
                 patch.object(srv, "tally_post", return_value=fake_ok), \
                 patch.object(srv, "_read_tally_ini", return_value=fake_ini):
                restored = srv.tool_restore_company_profile(
                    profile_name="Padmanabh Solar Master",
                    target_company="Padmanabh New Branch",
                    restore_tally_cfg=True,
                    profiles_dir=prof_dir,
                    dry_run=False,
                )
            self.assertTrue(restored["restored"])
            mock_feat.assert_called_once()
            self.assertIn("Tally.cfg", restored["config_files_restored"])
            self.assertTrue(os.path.isfile(cfg_file + ".bak"))
            with open(cfg_file, "r", encoding="utf-8") as f:
                self.assertIn("PRINT_HEIGHT=11.69", f.read())


if __name__ == "__main__":
    unittest.main()
