#!/usr/bin/env python3
"""Unit tests for TallyPrime Company Creation, Offline Folder Inspection, Details, and F11 Configuration tools."""

import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SERVER_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server"))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import tally_mcp_server as srv  # noqa: E402


def _make_fake_company_binary(name: str, guid: str, version: str = "TallyPrime - 7.0") -> bytes:
    """Build a minimal synthetic Company.900/.1800 binary header with UTF-16LE tagged fields."""
    def pack_field(tag_bytes: bytes, text: str) -> bytes:
        enc = (text + "\x00").encode("utf-16le")
        return tag_bytes + b"\x00\x0f" + struct.pack("<H", len(enc)) + enc

    return (
        b"\x00" * 64
        + pack_field(b"\x1b\x00", name)
        + pack_field(b"\x1c\x00", name)
        + pack_field(b"\x1d\x00", "Jaipur, Rajasthan")
        + pack_field(b"\x1e\x00", guid)
        + pack_field(b"\xea\x03", version)
    )


class TestCompanyTools(unittest.TestCase):
    def test_sendkeys_escaping(self):
        raw = "A+B (Pvt) [100%] ^2 ~test {x}"
        escaped = srv._escape_sendkeys(raw)
        self.assertEqual(
            escaped,
            "A{+}B {(}Pvt{)} {[}100{%}{]} {^}2 {~}test {{}x{}}",
        )

    def test_ps_single_quote(self):
        self.assertEqual(srv._ps_single_quote("O'Brien & Co"), "'O''Brien & Co'")

    def test_offline_inspect_company_folder(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cdir = os.path.join(tmpdir, "10001")
            os.makedirs(cdir)
            with open(os.path.join(cdir, "Company.900"), "wb") as f:
                f.write(_make_fake_company_binary("Venkateshwara Traders", "4f3f4b54-ded8-4f7d-9d4e-4b3b175d09d9"))
            with open(os.path.join(cdir, "TranMgr.900"), "wb") as f:
                f.write(b"\x00" * 16384)  # 16 KB -> non-empty

            meta = srv._inspect_company_folder(cdir)
            self.assertTrue(meta["valid_tally_folder"])
            self.assertEqual(meta["data_format"], ".900")
            self.assertEqual(meta["name"], "Venkateshwara Traders")
            self.assertEqual(meta["guid"], "4f3f4b54-ded8-4f7d-9d4e-4b3b175d09d9")
            self.assertFalse(meta["is_likely_blank_template"])

    def test_create_company_ui_dry_run_with_gstin(self):
        base14 = "08AABCU9603R1Z"
        chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        factor, total = 1, 0
        for ch in base14:
            d = factor * chars.index(ch)
            factor = 1 if factor == 2 else 2
            total += (d // 36) + (d % 36)
        valid_gstin = base14 + chars[(36 - (total % 36)) % 36]

        res = srv.tool_create_company(
            name="PADMANABH ENERGY PVT LTD",
            address_lines=["Plot 12, Industrial Area", "Chomu, Jaipur"],
            pincode="303702",
            financial_year_from="2026-04-01",
            gstin=valid_gstin,
            dry_run=True,
        )
        self.assertTrue(res["dry_run"])
        self.assertEqual(res["mode"], "ui")
        self.assertEqual(res["financial_year_from"], "20260401")
        self.assertEqual(res["state"], "Rajasthan")
        self.assertTrue(res["gstin_validation"]["valid"])
        self.assertIn("<ISGSTON>Yes</ISGSTON>", res["f11_xml_preview"])
        self.assertIn(f"<GSTIN>{valid_gstin}</GSTIN>", res["f11_xml_preview"])
        self.assertTrue(any("Alt+K" in s for s in res["ui_steps"]))

    def test_create_company_invalid_gstin_rejected(self):
        with self.assertRaises(ValueError):
            srv.tool_create_company(name="BAD GST CO", gstin="08AABCU9603R1Z0", dry_run=True)

    def test_create_company_books_before_fy_rejected(self):
        with self.assertRaises(ValueError):
            srv.tool_create_company(
                name="BAD DATES CO",
                financial_year_from="2026-04-01",
                books_from="2026-03-01",
                dry_run=True,
            )

    def test_create_company_clone_mode_and_non_empty_guard(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tpl_dir = os.path.join(tmpdir, "100001")
            os.makedirs(tpl_dir)
            with open(os.path.join(tpl_dir, "Company.1800"), "wb") as f:
                f.write(_make_fake_company_binary("BLANK TEMPLATE", "11111111-2222-3333-4444-555555555555"))
            with open(os.path.join(tpl_dir, "TranMgr.1800"), "wb") as f:
                f.write(b"\x00" * 512)  # <= 8 KB -> blank template

            pop_dir = os.path.join(tmpdir, "100002")
            os.makedirs(pop_dir)
            with open(os.path.join(pop_dir, "Company.900"), "wb") as f:
                f.write(_make_fake_company_binary("POPULATED CO", "aaaa1111-2222-3333-4444-555555555555"))
            with open(os.path.join(pop_dir, "TranMgr.900"), "wb") as f:
                f.write(b"\x00" * 32768)  # 32 KB -> populated!

            fake_ini = {
                "ini_path": os.path.join(tmpdir, "tally.ini"),
                "data_dir": tmpdir,
                "default_companies": "Yes",
                "load_code": "100001",
            }
            with patch.object(srv, "_read_tally_ini", return_value=fake_ini):
                # Populated folder blocked by default
                with self.assertRaises(ValueError):
                    srv.tool_create_company(name="ACCIDENTAL CLONE", mode="clone", template_company_number="100002")

                # Blank template succeeds and picks next folder 100003
                res = srv.tool_create_company(
                    name="CLONED CO",
                    mode="clone",
                    template_company_number="100001",
                    dry_run=False,
                )
            self.assertTrue(res["created"])
            self.assertEqual(res["new_company_number"], "100003")
            self.assertTrue(os.path.isfile(os.path.join(tmpdir, "100003", "Company.1800")))

    def test_create_company_import_zip_mode(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = os.path.join(tmpdir, "data")
            os.makedirs(data_dir)
            zpath = os.path.join(tmpdir, "demo.zip")
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr("10001/Company.900", _make_fake_company_binary("Demo Traders", "abcd-1234"))
                zf.writestr("10001/TranMgr.900", b"\x00" * 1024)

            fake_ini = {
                "ini_path": os.path.join(tmpdir, "tally.ini"),
                "data_dir": data_dir,
                "default_companies": "Yes",
                "load_code": "",
            }
            with patch.object(srv, "_read_tally_ini", return_value=fake_ini):
                res = srv.tool_create_company(
                    name="Demo Traders",
                    mode="import_zip",
                    zip_path=zpath,
                )
            self.assertTrue(res["created"])
            self.assertEqual(res["new_company_number"], "10001")
            self.assertEqual(res["company_metadata"]["name"], "Demo Traders")
            self.assertEqual(res["company_metadata"]["data_format"], ".900")
            self.assertIn(".900 format", res["next_step"])

    def test_configure_company_features_mocked_xml(self):
        fake_resp = "<RESPONSE><ALTERED>1</ALTERED><ERRORS>0</ERRORS></RESPONSE>"
        fake_details = {"name": "TEST CO", "features": {"enable_gst": "Yes"}}
        with patch.object(srv, "tally_post", return_value=fake_resp) as mock_post, \
             patch.object(srv, "tool_get_company_details", return_value=fake_details):
            res = srv.tool_configure_company_features(
                company="TEST CO",
                state="Rajasthan",
                enable_gst=True,
                enable_bill_wise=True,
                enable_multi_godown=True,
            )
            posted_xml = mock_post.call_args[0][0]
            self.assertIn('<COMPANY NAME="TEST CO" ACTION="Alter">', posted_xml)
            self.assertIn("<ISMULTIGODOWNON>Yes</ISMULTIGODOWNON>", posted_xml)
            self.assertIn("<ISGSTON>Yes</ISGSTON>", posted_xml)
            self.assertEqual(res["result"]["altered"], 1)

    def test_get_company_details_mocked(self):
        sample_xml = """<ENVELOPE><BODY><DATA><COLLECTION>
          <COMPANY NAME="DEMO CO">
            <CURRCMP>DEMO CO</CURRCMP>
            <MAILINGNAME>DEMO CO</MAILINGNAME>
            <COMPANYNUMBER>100065</COMPANYNUMBER>
            <STARTINGFROM>20260401</STARTINGFROM>
            <BOOKSFROM>20260401</BOOKSFROM>
            <STATENAME>Rajasthan</STATENAME>
            <COUNTRYNAME>India</COUNTRYNAME>
            <ISACCOUNTINGON>Yes</ISACCOUNTINGON>
            <ISINVENTORYON>Yes</ISINVENTORYON>
            <ISGSTON>Yes</ISGSTON>
            <ADDRESS.LIST><ADDRESS>Jaipur</ADDRESS></ADDRESS.LIST>
          </COMPANY>
        </COLLECTION></DATA></BODY></ENVELOPE>"""
        with patch.object(srv, "tally_post", return_value=sample_xml):
            info = srv.tool_get_company_details(company="DEMO CO")
        self.assertEqual(info["name"], "DEMO CO")
        self.assertEqual(info["company_number"], "100065")
        self.assertEqual(info["address_lines"], ["Jaipur"])
        self.assertEqual(info["features"]["enable_gst"], "Yes")

    def test_mcp_registry_and_stdio_tools_list(self):
        names = {t["name"] for t in srv.TOOLS_SCHEMA}
        self.assertEqual(len(srv.TOOLS_SCHEMA), 54)
        self.assertEqual(names, set(srv.TOOL_HANDLERS.keys()))
        for expected in (
            "tally_get_company_details",
            "tally_create_company",
            "tally_configure_company_features",
            "tally_backup_company",
            "tally_reconcile_gstr2b",
            "tally_get_outstanding_bills",
            "tally_get_ledger_statement",
            "tally_get_financial_summary",
            "tally_batch_fix_uncertain_vouchers",
        ):
            self.assertIn(expected, names)

        script_path = os.path.join(SERVER_DIR, "tally_mcp_server.py")
        req_lines = (
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n"
        )
        proc = subprocess.run(
            [sys.executable, script_path],
            input=req_lines,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        responses = [json.loads(line) for line in proc.stdout.strip().splitlines()]
        self.assertEqual(responses[0]["result"]["serverInfo"]["version"], "3.2.0")
        self.assertEqual(len(responses[1]["result"]["tools"]), 54)


if __name__ == "__main__":
    unittest.main()
