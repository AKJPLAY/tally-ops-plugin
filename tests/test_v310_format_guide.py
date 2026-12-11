import io
import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
import tally_mcp_server as tms


class TestV310FormatGuide(unittest.TestCase):
    def test_format_guide_overview_and_partial_match(self):
        overview = tms.tool_get_tool_format_guide()
        self.assertEqual(overview["server_version"], "3.2.0")
        self.assertEqual(overview["total_tools"], 54)
        self.assertIn("dates", overview["universal_rules"])
        self.assertIn("gst_rule", overview["universal_rules"])

        guide = tms.tool_get_tool_format_guide("batch_import")
        self.assertTrue(guide["found"])
        g0 = guide["guides"][0]
        self.assertEqual(g0["tool_name"], "tally_batch_import_vouchers")
        self.assertIn("exact_example_call", g0)
        self.assertIn("file_format_example", g0)
        self.assertIn("Sales_or_Purchase_CSV_headers", g0["file_format_example"])

        missing = tms.tool_get_tool_format_guide("does_not_exist_xyz")
        self.assertFalse(missing["found"])
        self.assertIn("tally_get_tool_format_guide", missing["available_tools"])

    def test_mcp_stdio_self_healing_format_hint_on_bad_args(self):
        req = {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "tally_create_voucher_class",
                "arguments": {"wrong_param": "abc"},
            },
        }
        fake_in = io.StringIO(json.dumps(req) + "\n")
        fake_out = io.StringIO()
        with patch.object(sys, "stdin", fake_in), patch.object(sys, "stdout", fake_out):
            tms.run_mcp_stdio()
        resp = json.loads(fake_out.getvalue().strip())
        self.assertTrue(resp["result"]["isError"])
        text = resp["result"]["content"][0]["text"]
        self.assertIn("FORMAT HINT for tally_create_voucher_class", text)
        self.assertIn("required=['class_name']", text)
        self.assertIn("tally_get_tool_format_guide", text)


if __name__ == "__main__":
    unittest.main()
