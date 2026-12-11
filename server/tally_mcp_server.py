#!/usr/bin/env python3
"""
Local TallyPrime MCP Server & CLI Bridge (Zero External Dependencies) — v2.3.0
Talks directly to TallyPrime XML HTTP Server (default http://127.0.0.1:9000).
All Tally operations, GSTIN validation, duplicate checks, 70:30 solar sales
invoices, safe Master-ID alter/cancel, bank reconciliation, GST audits, and
CSV/JSON imports run 100% locally with zero cloud/Google API calls.
"""

from collections import defaultdict
import csv
import datetime
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from xml.sax.saxutils import escape as xml_escape

SERVER_VERSION = "2.4.0"


def _load_local_env() -> None:
    """Load per-PC overrides from ../local.env (git-ignored) if present."""
    plugin_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env_path = os.path.join(plugin_root, "local.env")
    if not os.path.isfile(env_path):
        return
    with open(env_path, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if k and k not in os.environ:
                os.environ[k] = v


_load_local_env()

TALLY_URL = os.environ.get("TALLY_URL", "http://127.0.0.1:9000")
TALLY_EXE = os.environ.get("TALLY_EXE", r"C:\Program Files\TallyPrime\tally.exe")
TALLY_INI = os.environ.get("TALLY_INI", r"C:\Program Files\TallyPrime\tally.ini")
DEFAULT_TIMEOUT = int(os.environ.get("TALLY_TIMEOUT", "25"))
SELECTED_COMPANY = os.environ.get("TALLY_COMPANY", "").strip()

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKUP_DIR = os.environ.get("TALLY_BACKUP_DIR", "").strip() or os.path.join(PLUGIN_ROOT, "backups")
AUDIT_LOG_PATH = os.environ.get("TALLY_AUDIT_LOG", "").strip() or os.path.join(PLUGIN_ROOT, "logs", "tally_audit.jsonl")

MUTATING_TOOLS = {
    "tally_create_company",
    "tally_configure_company_features",
    "tally_backup_company",
    "tally_create_or_update_ledger",
    "tally_create_or_update_stock_item",
    "tally_create_or_update_gst_classification",
    "tally_create_or_update_stock_group",
    "tally_post_purchase_voucher",
    "tally_post_sales_voucher",
    "tally_post_payment_receipt",
    "tally_post_journal_voucher",
    "tally_post_contra_voucher",
    "tally_post_credit_debit_note",
    "tally_alter_or_cancel_voucher",
    "tally_fix_voucher_for_gst_return",
    "tally_batch_fix_uncertain_vouchers",
    "tally_import_csv_purchases",
    "tally_compute_gst_setoff",
}


def _append_audit_log(tool_name: str, args: dict, status: str, summary: dict = None, error: str = "") -> None:
    """Append a local JSONL audit record for write/alter/backup operations (never writes to stdout)."""
    try:
        log_dir = os.path.dirname(AUDIT_LOG_PATH)
        if log_dir:
            os.makedirs(log_dir, exist_ok=True)
        record = {
            "timestamp": datetime.datetime.now().isoformat(timespec="seconds"),
            "tool": tool_name,
            "company": (args or {}).get("company") or SELECTED_COMPANY or "(active)",
            "dry_run": bool((args or {}).get("dry_run", False)),
            "status": status,
            "args_keys": sorted(list((args or {}).keys())),
        }
        if summary is not None:
            record["summary"] = summary
        if error:
            record["error"] = str(error)[:500]
        with open(AUDIT_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


STATE_CODES = {
    "01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab",
    "04": "Chandigarh", "05": "Uttarakhand", "06": "Haryana",
    "07": "Delhi", "08": "Rajasthan", "09": "Uttar Pradesh",
    "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh",
    "13": "Nagaland", "14": "Manipur", "15": "Mizoram",
    "16": "Tripura", "17": "Meghalaya", "18": "Assam",
    "19": "West Bengal", "20": "Jharkhand", "21": "Odisha",
    "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat",
    "26": "Dadra & Nagar Haveli and Daman & Diu", "27": "Maharashtra",
    "29": "Karnataka", "30": "Goa", "31": "Lakshadweep",
    "32": "Kerala", "33": "Tamil Nadu", "34": "Puducherry",
    "35": "Andaman & Nicobar Islands", "36": "Telangana",
    "37": "Andhra Pradesh", "38": "Ladakh",
}


# ---------------------------------------------------------------------------
# Low-level Tally HTTP & XML Helpers
# ---------------------------------------------------------------------------

def sanitize_tally_xml(xml_text: str) -> str:
    """Strip invalid XML 1.0 control bytes and numeric entities like &#4;."""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", xml_text)
    cleaned = re.sub(r"&#0*(?:[0-8]|1[12]|1[4-9]|2\d|3[01]);", "", cleaned)
    return cleaned


def tally_post(xml_str: str, timeout: int = DEFAULT_TIMEOUT) -> str:
    data = xml_str.encode("utf-8")
    req = urllib.request.Request(
        TALLY_URL,
        data=data,
        headers={"Content-Type": "text/xml; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                text = raw.decode("utf-16", errors="replace")
            else:
                text = raw.decode("utf-8", errors="replace")
            return sanitize_tally_xml(text)
    except urllib.error.URLError as e:
        raise RuntimeError(f"TallyPrime not reachable at {TALLY_URL}: {e}")
    except TimeoutError:
        raise RuntimeError(
            f"TallyPrime request timed out after {timeout}s. "
            "Ensure TallyPrime is on Gateway of Tally (no modal dialog open)."
        )


def parse_xml_safe(xml_text: str) -> ET.Element:
    return ET.fromstring(sanitize_tally_xml(xml_text))


def parse_import_result(xml_text: str) -> dict:
    try:
        root = parse_xml_safe(xml_text)
    except ET.ParseError:
        return {"raw": xml_text}
    res = {}
    for tag in (
        "CREATED", "ALTERED", "DELETED", "CANCELLED",
        "COMBINED", "IGNORED", "ERRORS", "EXCEPTIONS",
        "LINEERROR", "LASTVCHID",
    ):
        el = root.find(f".//{tag}")
        if el is not None and el.text is not None:
            val = el.text.strip()
            res[tag.lower()] = int(val) if val.isdigit() else val
    return res


def fmt_amt(val: float) -> str:
    return f"{float(val):.2f}"


def norm_date(date_str: str) -> str:
    """Normalize YYYY-MM-DD or DD-MM-YYYY or DD/MM/YYYY or YYYYMMDD -> YYYYMMDD."""
    s = (date_str or "").strip()
    if re.fullmatch(r"\d{8}", s):
        return s
    m = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        return f"{int(m.group(1)):04d}{int(m.group(2)):02d}{int(m.group(3)):02d}"
    m = re.fullmatch(r"(\d{1,2})[-/](\d{1,2})[-/](\d{2,4})", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 100:
            y += 2000
        return f"{y:04d}{mo:02d}{d:02d}"
    raise ValueError(f"Invalid date format '{date_str}'. Use YYYY-MM-DD or YYYYMMDD.")


def _sv_company_tag(company: str = "") -> str:
    """Return <SVCURRENTCOMPANY> tag using explicit company override or SELECTED_COMPANY."""
    target = (company or "").strip() or SELECTED_COMPANY
    if target:
        return f"<SVCURRENTCOMPANY>{xml_escape(target)}</SVCURRENTCOMPANY>"
    return ""


def _import_request_desc(report_name: str, company: str = "") -> str:
    sv = _sv_company_tag(company)
    sv_block = f"<STATICVARIABLES>{sv}</STATICVARIABLES>" if sv else ""
    return f"<REQUESTDESC><REPORTNAME>{xml_escape(report_name)}</REPORTNAME>{sv_block}</REQUESTDESC>"


# ---------------------------------------------------------------------------
# Pure Local Utility: Modulo-36 Indian GSTIN Validator
# ---------------------------------------------------------------------------

def validate_gstin(gstin: str) -> dict:
    g = (gstin or "").strip().upper()
    if len(g) != 15 or not re.fullmatch(r"\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]", g):
        return {"gstin": g, "valid": False, "error": "Invalid 15-character GSTIN pattern"}
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    factor = 1
    total = 0
    for ch in g[:14]:
        cp = chars.index(ch)
        digit = factor * cp
        factor = 1 if factor == 2 else 2
        total += (digit // 36) + (digit % 36)
    expected = chars[(36 - (total % 36)) % 36]
    valid = (g[14] == expected)
    state_code = g[:2]
    return {
        "gstin": g,
        "valid": valid,
        "expected_checksum": expected,
        "actual_checksum": g[14],
        "pan": g[2:12],
        "state_code": state_code,
        "state_name": STATE_CODES.get(state_code, "Unknown"),
    }


# ---------------------------------------------------------------------------
# Tally Company / Connection / Launch Tools
# ---------------------------------------------------------------------------

def _read_tally_ini() -> dict:
    info = {"ini_path": TALLY_INI, "data_dir": r"C:\Users\Public\TallyPrime\data", "default_companies": "", "load_code": ""}
    if not os.path.exists(TALLY_INI):
        return info
    with open(TALLY_INI, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if s.startswith("Data="):
                info["data_dir"] = s.split("=", 1)[1].strip()
            elif s.startswith("Default Companies="):
                info["default_companies"] = s.split("=", 1)[1].strip()
            elif s.startswith("Load="):
                info["load_code"] = s.split("=", 1)[1].strip()
    return info


def _update_tally_ini_load(company_number: str) -> dict:
    code = re.sub(r"\D", "", str(company_number or ""))
    if not code:
        raise ValueError("Valid numeric company_number (e.g. '100001') is required to update tally.ini.")
    if not os.path.exists(TALLY_INI):
        raise FileNotFoundError(f"tally.ini not found at {TALLY_INI}")
    bak_path = TALLY_INI + ".bak"
    if not os.path.exists(bak_path):
        shutil.copy2(TALLY_INI, bak_path)
    with open(TALLY_INI, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    new_lines = []
    found_load = False
    found_def = False
    for line in lines:
        if line.strip().startswith("Default Companies="):
            new_lines.append("Default Companies=Yes\n")
            found_def = True
        elif line.strip().startswith("Load="):
            new_lines.append(f"Load={code}\n")
            found_load = True
        else:
            new_lines.append(line)
    if not found_def:
        new_lines.append("Default Companies=Yes\n")
    if not found_load:
        new_lines.append(f"Load={code}\n")
    with open(TALLY_INI, "w", encoding="utf-8") as f:
        f.writelines(new_lines)
    return {"ini_updated": True, "load_code": code, "backup_path": bak_path}


def _read_tally_tagged_u16(buf: bytes, tag_bytes: bytes) -> list:
    """Read length-prefixed UTF-16LE strings (tag + 0x000f + uint16 byte_len) from Company.900/.1800."""
    vals = []
    idx = 0
    marker = tag_bytes + b"\x00\x0f"
    while True:
        pos = buf.find(marker, idx)
        if pos == -1 or pos + 6 > len(buf):
            break
        blen = struct.unpack_from("<H", buf, pos + 4)[0]
        if 2 <= blen <= 512 and pos + 6 + blen <= len(buf):
            raw = buf[pos + 6 : pos + 6 + blen]
            s = re.split(r"[\x00-\x1f\u0800-\uffff]", raw.decode("utf-16le", errors="ignore"), maxsplit=1)[0].strip()
            if s:
                vals.append(s)
        idx = pos + 4
    return vals


def _inspect_company_folder(folder_path: str) -> dict:
    """
    Read offline metadata from a Tally company data folder (Company.900 or Company.1800)
    without requiring TallyPrime to be running.
    """
    info = {
        "company_number": os.path.basename(folder_path.rstrip("/\\")),
        "path": folder_path,
        "valid_tally_folder": False,
        "data_format": "",
        "name": "",
        "mailing_name": "",
        "address_lines": [],
        "guid": "",
        "tally_version": "",
        "tran_size_kb": 0.0,
        "total_size_kb": 0.0,
        "is_likely_blank_template": False,
    }
    if not os.path.isdir(folder_path):
        return info

    files_lower = {}
    total_bytes = 0
    for entry in os.listdir(folder_path):
        full = os.path.join(folder_path, entry)
        if os.path.isfile(full):
            sz = os.path.getsize(full)
            total_bytes += sz
            files_lower[entry.lower()] = (full, sz)
    info["total_size_kb"] = round(total_bytes / 1024.0, 2)

    cmp_file = None
    for ext in (".1800", ".900"):
        key = f"company{ext}"
        if key in files_lower:
            cmp_file = files_lower[key][0]
            info["data_format"] = ext
            info["valid_tally_folder"] = True
            tran_key = f"tranmgr{ext}"
            if tran_key in files_lower:
                info["tran_size_kb"] = round(files_lower[tran_key][1] / 1024.0, 2)
            break

    if cmp_file:
        try:
            with open(cmp_file, "rb") as _cf:
                buf = _cf.read()
            names = _read_tally_tagged_u16(buf, b"\x1b\x00")
            mailings = _read_tally_tagged_u16(buf, b"\x1c\x00")
            addrs = _read_tally_tagged_u16(buf, b"\x1d\x00")
            guids = _read_tally_tagged_u16(buf, b"\x1e\x00")
            vers = _read_tally_tagged_u16(buf, b"\xea\x03")
            if names:
                info["name"] = names[0]
            if mailings:
                info["mailing_name"] = mailings[0]
            if addrs:
                info["address_lines"] = addrs
            if guids:
                info["guid"] = guids[0]
            if vers:
                info["tally_version"] = vers[0]
        except Exception:
            pass
        # A freshly created empty company has a tiny TranMgr file (<= 8 KB)
        info["is_likely_blank_template"] = info["tran_size_kb"] <= 8.0

    return info


def tool_list_data_companies() -> dict:
    ini = _read_tally_ini()
    disk_folders = []
    disk_companies = []
    data_dir = ini["data_dir"]
    if os.path.isdir(data_dir):
        for entry in sorted(os.listdir(data_dir)):
            full = os.path.join(data_dir, entry)
            if os.path.isdir(full) and entry.isdigit():
                disk_folders.append(entry)
                disk_companies.append(_inspect_company_folder(full))
    live = {"connected": False, "active_company": "", "loaded_companies": []}
    try:
        live = tool_check_connection()
    except Exception:
        pass
    return {
        "data_dir": data_dir,
        "default_startup_load": ini["load_code"],
        "selected_mcp_company": SELECTED_COMPANY or live.get("active_company", ""),
        "disk_company_numbers": disk_folders,
        "disk_companies": disk_companies,
        "tally_connected": live.get("connected", False),
        "tally_active_company": live.get("active_company", ""),
        "loaded_companies": live.get("loaded_companies", []),
    }


def tool_select_company(
    company_name: str = "",
    company_number: str = "",
    set_as_default_startup: bool = False,
) -> dict:
    global SELECTED_COMPANY
    live_loaded = []
    live_connected = False
    try:
        status = tool_check_connection()
        live_connected = status.get("connected", False)
        live_loaded = status.get("loaded_companies", [])
    except Exception:
        pass

    target_name = company_name.strip()
    target_num = re.sub(r"\D", "", str(company_number or ""))

    for c in live_loaded:
        if target_name and c["name"].lower() == target_name.lower():
            target_name = c["name"]
            if not target_num:
                target_num = c["company_number"]
        elif target_num and c["company_number"] == target_num:
            if not target_name:
                target_name = c["name"]

    if target_name:
        SELECTED_COMPANY = target_name

    ini_res = None
    if set_as_default_startup:
        if not target_num:
            raise ValueError("Pass company_number (e.g. '100001') to set default startup company in tally.ini.")
        ini_res = _update_tally_ini_load(target_num)

    is_loaded_now = any(
        (target_name and c["name"].lower() == target_name.lower())
        or (target_num and c["company_number"] == target_num)
        for c in live_loaded
    )
    return {
        "selected_mcp_company": SELECTED_COMPANY,
        "company_number": target_num,
        "tally_connected": live_connected,
        "currently_loaded_in_tally": is_loaded_now,
        "ini_update": ini_res,
        "note": (
            "Company is loaded in TallyPrime; all MCP tools will target it."
            if is_loaded_now
            else "Company is not currently open in TallyPrime. Open it in TallyPrime (or restart TallyPrime if set_as_default_startup=True)."
        ),
    }


def tool_launch(company_number: str = "", wait_seconds: int = 15) -> dict:
    ini_res = None
    if company_number:
        ini_res = _update_tally_ini_load(company_number)

    try:
        status = tool_check_connection()
        return {
            "launched": False,
            "already_running": True,
            "ini_update": ini_res,
            "status": status,
        }
    except Exception:
        pass

    if not os.path.exists(TALLY_EXE):
        raise FileNotFoundError(f"TallyPrime executable not found at {TALLY_EXE}")

    try:
        os.startfile(TALLY_EXE)
    except Exception:
        DETACHED = 0x00000008
        NEW_GROUP = 0x00000200
        subprocess.Popen(
            [TALLY_EXE],
            cwd=os.path.dirname(TALLY_EXE),
            creationflags=DETACHED | NEW_GROUP,
            close_fds=True,
        )

    deadline = time.time() + max(3, int(wait_seconds))
    while time.time() < deadline:
        time.sleep(1.5)
        try:
            status = tool_check_connection()
            return {
                "launched": True,
                "already_running": False,
                "ini_update": ini_res,
                "status": status,
            }
        except Exception:
            continue

    return {
        "launched": True,
        "already_running": False,
        "connected": False,
        "ini_update": ini_res,
        "warning": (
            f"Launched {TALLY_EXE}, but port 9000 did not respond within {wait_seconds}s. "
            "If TallyPrime is on a startup/license prompt or invoked from a headless shell, "
            "open TallyPrime on the desktop."
        ),
    }


def tool_check_connection() -> dict:
    xml = """<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>CmpCheck</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="CmpCheck">
        <TYPE>Company</TYPE>
        <COMPUTE>CurrCmp : ##SVCurrentCompany</COMPUTE>
        <FETCH>Name, CompanyNumber, StartingFrom, BooksFrom, NumLedgers</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    resp = tally_post(xml, timeout=10)
    root = parse_xml_safe(resp)
    companies = []
    active = ""
    for cmp_el in root.findall(".//COLLECTION/COMPANY"):
        name = cmp_el.attrib.get("NAME") or (cmp_el.findtext("NAME") or "").strip()
        curr = (cmp_el.findtext("CURRCMP") or "").strip()
        if curr:
            active = curr
        companies.append({
            "name": name,
            "company_number": (cmp_el.findtext("COMPANYNUMBER") or "").strip(),
            "starting_from": (cmp_el.findtext("STARTINGFROM") or "").strip(),
            "num_ledgers": (cmp_el.findtext("NUMLEDGERS") or "").strip(),
        })
    return {
        "connected": True,
        "server_version": SERVER_VERSION,
        "tally_url": TALLY_URL,
        "selected_mcp_company": SELECTED_COMPANY,
        "active_company": active,
        "loaded_companies": companies,
    }



def _default_indian_fy_start() -> str:
    """Return current Indian Financial Year start date as YYYYMMDD (April 1)."""
    today = datetime.date.today()
    fy_year = today.year if today.month >= 4 else today.year - 1
    return f"{fy_year:04d}0401"


def _fmt_tally_ui_date(yyyymmdd: str) -> str:
    """Format YYYYMMDD -> DD-MM-YYYY for TallyPrime UI entry."""
    d = norm_date(yyyymmdd)
    return f"{d[6:8]}-{d[4:6]}-{d[0:4]}"


def _escape_sendkeys(text: str) -> str:
    """Escape special SendKeys metacharacters (+ ^ % ~ ( ) { } [ ]) for Windows Forms SendKeys."""
    out = []
    for ch in (text or ""):
        if ch in "+^%~(){}[]":
            out.append("{" + ch + "}")
        elif ch in ("\r", "\n"):
            continue
        else:
            out.append(ch)
    return "".join(out)


def _ps_single_quote(text: str) -> str:
    """Safely wrap text in a PowerShell single-quoted literal."""
    return "'" + (text or "").replace("'", "''") + "'"


def _next_company_folder_number(data_dir: str, preferred_width: int = 0) -> str:
    """
    Compute the next unused Tally company folder number, preserving existing
    5-digit (e.g. 10001 -> 10002) or 6-digit (e.g. 100064 -> 100065) conventions.
    """
    existing = []
    widths = []
    if os.path.isdir(data_dir):
        for entry in os.listdir(data_dir):
            full = os.path.join(data_dir, entry)
            if os.path.isdir(full) and entry.isdigit():
                existing.append(int(entry))
                widths.append(len(entry))
    if existing:
        width = preferred_width or max(widths)
        next_num = max(existing) + 1
        return str(next_num).zfill(width)
    if preferred_width == 5:
        return "10001"
    return "100001"


def _build_company_create_ps_script(
    name: str,
    mailing_name: str,
    address_lines: list,
    state: str,
    country: str,
    pincode: str,
    telephone: str,
    mobile: str,
    fax: str,
    email: str,
    website: str,
    fy_ui_date: str,
    books_ui_date: str,
    key_delay_ms: int = 180,
    save_delay_ms: int = 3200,
) -> tuple[str, list]:
    """
    Build a zero-dependency Windows PowerShell script that activates the running
    TallyPrime window and fills the native Alt+K -> C (Create Company) form.
    Returns (ps_script_text, human_readable_steps).
    """
    steps = []
    ps_cmds = [
        "$ErrorActionPreference = 'Stop'",
        "Add-Type -AssemblyName System.Windows.Forms",
        "Add-Type @'",
        "using System;",
        "using System.Runtime.InteropServices;",
        "public class TallyWin32 {",
        "  [DllImport(\"user32.dll\")] public static extern bool SetForegroundWindow(IntPtr hWnd);",
        "  [DllImport(\"user32.dll\")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);",
        "}",
        "'@",
        "$proc = Get-Process -Name 'tally' -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1",
        "if (-not $proc) { throw 'TallyPrime window not found. Launch TallyPrime on the desktop first.' }",
        "[TallyWin32]::ShowWindow($proc.MainWindowHandle, 9) | Out-Null",
        "[TallyWin32]::SetForegroundWindow($proc.MainWindowHandle) | Out-Null",
        f"Start-Sleep -Milliseconds {max(350, int(key_delay_ms) * 2)}",
    ]

    def send(keys: str, label: str, delay: int = None) -> None:
        d = int(key_delay_ms if delay is None else delay)
        ps_cmds.append(f"[System.Windows.Forms.SendKeys]::SendWait({_ps_single_quote(keys)})")
        ps_cmds.append(f"Start-Sleep -Milliseconds {d}")
        steps.append(label)

    # Open Company menu (Alt+K) -> Create (C)
    send("%k", "Open Company menu (Alt+K)", delay=max(450, key_delay_ms * 2))
    send("c", "Select Create Company (C)", delay=max(650, key_delay_ms * 3))

    # 1. Company Name
    send(_escape_sendkeys(name) + "{ENTER}", f"Company Name: {name}")

    # 2. Mailing Name (auto-filled by Tally; override only if different)
    if mailing_name and mailing_name.strip() != name.strip():
        send("^a" + _escape_sendkeys(mailing_name.strip()) + "{ENTER}", f"Mailing Name: {mailing_name.strip()}")
    else:
        send("{ENTER}", f"Mailing Name: {name} (default)")

    # 3. Address (multi-line; blank Enter finishes address block)
    clean_addr = [str(a).strip() for a in (address_lines or []) if str(a).strip()]
    if clean_addr:
        for idx, line in enumerate(clean_addr, 1):
            send(_escape_sendkeys(line) + "{ENTER}", f"Address line {idx}: {line}")
        send("{ENTER}", "Finish Address block")
    else:
        send("{ENTER}", "Skip Address")

    # 4. State
    if state:
        send(_escape_sendkeys(state) + "{ENTER}", f"State: {state}", delay=max(250, key_delay_ms))
    else:
        send("{ENTER}", "State: (default)")

    # 5. Country (TallyPrime auto-fills India for Indian states)
    if country and country.strip().lower() != "india":
        send(_escape_sendkeys(country.strip()) + "{ENTER}", f"Country: {country.strip()}")
    else:
        send("{ENTER}", "Country: India (default)")

    # 6. Pincode, Telephone, Mobile, Fax, Email, Website
    for fld_label, val in (
        ("Pincode", pincode),
        ("Telephone", telephone),
        ("Mobile", mobile),
        ("Fax", fax),
        ("E-mail", email),
        ("Website", website),
    ):
        v = (val or "").strip()
        if v:
            send(_escape_sendkeys(v) + "{ENTER}", f"{fld_label}: {v}")
        else:
            send("{ENTER}", f"{fld_label}: (blank)")

    # 7. Financial Year begins from & Books beginning from
    send(_escape_sendkeys(fy_ui_date) + "{ENTER}", f"Financial Year begins from: {fy_ui_date}")
    send(_escape_sendkeys(books_ui_date) + "{ENTER}", f"Books beginning from: {books_ui_date}")

    # 8. Save Company Creation screen (Ctrl+A) and accept post-creation F11 Features screen (Ctrl+A)
    send("^a", "Accept & Create Company (Ctrl+A)", delay=max(1500, int(save_delay_ms)))
    send("^a", "Accept post-creation F11 Features screen (Ctrl+A)", delay=max(800, key_delay_ms * 4))

    return "\n".join(ps_cmds), steps


def tool_get_company_details(company: str = "") -> dict:
    """Fetch full live profile and F11 feature flags for a loaded TallyPrime company."""
    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>CmpDetails</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>{_sv_company_tag(company)}</STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="CmpDetails">
        <TYPE>Company</TYPE>
        <COMPUTE>CurrCmp : ##SVCurrentCompany</COMPUTE>
        <FETCH>Name, MailingName, CompanyNumber, StartingFrom, BooksFrom, StateName, CountryName, PinCode, PhoneNumber, MobileNumbers, Email, Website, IsAccountingOn, IsInventoryOn, IsIntegrated, IsBillWiseOn, IsCostCentresOn, IsMultiGodownOn, IsInvoicingOn, UseZeroEntries, IsMultiCurrencyOn, IsGSTOn, Address</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    resp = tally_post(xml, timeout=15)
    root = parse_xml_safe(resp)
    target = (company or "").strip() or SELECTED_COMPANY
    matched = None
    all_loaded = []
    for cmp_el in root.findall(".//COLLECTION/COMPANY"):
        cname = (cmp_el.attrib.get("NAME") or (cmp_el.findtext("NAME") or "")).strip()
        if not cname:
            continue
        curr = (cmp_el.findtext("CURRCMP") or "").strip()
        addrs = [
            (a.text or "").strip()
            for a in cmp_el.findall(".//ADDRESS.LIST/ADDRESS")
            if (a.text or "").strip()
        ]
        rec = {
            "name": cname,
            "mailing_name": (cmp_el.findtext("MAILINGNAME") or "").strip(),
            "company_number": (cmp_el.findtext("COMPANYNUMBER") or "").strip(),
            "starting_from": (cmp_el.findtext("STARTINGFROM") or "").strip(),
            "books_from": (cmp_el.findtext("BOOKSFROM") or "").strip(),
            "address_lines": addrs,
            "state": (cmp_el.findtext("STATENAME") or "").strip(),
            "country": (cmp_el.findtext("COUNTRYNAME") or "").strip(),
            "pincode": (cmp_el.findtext("PINCODE") or "").strip(),
            "telephone": (cmp_el.findtext("PHONENUMBER") or "").strip(),
            "mobile": (cmp_el.findtext("MOBILENUMBERS") or "").strip(),
            "email": (cmp_el.findtext("EMAIL") or "").strip(),
            "website": (cmp_el.findtext("WEBSITE") or "").strip(),
            "features": {
                "maintain_accounts": (cmp_el.findtext("ISACCOUNTINGON") or "").strip(),
                "enable_inventory": (cmp_el.findtext("ISINVENTORYON") or "").strip(),
                "integrate_accounts_inventory": (cmp_el.findtext("ISINTEGRATED") or "").strip(),
                "enable_bill_wise": (cmp_el.findtext("ISBILLWISEON") or "").strip(),
                "enable_cost_centres": (cmp_el.findtext("ISCOSTCENTRESON") or "").strip(),
                "enable_multi_godown": (cmp_el.findtext("ISMULTIGODOWNON") or "").strip(),
                "enable_invoicing": (cmp_el.findtext("ISINVOICINGON") or "").strip(),
                "enable_zero_valued": (cmp_el.findtext("USEZEROENTRIES") or "").strip(),
                "enable_multi_currency": (cmp_el.findtext("ISMULTICURRENCYON") or "").strip(),
                "enable_gst": (cmp_el.findtext("ISGSTON") or "").strip(),
            },
        }
        all_loaded.append(rec)
        if target and cname.lower() == target.lower():
            matched = rec
        elif not target and curr and cname.lower() == curr.lower():
            matched = rec
    if matched is None and all_loaded:
        matched = all_loaded[0]
    if matched is None:
        raise RuntimeError("No loaded company found in TallyPrime.")
    return matched


def _bool_yes_no(val) -> str:
    return "Yes" if bool(val) else "No"


def tool_configure_company_features(
    company: str = "",
    mailing_name: str = "",
    address_lines: list = None,
    state: str = "",
    country: str = "",
    pincode: str = "",
    telephone: str = "",
    mobile: str = "",
    email: str = "",
    website: str = "",
    maintain_accounts: bool = None,
    enable_bill_wise: bool = None,
    enable_cost_centres: bool = None,
    enable_inventory: bool = None,
    integrate_accounts_inventory: bool = None,
    enable_multi_godown: bool = None,
    enable_invoicing: bool = None,
    enable_zero_valued: bool = None,
    enable_multi_currency: bool = None,
    enable_gst: bool = None,
    gstin: str = "",
    gst_reg_type: str = "Regular",
    gst_applicable_from: str = "",
    dry_run: bool = False,
) -> dict:
    """
    Configure an existing loaded TallyPrime company's profile and F11 Features
    (Accounts, Inventory, Bill-wise, Multi-Godown, GST, etc.) via XML HTTP Alter.
    """
    target_company = (company or "").strip() or SELECTED_COMPANY
    if not target_company and not dry_run:
        status = tool_check_connection()
        target_company = (status.get("active_company") or "").strip()
    if not target_company:
        raise ValueError("Pass 'company' name or select an active company first.")

    gstin_clean = (gstin or "").strip().upper()
    gstin_info = None
    if gstin_clean:
        gstin_info = validate_gstin(gstin_clean)
        if not gstin_info["valid"]:
            raise ValueError(f"GSTIN checksum failed for '{gstin_clean}': {gstin_info}")
        if not state and gstin_info["state_name"] != "Unknown":
            state = gstin_info["state_name"]
        if enable_gst is None:
            enable_gst = True

    esc_name = xml_escape(target_company)
    parts = [
        f'<COMPANY NAME="{esc_name}" ACTION="Alter">',
        f"  <NAME>{esc_name}</NAME>",
    ]
    if mailing_name:
        parts.append(f"  <MAILINGNAME>{xml_escape(mailing_name.strip())}</MAILINGNAME>")
    if address_lines:
        clean_addr = [str(a).strip() for a in address_lines if str(a).strip()]
        if clean_addr:
            parts.append('  <ADDRESS.LIST TYPE="String">')
            for line in clean_addr:
                parts.append(f"    <ADDRESS>{xml_escape(line)}</ADDRESS>")
            parts.append("  </ADDRESS.LIST>")
    if state:
        parts.append(f"  <STATENAME>{xml_escape(state.strip())}</STATENAME>")
    if country:
        parts.append(f"  <COUNTRYNAME>{xml_escape(country.strip())}</COUNTRYNAME>")
    if pincode:
        parts.append(f"  <PINCODE>{xml_escape(str(pincode).strip())}</PINCODE>")
    if telephone:
        parts.append(f"  <PHONENUMBER>{xml_escape(str(telephone).strip())}</PHONENUMBER>")
    if mobile:
        parts.append(f"  <MOBILENUMBERS>{xml_escape(str(mobile).strip())}</MOBILENUMBERS>")
    if email:
        parts.append(f"  <EMAIL>{xml_escape(email.strip())}</EMAIL>")
    if website:
        parts.append(f"  <WEBSITE>{xml_escape(website.strip())}</WEBSITE>")

    flag_map = (
        ("ISACCOUNTINGON", maintain_accounts),
        ("ISBILLWISEON", enable_bill_wise),
        ("ISCOSTCENTRESON", enable_cost_centres),
        ("ISINVENTORYON", enable_inventory),
        ("ISINTEGRATED", integrate_accounts_inventory),
        ("ISMULTIGODOWNON", enable_multi_godown),
        ("ISINVOICINGON", enable_invoicing),
        ("USEZEROENTRIES", enable_zero_valued),
        ("ISMULTICURRENCYON", enable_multi_currency),
        ("ISGSTON", enable_gst),
    )
    for tag, flag_val in flag_map:
        if flag_val is not None:
            parts.append(f"  <{tag}>{_bool_yes_no(flag_val)}</{tag}>")

    if gstin_clean:
        app_from = norm_date(gst_applicable_from) if gst_applicable_from else _default_indian_fy_start()
        reg_t = (gst_reg_type or "Regular").strip()
        parts.extend([
            "  <GSTREGISTRATIONDETAILS.LIST>",
            f"    <FROMDATE>{app_from}</FROMDATE>",
            f"    <STATE>{xml_escape((state or '').strip())}</STATE>",
            f"    <REGISTRATIONTYPE>{xml_escape(reg_t)}</REGISTRATIONTYPE>",
            f"    <GSTIN>{xml_escape(gstin_clean)}</GSTIN>",
            "  </GSTREGISTRATIONDETAILS.LIST>",
        ])

    parts.append("</COMPANY>")
    env = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        f"<BODY><IMPORTDATA>{_import_request_desc('All Masters', target_company)}"
        f'<REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">'
        f"{''.join(parts)}</TALLYMESSAGE></REQUESTDATA>"
        "</IMPORTDATA></BODY></ENVELOPE>"
    )

    if dry_run:
        return {
            "dry_run": True,
            "company": target_company,
            "gstin_validation": gstin_info,
            "xml": env,
        }

    res = parse_import_result(tally_post(env, timeout=20))
    live_details = None
    try:
        live_details = tool_get_company_details(company=target_company)
    except Exception:
        pass
    return {
        "company": target_company,
        "gstin_validation": gstin_info,
        "result": res,
        "live_details": live_details,
    }


def tool_create_company(
    name: str,
    mailing_name: str = "",
    address_lines: list = None,
    state: str = "Rajasthan",
    country: str = "India",
    pincode: str = "",
    telephone: str = "",
    mobile: str = "",
    fax: str = "",
    email: str = "",
    website: str = "",
    financial_year_from: str = "",
    books_from: str = "",
    enable_gst: bool = False,
    gstin: str = "",
    gst_reg_type: str = "Regular",
    maintain_accounts: bool = True,
    enable_bill_wise: bool = True,
    enable_inventory: bool = True,
    integrate_accounts_inventory: bool = True,
    enable_cost_centres: bool = False,
    enable_multi_godown: bool = False,
    mode: str = "ui",
    template_company_number: str = "",
    zip_path: str = "",
    allow_non_empty_template: bool = False,
    select_after_create: bool = True,
    set_as_default_startup: bool = False,
    wait_seconds: int = 15,
    key_delay_ms: int = 180,
    dry_run: bool = False,
) -> dict:
    """
    Create a new company in TallyPrime and optionally configure F11/GST features.

    Because TallyPrime's XML HTTP API (port 9000) does not support initializing a
    new company database via <COMPANY ACTION="Create">, this tool supports two
    zero-dependency local modes:
      - mode="ui" (default): Activates the running TallyPrime window on Windows
        via PowerShell Win32 + SendKeys (Alt+K -> C), fills the native Company
        Creation screen, verifies creation via port 9000, and applies F11/GST
        settings over XML HTTP.
      - mode="clone": Headless folder clone from an existing blank template
        company folder (template_company_number) in tally.ini's data_dir to the
        next available numeric company folder code.
    """
    global SELECTED_COMPANY
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("'name' (Company Name) is required.")

    mode_l = (mode or "ui").strip().lower()
    if mode_l not in ("ui", "clone", "import_zip"):
        raise ValueError("mode must be 'ui', 'clone', or 'import_zip'.")

    fy_yyyymmdd = norm_date(financial_year_from) if financial_year_from else _default_indian_fy_start()
    books_yyyymmdd = norm_date(books_from) if books_from else fy_yyyymmdd
    if books_yyyymmdd < fy_yyyymmdd:
        raise ValueError(
            f"books_from ({books_yyyymmdd}) cannot be earlier than financial_year_from ({fy_yyyymmdd})."
        )

    gstin_clean = (gstin or "").strip().upper()
    gstin_info = None
    resolved_state = (state or "").strip()
    if gstin_clean:
        gstin_info = validate_gstin(gstin_clean)
        if not gstin_info["valid"]:
            raise ValueError(f"GSTIN checksum failed for '{gstin_clean}': {gstin_info}")
        if (not resolved_state or resolved_state.lower() == "rajasthan") and gstin_info["state_name"] != "Unknown":
            # If user didn't explicitly override state away from default, prefer GSTIN state
            if not state or gstin_info["state_name"].lower() != "rajasthan":
                resolved_state = gstin_info["state_name"]
        enable_gst = True

    ini = _read_tally_ini()
    data_dir = ini["data_dir"]

    # --- Mode: Import Company Data Archive (.zip, e.g. TallyPrime_Demo.zip or blank template zip) ---
    if mode_l == "import_zip":
        if not zip_path or not os.path.isfile(zip_path):
            raise FileNotFoundError(f"Company archive zip not found: {zip_path}")
        with zipfile.ZipFile(zip_path, "r") as zf:
            members = [m for m in zf.namelist() if not m.endswith("/")]
            cmp_members = [
                m for m in members
                if os.path.basename(m).lower() in ("company.900", "company.1800")
            ]
            if not cmp_members:
                raise ValueError(
                    "Archive does not contain a valid Tally company file (Company.900 or Company.1800)."
                )
            src_prefix = os.path.dirname(cmp_members[0])
            src_folder_name = os.path.basename(src_prefix) if src_prefix else ""
            pref_width = len(src_folder_name) if src_folder_name.isdigit() else 0
            new_code = _next_company_folder_number(data_dir, preferred_width=pref_width)
            dst_dir = os.path.join(data_dir, new_code)
            if dry_run:
                return {
                    "dry_run": True,
                    "mode": "import_zip",
                    "zip_path": zip_path,
                    "archive_company_file": cmp_members[0],
                    "target_company_number": new_code,
                    "target_dir": dst_dir,
                    "file_count": len(members),
                    "set_as_default_startup": set_as_default_startup,
                }
            os.makedirs(dst_dir, exist_ok=False)
            extracted = 0
            for m in members:
                if src_prefix and not m.startswith(src_prefix + "/"):
                    continue
                rel = m[len(src_prefix) + 1 :] if src_prefix else m
                fname = os.path.basename(rel)
                if not fname or "/" in rel or "\\" in rel or rel.startswith(".."):
                    continue
                with zf.open(m, "r") as src_f, open(os.path.join(dst_dir, fname), "wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
                extracted += 1
        meta = _inspect_company_folder(dst_dir)
        ini_res = _update_tally_ini_load(new_code) if set_as_default_startup else None
        migration_note = (
            " Note: this archive uses legacy .900 format; TallyPrime 6+/7.x will prompt to migrate it on first open."
            if meta.get("data_format") == ".900"
            else ""
        )
        return {
            "created": True,
            "mode": "import_zip",
            "new_company_number": new_code,
            "company_dir": dst_dir,
            "files_extracted": extracted,
            "company_metadata": meta,
            "ini_update": ini_res,
            "next_step": (
                f"Installed company archive into folder {new_code} ({meta.get('name') or clean_name})."
                f"{migration_note} Open it in TallyPrime (or restart if set_as_default_startup=True)."
            ),
        }

    # --- Mode: Headless Template Clone ---
    if mode_l == "clone":
        tpl_code = re.sub(r"\D", "", str(template_company_number or ""))
        if not tpl_code:
            raise ValueError("template_company_number (e.g. '100001') is required when mode='clone'.")
        src_dir = os.path.join(data_dir, tpl_code)
        tpl_meta = _inspect_company_folder(src_dir) if os.path.isdir(src_dir) else None
        new_code = _next_company_folder_number(data_dir, preferred_width=len(tpl_code))
        dst_dir = os.path.join(data_dir, new_code)
        if dry_run:
            return {
                "dry_run": True,
                "mode": "clone",
                "name": clean_name,
                "source_template_dir": src_dir,
                "source_template_metadata": tpl_meta,
                "target_company_number": new_code,
                "target_dir": dst_dir,
                "gstin_validation": gstin_info,
                "set_as_default_startup": set_as_default_startup,
            }
        if not os.path.isdir(src_dir):
            raise FileNotFoundError(f"Template company folder not found: {src_dir}")
        if not tpl_meta["valid_tally_folder"]:
            raise ValueError(
                f"Folder {src_dir} is not a valid Tally company folder (missing Company.900 / Company.1800)."
            )
        if not tpl_meta["is_likely_blank_template"] and not allow_non_empty_template:
            raise ValueError(
                f"Template folder {tpl_code} ('{tpl_meta['name']}') already has {tpl_meta['tran_size_kb']} KB "
                "of transactions (TranMgr). Use a blank template folder or pass allow_non_empty_template=True."
            )
        shutil.copytree(src_dir, dst_dir)
        ini_res = _update_tally_ini_load(new_code) if set_as_default_startup else None
        return {
            "created": True,
            "mode": "clone",
            "name": clean_name,
            "source_template_number": tpl_code,
            "source_template_metadata": tpl_meta,
            "new_company_number": new_code,
            "company_dir": dst_dir,
            "ini_update": ini_res,
            "next_step": (
                f"Cloned template {tpl_code} ({tpl_meta['data_format']}) -> {new_code}. Open company {new_code} "
                "in TallyPrime (or restart TallyPrime if set_as_default_startup=True), then run "
                "tally_configure_company_features to set profile/F11/GST details."
            ),
        }

    # --- Mode: Native Windows UI Automation + Post-Create XML F11 Config ---
    fy_ui = _fmt_tally_ui_date(fy_yyyymmdd)
    books_ui = _fmt_tally_ui_date(books_yyyymmdd)
    ps_script, ui_steps = _build_company_create_ps_script(
        name=clean_name,
        mailing_name=(mailing_name or "").strip() or clean_name,
        address_lines=address_lines or [],
        state=resolved_state,
        country=(country or "India").strip(),
        pincode=pincode,
        telephone=telephone,
        mobile=mobile,
        fax=fax,
        email=email,
        website=website,
        fy_ui_date=fy_ui,
        books_ui_date=books_ui,
        key_delay_ms=key_delay_ms,
    )

    f11_preview = tool_configure_company_features(
        company=clean_name,
        mailing_name=(mailing_name or "").strip(),
        address_lines=address_lines,
        state=resolved_state,
        country=(country or "India").strip(),
        pincode=pincode,
        telephone=telephone,
        mobile=mobile,
        email=email,
        website=website,
        maintain_accounts=maintain_accounts,
        enable_bill_wise=enable_bill_wise,
        enable_cost_centres=enable_cost_centres,
        enable_inventory=enable_inventory,
        integrate_accounts_inventory=integrate_accounts_inventory,
        enable_multi_godown=enable_multi_godown,
        enable_gst=enable_gst,
        gstin=gstin_clean,
        gst_reg_type=gst_reg_type,
        gst_applicable_from=fy_yyyymmdd,
        dry_run=True,
    )

    if dry_run:
        return {
            "dry_run": True,
            "mode": "ui",
            "name": clean_name,
            "financial_year_from": fy_yyyymmdd,
            "books_from": books_yyyymmdd,
            "state": resolved_state,
            "gstin_validation": gstin_info,
            "ui_steps": ui_steps,
            "f11_xml_preview": f11_preview["xml"],
        }

    if os.name != "nt":
        raise RuntimeError(
            "tally_create_company (mode='ui') requires Windows with TallyPrime running on the desktop."
        )

    # Pre-flight: verify TallyPrime is reachable & company doesn't already exist
    status_before = tool_check_connection()
    for c in status_before.get("loaded_companies", []):
        if c["name"].strip().lower() == clean_name.lower():
            raise ValueError(
                f"Company '{c['name']}' (#{c['company_number']}) is already loaded in TallyPrime."
            )

    before_folders = set()
    if os.path.isdir(data_dir):
        before_folders = {
            e for e in os.listdir(data_dir)
            if os.path.isdir(os.path.join(data_dir, e)) and e.isdigit()
        }

    # Execute zero-dependency PowerShell UI sequence
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        capture_output=True,
        text=True,
        timeout=max(30, int(wait_seconds) + 20),
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"TallyPrime UI automation failed (exit {proc.returncode}): {(proc.stderr or proc.stdout).strip()}"
        )

    # Poll port 9000 until the new company appears in loaded_companies
    deadline = time.time() + max(5, int(wait_seconds))
    created_rec = None
    while time.time() < deadline:
        time.sleep(1.2)
        try:
            st = tool_check_connection()
            for c in st.get("loaded_companies", []):
                if c["name"].strip().lower() == clean_name.lower():
                    created_rec = c
                    break
            if created_rec:
                break
        except Exception:
            continue

    after_folders = set()
    if os.path.isdir(data_dir):
        after_folders = {
            e for e in os.listdir(data_dir)
            if os.path.isdir(os.path.join(data_dir, e)) and e.isdigit()
        }
    new_folders = sorted(after_folders - before_folders)
    new_company_num = (
        (created_rec.get("company_number") if created_rec else "")
        or (new_folders[0] if new_folders else "")
    )

    if not created_rec:
        return {
            "created": False,
            "verified": False,
            "mode": "ui",
            "name": clean_name,
            "detected_new_folders": new_folders,
            "warning": (
                f"UI keystrokes were sent, but '{clean_name}' was not detected on port 9000 within {wait_seconds}s. "
                "Check TallyPrime on screen (a modal prompt or F11 screen may still be open)."
            ),
        }

    if select_after_create:
        SELECTED_COMPANY = created_rec["name"]

    ini_res = None
    if set_as_default_startup and new_company_num:
        ini_res = _update_tally_ini_load(new_company_num)

    # Post-creation F11 + GST configuration via XML HTTP
    f11_res = None
    if (
        enable_gst
        or gstin_clean
        or enable_cost_centres
        or enable_multi_godown
        or not enable_inventory
        or not enable_bill_wise
        or not integrate_accounts_inventory
    ):
        try:
            f11_res = tool_configure_company_features(
                company=created_rec["name"],
                maintain_accounts=maintain_accounts,
                enable_bill_wise=enable_bill_wise,
                enable_cost_centres=enable_cost_centres,
                enable_inventory=enable_inventory,
                integrate_accounts_inventory=integrate_accounts_inventory,
                enable_multi_godown=enable_multi_godown,
                enable_gst=enable_gst,
                gstin=gstin_clean,
                gst_reg_type=gst_reg_type,
                gst_applicable_from=fy_yyyymmdd,
            )
        except Exception as e:
            f11_res = {"warning": f"Company created, but post-create F11 XML alter failed: {e}"}

    return {
        "created": True,
        "verified": True,
        "mode": "ui",
        "company": created_rec,
        "company_number": new_company_num,
        "selected_mcp_company": SELECTED_COMPANY,
        "gstin_validation": gstin_info,
        "f11_configuration": f11_res,
        "ini_update": ini_res,
    }


# ---------------------------------------------------------------------------
# Master & Query Tools (Ledgers, Stock Items, Bank Statement, GST Audit)
# ---------------------------------------------------------------------------

def tool_list_ledgers(
    group: str = "",
    search: str = "",
    include_zero: bool = True,
    company: str = "",
) -> dict:
    grp_clean = (group or "").strip()
    childof_xml = ""
    if grp_clean:
        childof_xml = f"<CHILDOF>{xml_escape(grp_clean)}</CHILDOF><BELONGSTO>Yes</BELONGSTO>"

    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>LedList</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>{_sv_company_tag(company)}</STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="LedList">
        <TYPE>Ledger</TYPE>
        {childof_xml}
        <FETCH>Name, Parent, OpeningBalance, ClosingBalance, IncomeTaxNumber, LedgerMobile, Email, LedGSTRegDetails.GSTIN</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    resp = tally_post(xml, timeout=25)
    root = parse_xml_safe(resp)
    search_l = (search or "").strip().lower()
    ledgers = []
    for el in root.findall(".//LEDGER"):
        name = (el.attrib.get("NAME") or (el.findtext("NAME") or "")).strip()
        if not name:
            continue
        parent = (el.findtext("PARENT") or "").strip()
        if search_l and search_l not in name.lower():
            continue
        op_raw = (el.findtext("OPENINGBALANCE") or "0").strip()
        cl_raw = (el.findtext("CLOSINGBALANCE") or "0").strip()
        try:
            op_val = float(op_raw) if op_raw else 0.0
        except ValueError:
            op_val = 0.0
        try:
            cl_val = float(cl_raw) if cl_raw else 0.0
        except ValueError:
            cl_val = 0.0
        if not include_zero and cl_val == 0.0 and op_val == 0.0:
            continue
        gstin_el = el.find(".//LEDGSTREGDETAILS.LIST/GSTIN")
        gstin = (gstin_el.text or "").strip() if gstin_el is not None else ""
        ledgers.append({
            "name": name,
            "group": parent,
            "opening_balance": op_val,
            "closing_balance": cl_val,
            "closing_drcr": "Dr" if cl_val < 0 else ("Cr" if cl_val > 0 else "Nil"),
            "gstin": gstin,
            "pan": (el.findtext("INCOMETAXNUMBER") or "").strip(),
            "mobile": (el.findtext("LEDGERMOBILE") or "").strip(),
            "email": (el.findtext("EMAIL") or "").strip(),
        })
    return {"company": company or SELECTED_COMPANY or "(active)", "count": len(ledgers), "ledgers": ledgers}


def tool_get_stock_items(search: str = "", company: str = "") -> dict:
    """Fetch live StockItem BASEUNITS and closing qty; flags 'Not Applicable' units."""
    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>StockList</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>{_sv_company_tag(company)}</STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="StockList">
        <TYPE>StockItem</TYPE>
        <FETCH>Name, Parent, BaseUnits, ClosingBalance</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    resp = tally_post(xml, timeout=25)
    root = parse_xml_safe(resp)
    search_l = (search or "").strip().lower()
    items = []
    for el in root.findall(".//STOCKITEM"):
        name = (el.attrib.get("NAME") or (el.findtext("NAME") or "")).strip()
        if not name:
            continue
        if search_l and search_l not in name.lower():
            continue
        unit = (el.findtext("BASEUNITS") or "").strip()
        is_valid_unit = bool(unit) and "not applicable" not in unit.lower()
        items.append({
            "name": name,
            "group": (el.findtext("PARENT") or "").strip(),
            "base_unit": unit,
            "unit_valid": is_valid_unit,
            "closing_qty": (el.findtext("CLOSINGBALANCE") or "").strip(),
        })
    return {"company": company or SELECTED_COMPANY or "(active)", "count": len(items), "items": items}


def tool_get_voucher_summary(company: str = "", from_date: str = "", to_date: str = "") -> dict:
    dt_tags = ""
    if from_date:
        dt_tags += f"<SVFROMDATE>{norm_date(from_date)}</SVFROMDATE>"
    if to_date:
        dt_tags += f"<SVTODATE>{norm_date(to_date)}</SVTODATE>"
    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>VchSum</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>{_sv_company_tag(company)}{dt_tags}</STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="VchSum">
        <TYPE>Voucher</TYPE>
        <FETCH>VoucherTypeName, Date, IsCancelled</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    resp = tally_post(xml, timeout=25)
    root = parse_xml_safe(resp)
    by_type = {}
    cancelled = 0
    total = 0
    for v in root.findall(".//COLLECTION/VOUCHER"):
        if (v.findtext("ISCANCELLED") or "").strip().lower() == "yes":
            cancelled += 1
            continue
        vt = (v.findtext("VOUCHERTYPENAME") or "Unknown").strip()
        by_type[vt] = by_type.get(vt, 0) + 1
        total += 1
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "total_active_vouchers": total,
        "cancelled_vouchers": cancelled,
        "by_type": by_type,
    }


def tool_get_bank_statement(
    bank_ledger: str,
    from_date: str,
    to_date: str,
    company: str = "",
) -> dict:
    """Fetch live bank closing balance and all vouchers touching bank_ledger in date range."""
    fd = norm_date(from_date)
    td = norm_date(to_date)
    bank_l = bank_ledger.strip().lower()

    # 1. Live Closing Balance of bank_ledger
    led_res = tool_list_ledgers(group="Bank Accounts", company=company)
    bank_cb = None
    bank_drcr = ""
    exact_bank_name = bank_ledger.strip()
    for l in led_res["ledgers"]:
        if l["name"].strip().lower() == bank_l:
            bank_cb = abs(l["closing_balance"])
            bank_drcr = l["closing_drcr"]
            exact_bank_name = l["name"]
            break

    # 2. Vouchers in date range
    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>BankVch</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES>
      <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      {_sv_company_tag(company)}
      <SVFROMDATE>{fd}</SVFROMDATE>
      <SVTODATE>{td}</SVTODATE>
    </STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="BankVch">
        <TYPE>Voucher</TYPE>
        <FETCH>MasterID, Date, VoucherTypeName, VoucherNumber, IsCancelled, Narration, AllLedgerEntries.LedgerName, AllLedgerEntries.Amount</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    root = parse_xml_safe(tally_post(xml, timeout=25))
    txns = []
    for v in root.findall(".//VOUCHER"):
        if (v.findtext("ISCANCELLED") or "").strip().lower() == "yes":
            continue
        dt = (v.findtext("DATE") or "").strip()
        if dt < fd or dt > td:
            continue
        ents = [
            ((e.findtext("LEDGERNAME") or "").strip(), float(e.findtext("AMOUNT") or 0.0))
            for e in v.findall("ALLLEDGERENTRIES.LIST")
        ]
        bank_hits = [amt for name, amt in ents if name.lower() == bank_l]
        if not bank_hits:
            continue
        b_amt = sum(bank_hits)  # Tally: negative = Dr (Receipt into bank), positive = Cr (Payment out)
        others = [name for name, _ in ents if name.lower() != bank_l]
        txns.append({
            "master_id": (v.findtext("MASTERID") or "").strip(),
            "date": dt,
            "voucher_type": (v.findtext("VOUCHERTYPENAME") or "").strip(),
            "voucher_number": (v.findtext("VOUCHERNUMBER") or "").strip(),
            "party": others[0] if len(others) == 1 else ", ".join(others),
            "direction": "CR" if b_amt < 0 else "DR",
            "amount": round(abs(b_amt), 2),
            "narration": (v.findtext("NARRATION") or "").strip(),
        })
    txns.sort(key=lambda x: (x["date"], x["master_id"]))
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "bank_ledger": exact_bank_name,
        "live_closing_balance": bank_cb,
        "live_closing_drcr": bank_drcr,
        "from_date": fd,
        "to_date": td,
        "count": len(txns),
        "transactions": txns,
    }


def _classify_gst_head(ledger_name: str) -> str:
    u = (ledger_name or "").upper().strip()
    if "ROUND" in u:
        return ""
    if "IGST" in u or "INTEGRATED" in u:
        return "IGST"
    if "CGST" in u or "CENTRAL TAX" in u:
        return "CGST"
    if "SGST" in u or "UTGST" in u or "STATE TAX" in u:
        return "SGST"
    return ""


def tool_get_gst_summary(
    from_date: str = "20260401",
    to_date: str = "20261130",
    company: str = "",
) -> dict:
    """Month-by-month GST Input vs Output audit from live TallyPrime."""
    fd = norm_date(from_date)
    td = norm_date(to_date)

    # 1. Opening balances of Duties & Taxes GST ledgers
    duties = tool_list_ledgers(group="Duties & Taxes", company=company)
    opening_itc = {"IGST": 0.0, "CGST": 0.0, "SGST": 0.0}
    for l in duties["ledgers"]:
        head = _classify_gst_head(l["name"])
        if head:
            # Tally: negative = Dr (ITC asset), positive = Cr (Liability)
            opening_itc[head] += -l["opening_balance"]

    # 2. Vouchers in period
    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>GstVch</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES>
      <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      {_sv_company_tag(company)}
      <SVFROMDATE>{fd}</SVFROMDATE>
      <SVTODATE>{td}</SVTODATE>
    </STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="GstVch">
        <TYPE>Voucher</TYPE>
        <FETCH>Date, VoucherTypeName, IsCancelled, IsOptional, AllLedgerEntries.LedgerName, AllLedgerEntries.Amount, LedgerEntries.LedgerName, LedgerEntries.Amount</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    root = parse_xml_safe(tally_post(xml, timeout=30))
    monthly = defaultdict(lambda: {
        "purchase_input": {"IGST": 0.0, "CGST": 0.0, "SGST": 0.0},
        "sales_output": {"IGST": 0.0, "CGST": 0.0, "SGST": 0.0},
        "other_itc_adj": {"IGST": 0.0, "CGST": 0.0, "SGST": 0.0},
    })
    for v in root.findall(".//VOUCHER"):
        if (v.findtext("ISCANCELLED") or "").strip().lower() == "yes":
            continue
        if (v.findtext("ISOPTIONAL") or "").strip().lower() == "yes":
            continue
        dt = (v.findtext("DATE") or "").strip()
        if dt < fd or dt > td:
            continue
        ym = dt[:6]
        vtu = (v.findtext("VOUCHERTYPENAME") or "").strip().upper()
        entries = v.findall("ALLLEDGERENTRIES.LIST") or v.findall("LEDGERENTRIES.LIST")
        for e in entries:
            head = _classify_gst_head(e.findtext("LEDGERNAME") or "")
            if not head:
                continue
            amt = float(e.findtext("AMOUNT") or 0.0)
            if abs(amt) < 0.001:
                continue
            if "PURCHASE" in vtu:
                monthly[ym]["purchase_input"][head] += -amt
            elif "SALES" in vtu:
                monthly[ym]["sales_output"][head] += amt
            else:
                monthly[ym]["other_itc_adj"][head] += -amt

    rows = []
    cum = dict(opening_itc)
    for ym in sorted(monthly.keys()):
        m = monthly[ym]
        p_tot = round(sum(m["purchase_input"].values()), 2)
        s_tot = round(sum(m["sales_output"].values()), 2)
        o_tot = round(sum(m["other_itc_adj"].values()), 2)
        for h in ("IGST", "CGST", "SGST"):
            cum[h] += m["purchase_input"][h] - m["sales_output"][h] + m["other_itc_adj"][h]
        rows.append({
            "month": ym,
            "purchase_input": p_tot,
            "sales_output": s_tot,
            "other_itc_adj": o_tot,
            "month_net_itc": round(p_tot - s_tot + o_tot, 2),
            "cumulative_itc": {k: round(v, 2) for k, v in cum.items()},
            "cumulative_total": round(sum(cum.values()), 2),
        })

    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "from_date": fd,
        "to_date": td,
        "opening_itc_from_duties": {k: round(v, 2) for k, v in opening_itc.items()},
        "opening_total": round(sum(opening_itc.values()), 2),
        "months": rows,
        "closing_itc": {k: round(v, 2) for k, v in cum.items()},
        "closing_total": round(sum(cum.values()), 2),
    }


# ---------------------------------------------------------------------------
# Write Tools (Ledgers, Purchase, Sales 70:30, Payment/Receipt, Alter/Cancel)
# ---------------------------------------------------------------------------

def tool_create_or_update_ledger(
    name: str,
    group: str = "Sundry Creditors",
    action: str = "Create",
    new_name: str = "",
    mailing_name: str = "",
    gstin: str = "",
    pan: str = "",
    address_lines: list = None,
    state: str = "",
    country: str = "India",
    pincode: str = "",
    mobile: str = "",
    email: str = "",
    opening_balance: float = None,
    opening_drcr: str = "Cr",
    bill_wise: bool = True,
    gst_applicable: str = "",
    gst_reg_type: str = "",
    gst_duty_head: str = "",
    applicable_from: str = "20250401",
    company: str = "",
) -> dict:
    if not name or not group:
        raise ValueError("Both 'name' and 'group' are required (prevents TallyPrime c0000005 crash).")

    gstin_clean = (gstin or "").strip().upper()
    if gstin_clean:
        gv = validate_gstin(gstin_clean)
        if not gv["valid"]:
            raise ValueError(f"GSTIN checksum failed for '{gstin_clean}': {gv}")
        if not pan:
            pan = gv["pan"]
        if not state and gv["state_name"] != "Unknown":
            state = gv["state_name"]
        elif state and gv["state_name"] != "Unknown" and state.strip().lower() != gv["state_name"].lower():
            raise ValueError(
                f"State '{state}' does not match GSTIN '{gstin_clean}' state '{gv['state_name']}' "
                "(code {0}). Fix state or GSTIN to prevent GST Uncertain Transactions.".format(gv["state_code"])
            )

    old_name_esc = xml_escape(name.strip())
    final_name = (new_name or "").strip() or name.strip()
    final_name_esc = xml_escape(final_name)
    mail_name_esc = xml_escape((mailing_name or "").strip() or final_name)
    grp_esc = xml_escape(group.strip())
    act = "Alter" if (action.strip().lower() == "alter" or (new_name and new_name.strip() != name.strip())) else "Create"
    app_from = norm_date(applicable_from) if applicable_from else "20250401"

    parts = [
        f'<NAME.LIST TYPE="String"><NAME>{final_name_esc}</NAME></NAME.LIST>',
        f"<PARENT>{grp_esc}</PARENT>",
        f'<MAILINGNAME.LIST TYPE="String"><MAILINGNAME>{mail_name_esc}</MAILINGNAME></MAILINGNAME.LIST>',
        f"<COUNTRYOFRESIDENCE>{xml_escape((country or 'India').strip())}</COUNTRYOFRESIDENCE>",
    ]
    if bill_wise:
        parts.append("<ISBILLWISEON>Yes</ISBILLWISEON>")
    if gst_duty_head.strip() or group.strip().lower() == "duties & taxes":
        dh = (gst_duty_head or "").strip()
        if not dh:
            nl = final_name.lower()
            if "igst" in nl:
                dh = "IGST"
            elif "cgst" in nl:
                dh = "CGST"
            elif "sgst" in nl or "utgst" in nl:
                dh = "SGST/UTGST"
        if dh:
            parts.append("<TAXTYPE>GST</TAXTYPE>")
            parts.append(f"<GSTDUTYHEAD>{xml_escape(dh)}</GSTDUTYHEAD>")
    if gst_applicable.lower() == "not applicable":
        parts.append("<GSTAPPLICABLE>&#4; Not Applicable</GSTAPPLICABLE>")
    if pan:
        parts.append(f"<INCOMETAXNUMBER>{xml_escape(pan.strip().upper())}</INCOMETAXNUMBER>")
    if mobile:
        parts.append(f"<LEDGERMOBILE>{xml_escape(mobile.strip())}</LEDGERMOBILE>")
    if email:
        parts.append(f"<EMAIL>{xml_escape(email.strip())}</EMAIL>")
    if state:
        st_esc = xml_escape(state.strip())
        parts.append(f"<LEDSTATENAME>{st_esc}</LEDSTATENAME>")
        parts.append(f"<PRIORSTATENAME>{st_esc}</PRIORSTATENAME>")
    if pincode:
        parts.append(f"<PINCODE>{xml_escape(str(pincode).strip())}</PINCODE>")

    if opening_balance is not None:
        signed = -abs(float(opening_balance)) if opening_drcr.strip().lower() == "dr" else abs(float(opening_balance))
        parts.append(f"<OPENINGBALANCE>{fmt_amt(signed)}</OPENINGBALANCE>")

    addr_xml = "".join(
        f"<ADDRESS>{xml_escape(str(line).strip())}</ADDRESS>"
        for line in (address_lines or [])
        if str(line).strip()
    )
    if addr_xml:
        parts.append(f'<ADDRESS.LIST TYPE="String">{addr_xml}</ADDRESS.LIST>')

    if addr_xml or state or pincode or mailing_name:
        mailing = [
            "<LEDMAILINGDETAILS.LIST>",
            f"<APPLICABLEFROM>{app_from}</APPLICABLEFROM>",
            f"<MAILINGNAME>{mail_name_esc}</MAILINGNAME>",
        ]
        if addr_xml:
            mailing.append(f'<ADDRESS.LIST TYPE="String">{addr_xml}</ADDRESS.LIST>')
        if state:
            mailing.append(f"<STATE>{xml_escape(state.strip())}</STATE>")
        mailing.append("<COUNTRY>India</COUNTRY>")
        if pincode:
            mailing.append(f"<PINCODE>{xml_escape(str(pincode).strip())}</PINCODE>")
        mailing.append("</LEDMAILINGDETAILS.LIST>")
        parts.append("".join(mailing))

    reg_type = (gst_reg_type or "").strip()
    if gstin_clean:
        reg_type = reg_type or "Regular"
    elif not reg_type and group.strip().lower() in ("sundry debtors", "sundry creditors"):
        reg_type = "Unregistered/Consumer"
    if reg_type:
        st_esc = xml_escape(state.strip()) if state else "Rajasthan"
        parts.append(f"<GSTREGISTRATIONTYPE>{xml_escape(reg_type)}</GSTREGISTRATIONTYPE>")
        gstin_tag = f"<GSTIN>{gstin_clean}</GSTIN>" if gstin_clean else ""
        parts.append(
            "<LEDGSTREGDETAILS.LIST>"
            f"<APPLICABLEFROM>{app_from}</APPLICABLEFROM>"
            f"<GSTREGISTRATIONTYPE>{xml_escape(reg_type)}</GSTREGISTRATIONTYPE>"
            f"<STATE>{st_esc}</STATE>"
            f"<PLACEOFSUPPLY>{st_esc}</PLACEOFSUPPLY>"
            f"{gstin_tag}"
            "</LEDGSTREGDETAILS.LIST>"
        )

    xml = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        f"<BODY><IMPORTDATA>{_import_request_desc('All Masters', company)}"
        "<REQUESTDATA><TALLYMESSAGE xmlns:UDF=\"TallyUDF\">"
        f'<LEDGER NAME="{old_name_esc}" ACTION="{act}">'
        + "".join(parts)
        + "</LEDGER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )
    resp = tally_post(xml, timeout=15)
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "ledger": final_name,
        "renamed_from": name if final_name != name else "",
        "action": act,
        "result": parse_import_result(resp),
    }


def _build_purchase_voucher_xml(
    date: str,
    party_name: str,
    invoice_no: str,
    taxable_amount: float,
    purchase_ledger: str = "Purchases (Manual Register)",
    cgst_amount: float = 0.0,
    sgst_amount: float = 0.0,
    igst_amount: float = 0.0,
    round_off: float = 0.0,
    cgst_ledger: str = "Input CGST",
    sgst_ledger: str = "Input SGST",
    igst_ledger: str = "Input IGST",
    round_off_ledger: str = "Round Off",
    narration: str = "",
    invoice_date: str = "",
    party_gstin: str = "",
    state: str = "",
    place_of_supply: str = "",
    country: str = "India",
    gst_reg_type: str = "",
) -> str:
    if abs(float(igst_amount or 0.0)) > 0.001 and (
        abs(float(cgst_amount or 0.0)) > 0.001 or abs(float(sgst_amount or 0.0)) > 0.001
    ):
        raise ValueError(
            "Invalid GST combination: a single purchase voucher cannot have both IGST and CGST/SGST. "
            "Use CGST+SGST for intra-state or IGST for inter-state purchases."
        )
    dt = norm_date(date)
    ref_dt = norm_date(invoice_date) if invoice_date else dt
    gstin_clean = (party_gstin or "").strip().upper()
    st_clean = (state or "").strip()
    if gstin_clean:
        gv = validate_gstin(gstin_clean)
        if not gv["valid"]:
            raise ValueError(f"Invalid party_gstin '{gstin_clean}': {gv}")
        if not st_clean and gv["state_name"] != "Unknown":
            st_clean = gv["state_name"]
        elif st_clean and gv["state_name"] != "Unknown" and st_clean.lower() != gv["state_name"].lower():
            raise ValueError(
                f"Purchase party state '{st_clean}' conflicts with GSTIN '{gstin_clean}' state '{gv['state_name']}'."
            )
    pos_clean = (place_of_supply or st_clean).strip()
    reg_clean = (gst_reg_type or ("Regular" if gstin_clean else "")).strip()
    ctry_clean = (country or "India").strip()
    total_party_cr = round(taxable_amount + cgst_amount + sgst_amount + igst_amount + round_off, 2)
    party_esc = xml_escape(party_name.strip())
    ref_esc = xml_escape(invoice_no.strip())
    nar_esc = xml_escape((narration or f"Inv {invoice_no}").strip())

    entries = [
        f"""<ALLLEDGERENTRIES.LIST>
          <LEDGERNAME>{party_esc}</LEDGERNAME>
          <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
          <ISPARTYLEDGER>Yes</ISPARTYLEDGER>
          <AMOUNT>{fmt_amt(total_party_cr)}</AMOUNT>
          <BILLALLOCATIONS.LIST>
            <NAME>{ref_esc or dt}</NAME>
            <BILLTYPE>New Ref</BILLTYPE>
            <AMOUNT>{fmt_amt(total_party_cr)}</AMOUNT>
          </BILLALLOCATIONS.LIST>
        </ALLLEDGERENTRIES.LIST>""",
        f"""<ALLLEDGERENTRIES.LIST>
          <LEDGERNAME>{xml_escape(purchase_ledger)}</LEDGERNAME>
          <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
          <AMOUNT>{fmt_amt(-abs(taxable_amount))}</AMOUNT>
        </ALLLEDGERENTRIES.LIST>""",
    ]
    if cgst_amount:
        entries.append(
            f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(cgst_ledger)}</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>{fmt_amt(-abs(cgst_amount))}</AMOUNT></ALLLEDGERENTRIES.LIST>"
        )
    if sgst_amount:
        entries.append(
            f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(sgst_ledger)}</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>{fmt_amt(-abs(sgst_amount))}</AMOUNT></ALLLEDGERENTRIES.LIST>"
        )
    if igst_amount:
        entries.append(
            f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(igst_ledger)}</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>{fmt_amt(-abs(igst_amount))}</AMOUNT></ALLLEDGERENTRIES.LIST>"
        )
    if round_off:
        ro_amt = -round_off
        deemed = "Yes" if ro_amt < 0 else "No"
        entries.append(
            f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(round_off_ledger)}</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>{deemed}</ISDEEMEDPOSITIVE><AMOUNT>{fmt_amt(ro_amt)}</AMOUNT></ALLLEDGERENTRIES.LIST>"
        )

    return f"""<TALLYMESSAGE xmlns:UDF="TallyUDF">
  <VOUCHER VCHTYPE="Purchase" ACTION="Create" OBJVIEW="Accounting Voucher View">
    <DATE>{dt}</DATE>
    <VOUCHERTYPENAME>Purchase</VOUCHERTYPENAME>
    <REFERENCE>{ref_esc}</REFERENCE>
    <REFERENCEDATE>{ref_dt}</REFERENCEDATE>
    <PARTYLEDGERNAME>{party_esc}</PARTYLEDGERNAME>
    <COUNTRYOFRESIDENCE>{xml_escape(ctry_clean)}</COUNTRYOFRESIDENCE>
    {f"<STATENAME>{xml_escape(st_clean)}</STATENAME>" if st_clean else ""}
    {f"<PLACEOFSUPPLY>{xml_escape(pos_clean)}</PLACEOFSUPPLY>" if pos_clean else ""}
    {f"<PARTYGSTIN>{gstin_clean}</PARTYGSTIN>" if gstin_clean else ""}
    {f"<GSTREGISTRATIONTYPE>{xml_escape(reg_clean)}</GSTREGISTRATIONTYPE>" if reg_clean else ""}
    <PERSISTEDVIEW>Accounting Voucher View</PERSISTEDVIEW>
    <ISINVOICE>No</ISINVOICE>
    <NARRATION>{nar_esc}</NARRATION>
    {"".join(entries)}
  </VOUCHER>
</TALLYMESSAGE>"""


def tool_post_purchase_voucher(company: str = "", **kwargs) -> dict:
    v_xml = _build_purchase_voucher_xml(**kwargs)
    env = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        f"<BODY><IMPORTDATA>{_import_request_desc('Vouchers', company)}"
        f"<REQUESTDATA>{v_xml}</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )
    resp = tally_post(env, timeout=15)
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "party": kwargs.get("party_name"),
        "invoice_no": kwargs.get("invoice_no"),
        "result": parse_import_result(resp),
    }


def tool_post_sales_voucher(
    date: str,
    party_name: str,
    voucher_number: str = "",
    mailing_name: str = "",
    address_lines: list = None,
    state: str = "Rajasthan",
    country: str = "India",
    place_of_supply: str = "",
    party_gstin: str = "",
    pincode: str = "",
    gst_reg_type: str = "Unregistered/Consumer",
    terms: str = "responsible for 5-year solar service & warranty support",
    narration: str = "",
    # Composite 70:30 Solar mode
    composite_70_30: bool = False,
    grand_total: float = 0.0,
    solar_item: str = "",
    install_item: str = "Solar Items With Installation &Commissioning",
    serial_numbers: list = None,
    sales_5_ledger: str = "Sales Local @5%",
    sales_18_ledger: str = "Sales Local 18%",
    cgst_2_5_ledger: str = "CGST OUTPUT @2.5%",
    sgst_2_5_ledger: str = "SGST OUTPUT @2.5%",
    cgst_9_ledger: str = "CGST OUTPUT @9%",
    sgst_9_ledger: str = "SGST OUTPUT @9%",
    round_off_ledger: str = "ROUND OFF",
    # Custom multi-item mode
    items: list = None,
    tax_entries: list = None,
    round_off: float = 0.0,
    company: str = "",
) -> dict:
    """
    Post a Sales Invoice in Invoice Voucher View with live BASEUNITS check,
    Buyer+Consignee details, optional 70:30 solar composite auto-split,
    serial-number descriptions, and live MissingQty == 0 read-back verification.
    """
    dt = norm_date(date)

    # Fetch live StockItem BASEUNITS to enforce MissingQty == 0
    stock_res = tool_get_stock_items(company=company)
    unit_map = {it["name"].lower(): it for it in stock_res["items"]}

    inv_lines = []
    ledger_tax_lines = []
    ro_val = float(round_off or 0.0)

    if composite_70_30:
        if not solar_item or grand_total <= 0:
            raise ValueError("For composite_70_30=True, both 'solar_item' and positive 'grand_total' are required.")
        taxable_total = float(grand_total) / 1.089
        tax_70 = round(taxable_total * 0.70, 2)
        tax_30 = round(taxable_total * 0.30, 2)
        cgst_25 = round(tax_70 * 0.025, 2)
        sgst_25 = round(tax_70 * 0.025, 2)
        cgst_9 = round(tax_30 * 0.09, 2)
        sgst_9 = round(tax_30 * 0.09, 2)
        computed_sum = round(tax_70 + tax_30 + cgst_25 + sgst_25 + cgst_9 + sgst_9, 2)
        ro_val = round(float(grand_total) - computed_sum, 2)

        inv_lines = [
            {
                "stock_item": solar_item,
                "qty": 1,
                "rate": tax_70,
                "amount": tax_70,
                "sales_ledger": sales_5_ledger,
                "descriptions": list(serial_numbers or []),
            },
            {
                "stock_item": install_item,
                "qty": None,
                "amount": tax_30,
                "sales_ledger": sales_18_ledger,
                "descriptions": [],
            },
        ]
        ledger_tax_lines = [
            {"ledger": cgst_2_5_ledger, "amount": cgst_25},
            {"ledger": sgst_2_5_ledger, "amount": sgst_25},
            {"ledger": cgst_9_ledger, "amount": cgst_9},
            {"ledger": sgst_9_ledger, "amount": sgst_9},
        ]
        party_dr_total = round(float(grand_total), 2)
    else:
        if not items:
            raise ValueError("Provide either composite_70_30=True or non-empty 'items' list.")
        inv_lines = list(items)
        ledger_tax_lines = list(tax_entries or [])
        items_sum = sum(float(it["amount"]) for it in inv_lines)
        taxes_sum = sum(float(tx["amount"]) for tx in ledger_tax_lines)
        party_dr_total = round(items_sum + taxes_sum + ro_val, 2)

    # Validate BASEUNITS for every stock item before posting
    inv_xml_parts = []
    for it in inv_lines:
        sname = it["stock_item"].strip()
        live_it = unit_map.get(sname.lower())
        if not live_it:
            raise ValueError(f"Stock item '{sname}' not found in TallyPrime.")
        raw_qty = it.get("qty", 1)
        no_qty = (raw_qty is None or float(raw_qty) == 0.0)
        if not no_qty and not live_it["unit_valid"]:
            raise ValueError(
                f"Stock item '{sname}' has invalid BASEUNITS='{live_it['base_unit']}'. "
                "Create/use a stock item with a valid unit (Set/Nos/Pcs) to prevent MissingQty."
            )
        amt = round(float(it["amount"]), 2)
        sales_led = xml_escape(it["sales_ledger"].strip())
        descs = [str(d).strip() for d in (it.get("descriptions") or []) if str(d).strip()]
        desc_xml = ""
        if descs:
            desc_xml = '<BASICUSERDESCRIPTION.LIST TYPE="String">' + "".join(
                f"<BASICUSERDESCRIPTION>{xml_escape(d)}</BASICUSERDESCRIPTION>" for d in descs
            ) + "</BASICUSERDESCRIPTION.LIST>"

        if no_qty:
            qty_rate_xml = ""
        else:
            unit = (it.get("unit") or live_it["base_unit"]).strip()
            qty = float(raw_qty)
            rate = float(it.get("rate", amt / qty if qty else amt))
            qty_str = f"{int(qty) if qty.is_integer() else qty} {unit}"
            qty_rate_xml = (
                f"<RATE>{fmt_amt(rate)}/{xml_escape(unit)}</RATE>\n"
                f"  <ACTUALQTY>{xml_escape(qty_str)}</ACTUALQTY>\n"
                f"  <BILLEDQTY>{xml_escape(qty_str)}</BILLEDQTY>"
            )

        inv_xml_parts.append(
            f"""<ALLINVENTORYENTRIES.LIST>
  {desc_xml}
  <STOCKITEMNAME>{xml_escape(live_it['name'])}</STOCKITEMNAME>
  <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
  {qty_rate_xml}
  <AMOUNT>{fmt_amt(amt)}</AMOUNT>
  <ACCOUNTINGALLOCATIONS.LIST>
    <LEDGERNAME>{sales_led}</LEDGERNAME>
    <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
    <AMOUNT>{fmt_amt(amt)}</AMOUNT>
  </ACCOUNTINGALLOCATIONS.LIST>
</ALLINVENTORYENTRIES.LIST>"""
        )

    party_esc = xml_escape(party_name.strip())
    mail_esc = xml_escape((mailing_name or "").strip() or party_name.strip())
    gstin_clean = (party_gstin or "").strip().upper()
    st_val = (state or "Rajasthan").strip()
    reg_val = (gst_reg_type or "Unregistered/Consumer").strip()
    if gstin_clean:
        gv = validate_gstin(gstin_clean)
        if not gv["valid"]:
            raise ValueError(f"Invalid party_gstin '{gstin_clean}': {gv}")
        if gv["state_name"] != "Unknown" and st_val.lower() != gv["state_name"].lower():
            raise ValueError(
                f"Sales party state '{st_val}' conflicts with GSTIN '{gstin_clean}' state '{gv['state_name']}'."
            )
        if reg_val == "Unregistered/Consumer":
            reg_val = "Regular"
    st_esc = xml_escape(st_val)
    pos_esc = xml_escape((place_of_supply or st_val).strip())
    ctry_esc = xml_escape((country or "India").strip())
    pin_esc = xml_escape(str(pincode or "").strip())
    reg_esc = xml_escape(reg_val)
    gstin_xml_tag = f"<PARTYGSTIN>{gstin_clean}</PARTYGSTIN><CONSIGNEEGSTIN>{gstin_clean}</CONSIGNEEGSTIN>" if gstin_clean else ""
    nar_esc = xml_escape((narration or "").strip())
    vno_tag = f"<VOUCHERNUMBER>{xml_escape(voucher_number.strip())}</VOUCHERNUMBER>" if voucher_number else ""

    addr_clean = [str(a).strip() for a in (address_lines or []) if str(a).strip()]
    buyer_addr_xml = (
        '<ADDRESS.LIST TYPE="String">' + "".join(f"<ADDRESS>{xml_escape(a)}</ADDRESS>" for a in addr_clean) + "</ADDRESS.LIST>"
        if addr_clean else ""
    )
    cons_addr_xml = (
        '<BASICBUYERADDRESS.LIST TYPE="String">' + "".join(f"<BASICBUYERADDRESS>{xml_escape(a)}</BASICBUYERADDRESS>" for a in addr_clean) + "</BASICBUYERADDRESS.LIST>"
        if addr_clean else ""
    )
    terms_xml = (
        f'<BASICORDERTERMS.LIST TYPE="String"><BASICORDERTERMS>{xml_escape(terms.strip())}</BASICORDERTERMS></BASICORDERTERMS.LIST>'
        if (terms or "").strip() else ""
    )

    led_xml_parts = [
        f"""<LEDGERENTRIES.LIST>
  <LEDGERNAME>{party_esc}</LEDGERNAME>
  <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
  <ISPARTYLEDGER>Yes</ISPARTYLEDGER>
  <AMOUNT>{fmt_amt(-abs(party_dr_total))}</AMOUNT>
</LEDGERENTRIES.LIST>"""
    ]
    for tx in ledger_tax_lines:
        tamt = round(float(tx["amount"]), 2)
        if abs(tamt) < 0.001:
            continue
        led_xml_parts.append(
            f"<LEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(tx['ledger'].strip())}</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{fmt_amt(tamt)}</AMOUNT></LEDGERENTRIES.LIST>"
        )
    if abs(ro_val) >= 0.005:
        # Tally Sales Invoice View rule: ROUND OFF always uses ISDEEMEDPOSITIVE=No (even for negative amounts)
        led_xml_parts.append(
            f"<LEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(round_off_ledger.strip())}</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{fmt_amt(ro_val)}</AMOUNT></LEDGERENTRIES.LIST>"
        )

    env = f"""<ENVELOPE>
<HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
<BODY><IMPORTDATA>
  {_import_request_desc('Vouchers', company)}
  <REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">
    <VOUCHER VCHTYPE="Sales" ACTION="Create" OBJVIEW="Invoice Voucher View">
      <DATE>{dt}</DATE>
      <EFFECTIVEDATE>{dt}</EFFECTIVEDATE>
      <VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>
      {vno_tag}
      <ISINVOICE>Yes</ISINVOICE>
      <PARTYLEDGERNAME>{party_esc}</PARTYLEDGERNAME>
      <PARTYNAME>{mail_esc}</PARTYNAME>
      <PARTYMAILINGNAME>{mail_esc}</PARTYMAILINGNAME>
      <BASICBUYERNAME>{mail_esc}</BASICBUYERNAME>
      <CONSIGNEEMAILINGNAME>{mail_esc}</CONSIGNEEMAILINGNAME>
      {buyer_addr_xml}
      {cons_addr_xml}
      {terms_xml}
      <STATENAME>{st_esc}</STATENAME>
      <COUNTRYOFRESIDENCE>{ctry_esc}</COUNTRYOFRESIDENCE>
      <PARTYPINDETAILS>{pin_esc}</PARTYPINDETAILS>
      <PLACEOFSUPPLY>{pos_esc}</PLACEOFSUPPLY>
      <CONSIGNEESTATENAME>{st_esc}</CONSIGNEESTATENAME>
      <CONSIGNEECOUNTRYNAME>{ctry_esc}</CONSIGNEECOUNTRYNAME>
      <CONSIGNEEPINCODE>{pin_esc}</CONSIGNEEPINCODE>
      <GSTREGISTRATIONTYPE>{reg_esc}</GSTREGISTRATIONTYPE>
      {gstin_xml_tag}
      <NARRATION>{nar_esc}</NARRATION>
      {"".join(led_xml_parts)}
      {"".join(inv_xml_parts)}
    </VOUCHER>
  </TALLYMESSAGE></REQUESTDATA>
</IMPORTDATA></BODY></ENVELOPE>"""
    res = parse_import_result(tally_post(env, timeout=20))

    # Live read-back check for MissingQty == 0
    expected_qty_items = {
        it["stock_item"].strip().lower()
        for it in inv_lines
        if it.get("qty", 1) is not None and float(it.get("qty", 1)) != 0.0
    }
    missing_qty = 0
    verified_lines = 0
    if res.get("created") == 1 and res.get("lastvchid"):
        chk_xml = f"""<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>ChkV</ID></HEADER>
<BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>{_sv_company_tag(company)}<SVFROMDATE>{dt}</SVFROMDATE><SVTODATE>{dt}</SVTODATE></STATICVARIABLES>
<TDL><TDLMESSAGE><COLLECTION NAME="ChkV"><TYPE>Voucher</TYPE><FETCH>MasterID, VoucherNumber, AllInventoryEntries.StockItemName, AllInventoryEntries.ActualQty</FETCH></COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>"""
        for v in parse_xml_safe(tally_post(chk_xml, timeout=15)).findall(".//VOUCHER"):
            if (v.findtext("MASTERID") or "").strip() == str(res["lastvchid"]):
                for ie in v.findall("ALLINVENTORYENTRIES.LIST"):
                    verified_lines += 1
                    sn = (ie.findtext("STOCKITEMNAME") or "").strip().lower()
                    if sn in expected_qty_items and not (ie.findtext("ACTUALQTY") or "").strip():
                        missing_qty += 1
                break

    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "party": party_name,
        "voucher_number": voucher_number,
        "grand_total": party_dr_total,
        "round_off": ro_val,
        "verified_inventory_lines": verified_lines,
        "missing_qty": missing_qty,
        "result": res,
    }


def tool_post_payment_receipt(
    date: str,
    party_name: str,
    amount: float,
    voucher_type: str = "Payment",
    contra_ledger: str = "Bank Account",
    narration: str = "",
    bill_ref: str = "",
    check_duplicate: bool = True,
    company: str = "",
) -> dict:
    dt = norm_date(date)
    vt = voucher_type.strip().capitalize()
    if vt not in ("Payment", "Receipt", "Journal"):
        raise ValueError("voucher_type must be Payment, Receipt, or Journal")

    amt = abs(float(amount))

    # Optional duplicate guard for bank/cash entries (same date + amount + contra + narration/party)
    if check_duplicate and vt in ("Payment", "Receipt"):
        try:
            st = tool_get_bank_statement(contra_ledger, dt, dt, company=company)
            want_dir = "CR" if vt == "Receipt" else "DR"
            nar_l = (narration or "").strip().lower()
            for tx in st["transactions"]:
                if tx["direction"] == want_dir and abs(tx["amount"] - amt) < 0.01:
                    if (nar_l and nar_l == tx["narration"].lower()) or (
                        not nar_l and tx["party"].lower() == party_name.strip().lower()
                    ):
                        return {
                            "skipped_duplicate": True,
                            "existing_voucher": tx,
                            "note": "Identical transaction already exists in TallyPrime; skipped to prevent duplicate.",
                        }
        except Exception:
            pass

    party_is_dr = (vt in ("Payment", "Journal"))
    p_amt = -amt if party_is_dr else amt
    c_amt = amt if party_is_dr else -amt
    p_deemed = "Yes" if party_is_dr else "No"
    c_deemed = "No" if party_is_dr else "Yes"

    party_esc = xml_escape(party_name.strip())
    contra_esc = xml_escape(contra_ledger.strip())
    nar_esc = xml_escape(narration.strip())

    if bill_ref:
        bill_xml = f"<BILLALLOCATIONS.LIST><NAME>{xml_escape(bill_ref.strip())}</NAME><BILLTYPE>Agst Ref</BILLTYPE><AMOUNT>{fmt_amt(p_amt)}</AMOUNT></BILLALLOCATIONS.LIST>"
    else:
        bill_xml = f"<BILLALLOCATIONS.LIST><BILLTYPE>On Account</BILLTYPE><AMOUNT>{fmt_amt(p_amt)}</AMOUNT></BILLALLOCATIONS.LIST>"

    env = f"""<ENVELOPE>
  <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
  <BODY><IMPORTDATA>
    {_import_request_desc('Vouchers', company)}
    <REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">
      <VOUCHER VCHTYPE="{vt}" ACTION="Create" OBJVIEW="Accounting Voucher View">
        <DATE>{dt}</DATE>
        <VOUCHERTYPENAME>{vt}</VOUCHERTYPENAME>
        <PARTYLEDGERNAME>{party_esc}</PARTYLEDGERNAME>
        <PERSISTEDVIEW>Accounting Voucher View</PERSISTEDVIEW>
        <ISINVOICE>No</ISINVOICE>
        <NARRATION>{nar_esc}</NARRATION>
        <ALLLEDGERENTRIES.LIST>
          <LEDGERNAME>{party_esc}</LEDGERNAME>
          <ISDEEMEDPOSITIVE>{p_deemed}</ISDEEMEDPOSITIVE>
          <ISPARTYLEDGER>Yes</ISPARTYLEDGER>
          <AMOUNT>{fmt_amt(p_amt)}</AMOUNT>
          {bill_xml}
        </ALLLEDGERENTRIES.LIST>
        <ALLLEDGERENTRIES.LIST>
          <LEDGERNAME>{contra_esc}</LEDGERNAME>
          <ISDEEMEDPOSITIVE>{c_deemed}</ISDEEMEDPOSITIVE>
          <AMOUNT>{fmt_amt(c_amt)}</AMOUNT>
        </ALLLEDGERENTRIES.LIST>
      </VOUCHER>
    </TALLYMESSAGE></REQUESTDATA>
  </IMPORTDATA></BODY>
</ENVELOPE>"""
    resp = tally_post(env, timeout=15)
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "voucher_type": vt,
        "party": party_name,
        "amount": amt,
        "result": parse_import_result(resp),
    }


def _fetch_voucher_by_master_id(master_id: str, date: str, company: str = "") -> ET.Element:
    dt = norm_date(date)
    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>OneVch</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES>
      <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      {_sv_company_tag(company)}
      <SVFROMDATE>{dt}</SVFROMDATE>
      <SVTODATE>{dt}</SVTODATE>
    </STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="OneVch">
        <TYPE>Voucher</TYPE>
        <FETCH>MasterID, Date, VoucherTypeName, VoucherNumber, PartyLedgerName, Narration, IsCancelled, IRN, EWayBillNo, AllLedgerEntries.LedgerName, AllLedgerEntries.Amount, AllLedgerEntries.IsDeemedPositive, AllLedgerEntries.IsPartyLedger</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    root = parse_xml_safe(tally_post(xml, timeout=25))
    for v in root.findall(".//VOUCHER"):
        if (v.findtext("MASTERID") or "").strip() == str(master_id).strip():
            return v
    raise ValueError(f"Voucher with Master ID '{master_id}' on date '{dt}' not found.")


def tool_alter_or_cancel_voucher(
    action: str,
    master_id: str,
    date: str,
    voucher_type: str = "",
    new_party_name: str = "",
    new_narration: str = "",
    company: str = "",
) -> dict:
    """
    Safely Cancel, Delete, or ReassignParty on a TallyPrime voucher by Master ID.
    Automatically blocks changes if an IRN or E-Way Bill number is present,
    and performs live read-back verification (e.g. ISCANCELLED == Yes).
    """
    act = action.strip()
    if act not in ("Cancel", "Delete", "ReassignParty"):
        raise ValueError("action must be 'Cancel', 'Delete', or 'ReassignParty'.")

    dt = norm_date(date)
    live_v = _fetch_voucher_by_master_id(master_id, dt, company=company)
    vt = voucher_type.strip() or (live_v.findtext("VOUCHERTYPENAME") or "").strip()
    vno = (live_v.findtext("VOUCHERNUMBER") or "").strip()

    # Safety Guard: Never alter/cancel/delete a voucher with IRN or E-Way Bill
    irn = (live_v.findtext(".//IRN") or "").strip()
    ewb = (live_v.findtext(".//EWAYBILLNO") or live_v.findtext(".//BILLNO") or "").strip()
    if irn or (ewb and len(ewb) >= 12 and ewb.isdigit()):
        raise RuntimeError(
            f"SAFETY BLOCK: Voucher #{vno} (MID {master_id}) has IRN='{irn}' / EWB='{ewb}'. "
            "Never alter, cancel, or delete an invoice with an IRN or E-Way Bill."
        )

    if act in ("Cancel", "Delete"):
        env = f"""<ENVELOPE>
<HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
<BODY><IMPORTDATA>
  {_import_request_desc('Vouchers', company)}
  <REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">
    <VOUCHER VCHTYPE="{xml_escape(vt)}" ACTION="{act}" DATE="{dt}" TAGNAME="Master ID" TAGVALUE="{xml_escape(str(master_id))}">
      <DATE>{dt}</DATE>
      <VOUCHERTYPENAME>{xml_escape(vt)}</VOUCHERTYPENAME>
      <VOUCHERNUMBER>{xml_escape(vno)}</VOUCHERNUMBER>
    </VOUCHER>
  </TALLYMESSAGE></REQUESTDATA>
</IMPORTDATA></BODY></ENVELOPE>"""
        res = parse_import_result(tally_post(env, timeout=20))
        verified = {}
        if act == "Cancel":
            chk = _fetch_voucher_by_master_id(master_id, dt, company=company)
            verified["is_cancelled"] = (chk.findtext("ISCANCELLED") or "").strip()
        return {
            "company": company or SELECTED_COMPANY or "(active)",
            "action": act,
            "master_id": str(master_id),
            "voucher_number": vno,
            "result": res,
            "verified": verified,
        }

    # ReassignParty (for Receipt / Payment / Journal — e.g. shifting SUSPENSE -> Customer)
    if not new_party_name.strip():
        raise ValueError("new_party_name is required for action='ReassignParty'.")
    old_party = (live_v.findtext("PARTYLEDGERNAME") or "").strip()
    entries = live_v.findall("ALLLEDGERENTRIES.LIST")
    if not entries:
        raise ValueError("ReassignParty requires accounting voucher ledger entries.")

    nar = (new_narration or "").strip() or (live_v.findtext("NARRATION") or "").strip()
    new_party_esc = xml_escape(new_party_name.strip())
    ent_xml = []
    replaced = False
    for e in entries:
        lname = (e.findtext("LEDGERNAME") or "").strip()
        amt = float(e.findtext("AMOUNT") or 0.0)
        deemed = (e.findtext("ISDEEMEDPOSITIVE") or ("Yes" if amt < 0 else "No")).strip()
        is_party = (e.findtext("ISPARTYLEDGER") or "No").strip()
        if not replaced and (lname.lower() == old_party.lower() or is_party.lower() == "yes"):
            lname_out = new_party_esc
            is_party = "Yes"
            replaced = True
        else:
            lname_out = xml_escape(lname)
        ent_xml.append(
            f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{lname_out}</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>{deemed}</ISDEEMEDPOSITIVE>"
            f"<ISPARTYLEDGER>{is_party}</ISPARTYLEDGER>"
            f"<AMOUNT>{fmt_amt(amt)}</AMOUNT></ALLLEDGERENTRIES.LIST>"
        )

    env = f"""<ENVELOPE>
<HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
<BODY><IMPORTDATA>
  {_import_request_desc('Vouchers', company)}
  <REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">
    <VOUCHER VCHTYPE="{xml_escape(vt)}" ACTION="Alter" DATE="{dt}" TAGNAME="Master ID" TAGVALUE="{xml_escape(str(master_id))}">
      <DATE>{dt}</DATE>
      <EFFECTIVEDATE>{dt}</EFFECTIVEDATE>
      <VOUCHERTYPENAME>{xml_escape(vt)}</VOUCHERTYPENAME>
      <VOUCHERNUMBER>{xml_escape(vno)}</VOUCHERNUMBER>
      <PARTYLEDGERNAME>{new_party_esc}</PARTYLEDGERNAME>
      <NARRATION>{xml_escape(nar)}</NARRATION>
      {"".join(ent_xml)}
    </VOUCHER>
  </TALLYMESSAGE></REQUESTDATA>
</IMPORTDATA></BODY></ENVELOPE>"""
    res = parse_import_result(tally_post(env, timeout=20))
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "action": "ReassignParty",
        "master_id": str(master_id),
        "voucher_number": vno,
        "old_party": old_party,
        "new_party": new_party_name.strip(),
        "result": res,
    }


def tool_import_csv_purchases(
    csv_path: str,
    batch_size: int = 20,
    dry_run: bool = False,
    company: str = "",
) -> dict:
    """
    100% Local Zero-API Bulk Purchase Importer from CSV.
    Expected columns: date, party_name, invoice_no, taxable_amount, cgst, sgst, igst, round_off, purchase_ledger, narration
    """
    if not os.path.exists(csv_path):
        raise FileNotFoundError(f"CSV file not found: {csv_path}")
    v_xmls = []
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if not (row.get("party_name") or "").strip():
                continue
            v_xmls.append(
                _build_purchase_voucher_xml(
                    date=row["date"],
                    party_name=row["party_name"],
                    invoice_no=row.get("invoice_no", ""),
                    taxable_amount=float(row.get("taxable_amount") or 0),
                    purchase_ledger=(row.get("purchase_ledger") or "Purchases (Manual Register)").strip(),
                    cgst_amount=float(row.get("cgst") or 0),
                    sgst_amount=float(row.get("sgst") or 0),
                    igst_amount=float(row.get("igst") or 0),
                    round_off=float(row.get("round_off") or 0),
                    narration=row.get("narration", ""),
                )
            )
    if dry_run:
        return {"dry_run": True, "vouchers_ready": len(v_xmls)}

    total_created = 0
    total_errors = 0
    batch_results = []
    for i in range(0, len(v_xmls), batch_size):
        chunk = v_xmls[i : i + batch_size]
        env = (
            "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
            f"<BODY><IMPORTDATA>{_import_request_desc('Vouchers', company)}"
            f"<REQUESTDATA>{''.join(chunk)}</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
        )
        res = parse_import_result(tally_post(env, timeout=25))
        total_created += int(res.get("created", 0) or 0)
        total_errors += int(res.get("errors", 0) or 0)
        batch_results.append(res)
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "total_rows": len(v_xmls),
        "total_created": total_created,
        "total_errors": total_errors,
        "batches": batch_results,
    }



# ---------------------------------------------------------------------------
# Accounting & GST Return Tools (Journal, Contra, CN/DN, Stock+HSN,
# GSTR-1 vs 3B Audit, Uncertain Voucher Fixer, Rule 88A ITC Set-Off)
# ---------------------------------------------------------------------------

VALID_GST_ADJUSTMENTS = {
    "",
    "None",
    "ITC Set-off",
    "Reversal of Input Tax Credit",
    "Increase of Tax Liability",
    "Decrease of Tax Liability",
    "Increase of Input Tax Credit",
    "Increase of Tax Liability & Input Tax Credit",
    "Refund",
}


def tool_post_journal_voucher(
    date: str,
    entries: list,
    narration: str = "",
    voucher_number: str = "",
    gst_adjustment_type: str = "",
    gst_nature_of_return: str = "",
    dry_run: bool = False,
    company: str = "",
) -> dict:
    """
    Post a balanced multi-line Journal Voucher (standard accounting or GST Statutory
    Adjustment such as ITC Reversal, ITC Set-off, Increase/Decrease Tax Liability).
    Each entry dict: {"ledger": str, "amount": float, "drcr": "Dr"|"Cr", "bill_ref": str (opt), "cost_centre": str (opt)}
    """
    if not isinstance(entries, list) or len(entries) < 2:
        raise ValueError("Journal voucher requires at least 2 entries (Dr and Cr).")

    adj = (gst_adjustment_type or "").strip()
    if adj not in VALID_GST_ADJUSTMENTS:
        raise ValueError(
            f"Unsupported gst_adjustment_type '{adj}'. Allowed: {sorted(VALID_GST_ADJUSTMENTS - {''})}"
        )

    dt = norm_date(date)
    total_dr = 0.0
    total_cr = 0.0
    ent_xmls = []
    first_dr_ledger = ""

    for idx, row in enumerate(entries, 1):
        lname = (row.get("ledger") or "").strip()
        if not lname:
            raise ValueError(f"Entry #{idx} is missing 'ledger'.")
        amt = round(float(row.get("amount") or 0.0), 2)
        if amt <= 0:
            raise ValueError(f"Entry #{idx} ('{lname}') must have amount > 0.")
        drcr = (row.get("drcr") or "").strip().lower()
        if drcr not in ("dr", "cr"):
            raise ValueError(f"Entry #{idx} ('{lname}') drcr must be 'Dr' or 'Cr'.")

        if drcr == "dr":
            total_dr += amt
            signed = -amt
            deemed = "Yes"
            if not first_dr_ledger:
                first_dr_ledger = lname
        else:
            total_cr += amt
            signed = amt
            deemed = "No"

        bill_xml = ""
        bill_ref = (row.get("bill_ref") or "").strip()
        if bill_ref:
            bill_type = (row.get("bill_type") or "Agst Ref").strip()
            bill_xml = (
                "<BILLALLOCATIONS.LIST>"
                f"<NAME>{xml_escape(bill_ref)}</NAME>"
                f"<BILLTYPE>{xml_escape(bill_type)}</BILLTYPE>"
                f"<AMOUNT>{fmt_amt(signed)}</AMOUNT>"
                "</BILLALLOCATIONS.LIST>"
            )

        cc_xml = ""
        cc_name = (row.get("cost_centre") or "").strip()
        if cc_name:
            cc_xml = (
                "<CATEGORYALLOCATIONS.LIST>"
                "<CATEGORY>Primary Cost Category</CATEGORY>"
                "<ISDEEMEDPOSITIVE>" + deemed + "</ISDEEMEDPOSITIVE>"
                "<COSTCENTREALLOCATIONS.LIST>"
                f"<NAME>{xml_escape(cc_name)}</NAME>"
                f"<AMOUNT>{fmt_amt(signed)}</AMOUNT>"
                "</COSTCENTREALLOCATIONS.LIST>"
                "</CATEGORYALLOCATIONS.LIST>"
            )

        ent_xmls.append(
            "<ALLLEDGERENTRIES.LIST>"
            f"<LEDGERNAME>{xml_escape(lname)}</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>{deemed}</ISDEEMEDPOSITIVE>"
            f"<AMOUNT>{fmt_amt(signed)}</AMOUNT>"
            f"{bill_xml}{cc_xml}"
            "</ALLLEDGERENTRIES.LIST>"
        )

    diff = round(total_dr - total_cr, 2)
    if abs(diff) >= 0.01:
        raise ValueError(
            f"Journal voucher is unbalanced: Total Dr ({total_dr:.2f}) != Total Cr ({total_cr:.2f}), diff={diff:.2f}."
        )

    vno_tag = f"<VOUCHERNUMBER>{xml_escape(voucher_number.strip())}</VOUCHERNUMBER>" if voucher_number.strip() else ""
    stat_tags = ""
    if adj and adj != "None":
        if adj == "ITC Set-off":
            stat_tags = (
                "<VCHSTATUSTAXADJUSTMENT>Default</VCHSTATUSTAXADJUSTMENT>"
            )
        else:
            ret_tag = (
                f"<GSTNATUREOFRETURN>{xml_escape(gst_nature_of_return.strip())}</GSTNATUREOFRETURN>"
                if gst_nature_of_return.strip()
                else ""
            )
            stat_tags = (
                "<STATADJUSTMENTTYPE>GST</STATADJUSTMENTTYPE>"
                f"<TAXADJUSTMENT>{xml_escape(adj)}</TAXADJUSTMENT>"
                f"<VCHSTATUSTAXADJUSTMENT>{xml_escape(adj)}</VCHSTATUSTAXADJUSTMENT>"
                f"{ret_tag}"
            )

    nar_clean = (narration or (f"GST {adj}" if adj and adj != "None" else "Journal Adjustment")).strip()
    env = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        f"<BODY><IMPORTDATA>{_import_request_desc('Vouchers', company)}"
        '<REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">'
        '<VOUCHER VCHTYPE="Journal" ACTION="Create" OBJVIEW="Accounting Voucher View">'
        f"<DATE>{dt}</DATE><EFFECTIVEDATE>{dt}</EFFECTIVEDATE>"
        "<VOUCHERTYPENAME>Journal</VOUCHERTYPENAME>"
        "<PERSISTEDVIEW>Accounting Voucher View</PERSISTEDVIEW>"
        f"{vno_tag}{stat_tags}"
        f"<PARTYLEDGERNAME>{xml_escape(first_dr_ledger)}</PARTYLEDGERNAME>"
        f"<NARRATION>{xml_escape(nar_clean)}</NARRATION>"
        f"{''.join(ent_xmls)}"
        "</VOUCHER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )

    if dry_run:
        return {
            "dry_run": True,
            "company": company or SELECTED_COMPANY or "(active)",
            "date": dt,
            "total_dr": round(total_dr, 2),
            "total_cr": round(total_cr, 2),
            "gst_adjustment_type": adj or "None",
            "xml": env,
        }

    res = parse_import_result(tally_post(env, timeout=20))
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "voucher_type": "Journal",
        "date": dt,
        "total_dr": round(total_dr, 2),
        "total_cr": round(total_cr, 2),
        "gst_adjustment_type": adj or "None",
        "result": res,
    }


def tool_post_contra_voucher(
    date: str,
    from_ledger: str,
    to_ledger: str,
    amount: float,
    narration: str = "",
    check_duplicate: bool = True,
    dry_run: bool = False,
    company: str = "",
) -> dict:
    """
    Post a Contra voucher (Cash <-> Bank or Bank <-> Bank transfer).
    from_ledger is Credited (+amount), to_ledger is Debited (-amount).
    """
    f_led = (from_ledger or "").strip()
    t_led = (to_ledger or "").strip()
    amt = round(float(amount or 0.0), 2)
    if not f_led or not t_led:
        raise ValueError("Both 'from_ledger' and 'to_ledger' are required.")
    if f_led.lower() == t_led.lower():
        raise ValueError("'from_ledger' and 'to_ledger' cannot be the same ledger.")
    if amt <= 0:
        raise ValueError("'amount' must be greater than 0.")

    dt = norm_date(date)

    if check_duplicate and not dry_run:
        chk_xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>DupContra</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>{_sv_company_tag(company)}<SVFROMDATE>{dt}</SVFROMDATE><SVTODATE>{dt}</SVTODATE></STATICVARIABLES>
    <TDL><TDLMESSAGE><COLLECTION NAME="DupContra"><TYPE>Voucher</TYPE>
      <FETCH>MasterID, Date, VoucherTypeName, IsCancelled, AllLedgerEntries.LedgerName, AllLedgerEntries.Amount</FETCH>
    </COLLECTION></TDLMESSAGE></TDL>
  </DESC></BODY></ENVELOPE>"""
        root = parse_xml_safe(tally_post(chk_xml, timeout=15))
        for v in root.findall(".//VOUCHER"):
            if (v.findtext("ISCANCELLED") or "").strip().lower() == "yes":
                continue
            if (v.findtext("VOUCHERTYPENAME") or "").strip().lower() != "contra":
                continue
            if (v.findtext("DATE") or "").strip() != dt:
                continue
            led_map = {
                (e.findtext("LEDGERNAME") or "").strip().lower(): float(e.findtext("AMOUNT") or 0.0)
                for e in v.findall("ALLLEDGERENTRIES.LIST")
            }
            if (
                f_led.lower() in led_map
                and t_led.lower() in led_map
                and abs(abs(led_map[t_led.lower()]) - amt) < 0.01
            ):
                return {
                    "skipped_duplicate": True,
                    "existing_master_id": (v.findtext("MASTERID") or "").strip(),
                    "date": dt,
                    "from_ledger": f_led,
                    "to_ledger": t_led,
                    "amount": amt,
                }

    nar = (narration or f"Contra transfer {f_led} to {t_led}").strip()
    env = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        f"<BODY><IMPORTDATA>{_import_request_desc('Vouchers', company)}"
        '<REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">'
        '<VOUCHER VCHTYPE="Contra" ACTION="Create" OBJVIEW="Accounting Voucher View">'
        f"<DATE>{dt}</DATE><EFFECTIVEDATE>{dt}</EFFECTIVEDATE>"
        "<VOUCHERTYPENAME>Contra</VOUCHERTYPENAME>"
        "<PERSISTEDVIEW>Accounting Voucher View</PERSISTEDVIEW>"
        f"<PARTYLEDGERNAME>{xml_escape(t_led)}</PARTYLEDGERNAME>"
        f"<NARRATION>{xml_escape(nar)}</NARRATION>"
        "<ALLLEDGERENTRIES.LIST>"
        f"<LEDGERNAME>{xml_escape(t_led)}</LEDGERNAME>"
        "<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>"
        f"<AMOUNT>{fmt_amt(-amt)}</AMOUNT>"
        "</ALLLEDGERENTRIES.LIST>"
        "<ALLLEDGERENTRIES.LIST>"
        f"<LEDGERNAME>{xml_escape(f_led)}</LEDGERNAME>"
        "<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>"
        f"<AMOUNT>{fmt_amt(amt)}</AMOUNT>"
        "</ALLLEDGERENTRIES.LIST>"
        "</VOUCHER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )
    if dry_run:
        return {"dry_run": True, "date": dt, "from_ledger": f_led, "to_ledger": t_led, "amount": amt, "xml": env}

    res = parse_import_result(tally_post(env, timeout=20))
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "voucher_type": "Contra",
        "date": dt,
        "from_ledger": f_led,
        "to_ledger": t_led,
        "amount": amt,
        "result": res,
    }


def tool_post_credit_debit_note(
    voucher_type: str,
    date: str,
    party_name: str,
    note_number: str,
    taxable_amount: float,
    account_ledger: str = "",
    cgst_amount: float = 0.0,
    sgst_amount: float = 0.0,
    igst_amount: float = 0.0,
    round_off: float = 0.0,
    cgst_ledger: str = "",
    sgst_ledger: str = "",
    igst_ledger: str = "",
    round_off_ledger: str = "Round Off",
    original_invoice_no: str = "",
    original_invoice_date: str = "",
    reason: str = "01-Sales Return",
    party_gstin: str = "",
    state: str = "Rajasthan",
    place_of_supply: str = "",
    gst_reg_type: str = "",
    narration: str = "",
    dry_run: bool = False,
    company: str = "",
) -> dict:
    """
    Post a GST Credit Note (Sales Return) or Debit Note (Purchase Return) in
    Accounting Voucher mode with Original Invoice No/Date, GST Reason, and
    validated Party GSTIN / Place of Supply so it lands cleanly in GSTR-1 / 3B.
    """
    vt = (voucher_type or "").strip()
    if vt not in ("Credit Note", "Debit Note"):
        raise ValueError("voucher_type must be 'Credit Note' or 'Debit Note'.")

    dt = norm_date(date)
    party_clean = (party_name or "").strip()
    if not party_clean:
        raise ValueError("'party_name' is required.")

    taxable = round(float(taxable_amount or 0.0), 2)
    if taxable <= 0:
        raise ValueError("'taxable_amount' must be > 0.")
    cgst = round(float(cgst_amount or 0.0), 2)
    sgst = round(float(sgst_amount or 0.0), 2)
    igst = round(float(igst_amount or 0.0), 2)
    roff = round(float(round_off or 0.0), 2)
    total = round(taxable + cgst + sgst + igst + roff, 2)

    gstin_clean = (party_gstin or "").strip().upper()
    if gstin_clean:
        gv = validate_gstin(gstin_clean)
        if not gv["valid"]:
            raise ValueError(f"GSTIN checksum failed for '{gstin_clean}': {gv}")
        if not state and gv["state_name"] != "Unknown":
            state = gv["state_name"]

    st_clean = (state or "Rajasthan").strip()
    pos_clean = (place_of_supply or st_clean).strip()
    reg_clean = (gst_reg_type or ("Regular" if gstin_clean else "Unregistered/Consumer")).strip()

    is_credit_note = (vt == "Credit Note")
    acc_led = (account_ledger or ("Sales" if is_credit_note else "Purchases")).strip()
    cgst_led = (cgst_ledger or ("Output CGST" if is_credit_note else "Input CGST")).strip()
    sgst_led = (sgst_ledger or ("Output SGST" if is_credit_note else "Input SGST")).strip()
    igst_led = (igst_ledger or ("Output IGST" if is_credit_note else "Input IGST")).strip()

    # Credit Note (Sales Return): Party Cr (+total), Sales/Tax Dr (-amt)
    # Debit Note (Purchase Return): Party Dr (-total), Purchase/Tax Cr (+amt)
    party_amt = total if is_credit_note else -total
    party_deemed = "No" if is_credit_note else "Yes"
    sign = -1 if is_credit_note else 1
    opp_deemed = "Yes" if is_credit_note else "No"

    ref_name = (original_invoice_no or note_number or dt).strip()
    entries = [
        "<ALLLEDGERENTRIES.LIST>"
        f"<LEDGERNAME>{xml_escape(party_clean)}</LEDGERNAME>"
        f"<ISDEEMEDPOSITIVE>{party_deemed}</ISDEEMEDPOSITIVE>"
        "<ISPARTYLEDGER>Yes</ISPARTYLEDGER>"
        f"<AMOUNT>{fmt_amt(party_amt)}</AMOUNT>"
        "<BILLALLOCATIONS.LIST>"
        f"<NAME>{xml_escape(ref_name)}</NAME>"
        "<BILLTYPE>Agst Ref</BILLTYPE>"
        f"<AMOUNT>{fmt_amt(party_amt)}</AMOUNT>"
        "</BILLALLOCATIONS.LIST>"
        "</ALLLEDGERENTRIES.LIST>",
        "<ALLLEDGERENTRIES.LIST>"
        f"<LEDGERNAME>{xml_escape(acc_led)}</LEDGERNAME>"
        f"<ISDEEMEDPOSITIVE>{opp_deemed}</ISDEEMEDPOSITIVE>"
        f"<AMOUNT>{fmt_amt(sign * taxable)}</AMOUNT>"
        "</ALLLEDGERENTRIES.LIST>",
    ]
    for tax_amt, tax_led in ((cgst, cgst_led), (sgst, sgst_led), (igst, igst_led)):
        if abs(tax_amt) >= 0.01:
            entries.append(
                "<ALLLEDGERENTRIES.LIST>"
                f"<LEDGERNAME>{xml_escape(tax_led)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>{opp_deemed}</ISDEEMEDPOSITIVE>"
                f"<AMOUNT>{fmt_amt(sign * tax_amt)}</AMOUNT>"
                "</ALLLEDGERENTRIES.LIST>"
            )
    if abs(roff) >= 0.005:
        r_signed = sign * roff
        r_deemed = "Yes" if r_signed < 0 else "No"
        entries.append(
            "<ALLLEDGERENTRIES.LIST>"
            f"<LEDGERNAME>{xml_escape(round_off_ledger)}</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>{r_deemed}</ISDEEMEDPOSITIVE>"
            f"<AMOUNT>{fmt_amt(r_signed)}</AMOUNT>"
            "</ALLLEDGERENTRIES.LIST>"
        )

    orig_tags = ""
    if original_invoice_no.strip():
        orig_tags += f"<REFERENCE>{xml_escape(original_invoice_no.strip())}</REFERENCE>"
        orig_tags += f"<ORIGINALINVOICENO>{xml_escape(original_invoice_no.strip())}</ORIGINALINVOICENO>"
    if original_invoice_date.strip():
        odt = norm_date(original_invoice_date)
        orig_tags += f"<REFERENCEDATE>{odt}</REFERENCEDATE><ORIGINALINVOICEDATE>{odt}</ORIGINALINVOICEDATE>"
    if reason.strip():
        orig_tags += f"<GSTREASONFORISSUINGNOTE>{xml_escape(reason.strip())}</GSTREASONFORISSUINGNOTE>"

    gstin_tags = (
        f"<PARTYGSTIN>{gstin_clean}</PARTYGSTIN><CONSIGNEEGSTIN>{gstin_clean}</CONSIGNEEGSTIN>"
        if gstin_clean
        else ""
    )
    nar = (narration or f"{vt} #{note_number} agst {original_invoice_no or 'invoice'} ({reason})").strip()

    env = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        f"<BODY><IMPORTDATA>{_import_request_desc('Vouchers', company)}"
        '<REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">'
        f'<VOUCHER VCHTYPE="{xml_escape(vt)}" ACTION="Create" OBJVIEW="Accounting Voucher View">'
        f"<DATE>{dt}</DATE><EFFECTIVEDATE>{dt}</EFFECTIVEDATE>"
        f"<VOUCHERTYPENAME>{xml_escape(vt)}</VOUCHERTYPENAME>"
        "<PERSISTEDVIEW>Accounting Voucher View</PERSISTEDVIEW>"
        f"<VOUCHERNUMBER>{xml_escape(note_number.strip())}</VOUCHERNUMBER>"
        f"{orig_tags}"
        f"<PARTYLEDGERNAME>{xml_escape(party_clean)}</PARTYLEDGERNAME>"
        f"<PARTYNAME>{xml_escape(party_clean)}</PARTYNAME>"
        "<COUNTRYOFRESIDENCE>India</COUNTRYOFRESIDENCE>"
        f"<STATENAME>{xml_escape(st_clean)}</STATENAME>"
        f"<PLACEOFSUPPLY>{xml_escape(pos_clean)}</PLACEOFSUPPLY>"
        f"<CONSIGNEESTATENAME>{xml_escape(pos_clean)}</CONSIGNEESTATENAME>"
        f"<GSTREGISTRATIONTYPE>{xml_escape(reg_clean)}</GSTREGISTRATIONTYPE>"
        f"{gstin_tags}"
        f"<NARRATION>{xml_escape(nar)}</NARRATION>"
        f"{''.join(entries)}"
        "</VOUCHER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )

    if dry_run:
        return {"dry_run": True, "voucher_type": vt, "date": dt, "total": total, "xml": env}

    res = parse_import_result(tally_post(env, timeout=20))
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "voucher_type": vt,
        "note_number": note_number.strip(),
        "date": dt,
        "party_name": party_clean,
        "total": total,
        "result": res,
    }


UQC_MAP = {
    "NOS": "NOS-NUMBERS",
    "NO": "NOS-NUMBERS",
    "NUM": "NOS-NUMBERS",
    "PCS": "PCS-PIECES",
    "PC": "PCS-PIECES",
    "PIECE": "PCS-PIECES",
    "KGS": "KGS-KILOGRAMS",
    "KG": "KGS-KILOGRAMS",
    "GMS": "GMS-GRAMMES",
    "GM": "GMS-GRAMMES",
    "MTR": "MTR-METERS",
    "MTRS": "MTR-METERS",
    "SET": "SET-SETS",
    "SETS": "SET-SETS",
    "BOX": "BOX-BOX",
    "BAG": "BAG-BAGS",
    "BAGS": "BAG-BAGS",
    "LTR": "LTR-LITRES",
    "LTRS": "LTR-LITRES",
    "SQM": "SQM-SQ. METERS",
    "SQF": "SQF-SQUARE FEET",
    "MTS": "MTS-METRIC TON",
    "TON": "MTS-METRIC TON",
    "UNT": "UNT-UNITS",
    "UNIT": "UNT-UNITS",
    "PAC": "PAC-PACKS",
    "PKT": "PAC-PACKS",
    "ROL": "ROL-ROLLS",
    "BTL": "BTL-BOTTLES",
    "DOZ": "DOZ-DOZENS",
    "KW": "OTH-OTHERS",
    "KWP": "OTH-OTHERS",
    "OTH": "OTH-OTHERS",
}


def _resolve_uqc(unit_name: str, explicit_uqc: str = "") -> str:
    """Resolve official GST UQC (Unique Quantity Code) for TallyPrime UNIT master (GSTR-1 Table 12)."""
    if (explicit_uqc or "").strip():
        return explicit_uqc.strip().upper()
    key = re.sub(r"[^A-Z0-9]", "", (unit_name or "").strip().upper())
    return UQC_MAP.get(key, "OTH-OTHERS")


def _build_gst_and_hsn_blocks(
    app_from: str,
    gst_source: str,
    hsn_code: str = "",
    hsn_description: str = "",
    gst_rate: float = None,
    taxability: str = "Taxable",
    gst_classification: str = "",
    reverse_charge: bool = False,
    ineligible_itc: bool = False,
) -> list:
    """
    Build TallyPrime 3.x-7.x HSNDETAILS.LIST and GSTDETAILS.LIST XML blocks supporting:
      - 'gst_classification' -> Use GST Classification (recommended for 1-click bulk rate updates)
      - 'stock_group'        -> As per Company/Group (inherit from Stock Group or Company)
      - 'specify_here'       -> Specify Details Here (explicit HSN/GST rate on this master)
    """
    blocks = []
    mode = (gst_source or "").strip().lower()
    tax_clean = (taxability or "Taxable").strip()
    if tax_clean not in ("Taxable", "Exempt", "Nil Rated", "Non-GST"):
        raise ValueError("taxability must be 'Taxable', 'Exempt', 'Nil Rated', or 'Non-GST'.")

    if mode == "gst_classification":
        cls = (gst_classification or "").strip()
        if not cls:
            raise ValueError("'gst_classification' name is required when gst_source='gst_classification'.")
        cls_esc = xml_escape(cls)
        blocks.append(
            "<HSNDETAILS.LIST>"
            f"<APPLICABLEFROM>{app_from}</APPLICABLEFROM>"
            "<SRCOFHSNDETAILS>Use GST Classification</SRCOFHSNDETAILS>"
            f"<HSNCLASSIFICATIONNAME>{cls_esc}</HSNCLASSIFICATIONNAME>"
            "</HSNDETAILS.LIST>"
        )
        blocks.append(
            "<GSTDETAILS.LIST>"
            f"<APPLICABLEFROM>{app_from}</APPLICABLEFROM>"
            "<SRCOFGSTDETAILS>Use GST Classification</SRCOFGSTDETAILS>"
            f"<GSTCLASSIFICATIONNAME>{cls_esc}</GSTCLASSIFICATIONNAME>"
            "</GSTDETAILS.LIST>"
        )
        return blocks

    if mode in ("stock_group", "as_per_company_group", "company_group"):
        blocks.append(
            "<HSNDETAILS.LIST>"
            f"<APPLICABLEFROM>{app_from}</APPLICABLEFROM>"
            "<SRCOFHSNDETAILS>As per Company/Group</SRCOFHSNDETAILS>"
            "</HSNDETAILS.LIST>"
        )
        blocks.append(
            "<GSTDETAILS.LIST>"
            f"<APPLICABLEFROM>{app_from}</APPLICABLEFROM>"
            "<SRCOFGSTDETAILS>As per Company/Group</SRCOFGSTDETAILS>"
            "</GSTDETAILS.LIST>"
        )
        return blocks

    # Default: specify_here
    if (hsn_code or "").strip():
        blocks.append(
            "<HSNDETAILS.LIST>"
            f"<APPLICABLEFROM>{app_from}</APPLICABLEFROM>"
            "<SRCOFHSNDETAILS>Specify Details Here</SRCOFHSNDETAILS>"
            f"<HSNCODE>{xml_escape(hsn_code.strip())}</HSNCODE>"
            f"<HSN>{xml_escape((hsn_description or hsn_code).strip())}</HSN>"
            "</HSNDETAILS.LIST>"
        )

    if gst_rate is not None:
        igst_r = round(float(gst_rate), 2)
        half_r = round(igst_r / 2.0, 2)
        blocks.append(
            "<GSTDETAILS.LIST>"
            f"<APPLICABLEFROM>{app_from}</APPLICABLEFROM>"
            "<SRCOFGSTDETAILS>Specify Details Here</SRCOFGSTDETAILS>"
            "<CALCULATIONTYPE>On Value</CALCULATIONTYPE>"
            f"<TAXABILITY>{xml_escape(tax_clean)}</TAXABILITY>"
            "<ISREVERSECHARGEAPPLICABLE>" + ("Yes" if reverse_charge else "No") + "</ISREVERSECHARGEAPPLICABLE>"
            "<ISNONGSTGOODS>" + ("Yes" if tax_clean == "Non-GST" else "No") + "</ISNONGSTGOODS>"
            "<GSTINELIGIBLEITC>" + ("Yes" if ineligible_itc else "No") + "</GSTINELIGIBLEITC>"
            "<STATEWISEDETAILS.LIST>"
            "<STATENAME>&#4; Any</STATENAME>"
            "<RATEDETAILS.LIST><GSTRATEDUTYHEAD>CGST</GSTRATEDUTYHEAD><GSTRATEVALUATIONTYPE>Based on Value</GSTRATEVALUATIONTYPE>"
            f"<GSTRATE>{half_r}</GSTRATE></RATEDETAILS.LIST>"
            "<RATEDETAILS.LIST><GSTRATEDUTYHEAD>SGST/UTGST</GSTRATEDUTYHEAD><GSTRATEVALUATIONTYPE>Based on Value</GSTRATEVALUATIONTYPE>"
            f"<GSTRATE>{half_r}</GSTRATE></RATEDETAILS.LIST>"
            "<RATEDETAILS.LIST><GSTRATEDUTYHEAD>IGST</GSTRATEDUTYHEAD><GSTRATEVALUATIONTYPE>Based on Value</GSTRATEVALUATIONTYPE>"
            f"<GSTRATE>{igst_r}</GSTRATE></RATEDETAILS.LIST>"
            "</STATEWISEDETAILS.LIST>"
            "</GSTDETAILS.LIST>"
        )
    return blocks


def tool_create_or_update_gst_classification(
    name: str,
    hsn_code: str,
    gst_rate: float,
    hsn_description: str = "",
    taxability: str = "Taxable",
    reverse_charge: bool = False,
    ineligible_itc: bool = False,
    action: str = "Create",
    applicable_from: str = "",
    dry_run: bool = False,
    company: str = "",
) -> dict:
    """
    Create or alter a reusable TallyPrime GST Classification master (HSN/SAC + GST Rate).
    Link Stock Groups, Stock Items, or Ledgers to this Classification so a single rate
    update applies across all linked masters automatically.
    """
    clean_name = (name or "").strip()
    clean_hsn = (hsn_code or "").strip()
    if not clean_name or not clean_hsn:
        raise ValueError("Both 'name' and 'hsn_code' are required for a GST Classification.")
    act = "Alter" if (action or "").strip().lower() == "alter" else "Create"
    app_from = norm_date(applicable_from) if applicable_from else _default_indian_fy_start()

    blocks = _build_gst_and_hsn_blocks(
        app_from=app_from,
        gst_source="specify_here",
        hsn_code=clean_hsn,
        hsn_description=hsn_description or clean_name,
        gst_rate=gst_rate,
        taxability=taxability,
        reverse_charge=reverse_charge,
        ineligible_itc=ineligible_itc,
    )
    parts = [f'<NAME.LIST TYPE="String"><NAME>{xml_escape(clean_name)}</NAME></NAME.LIST>'] + blocks
    env = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        f"<BODY><IMPORTDATA>{_import_request_desc('All Masters', company)}"
        '<REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">'
        f'<GSTCLASSIFICATION NAME="{xml_escape(clean_name)}" ACTION="{act}">'
        f"{''.join(parts)}</GSTCLASSIFICATION></TALLYMESSAGE>"
        "</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )
    if dry_run:
        return {
            "dry_run": True,
            "gst_classification": clean_name,
            "hsn_code": clean_hsn,
            "gst_rate": round(float(gst_rate), 2),
            "applicable_from": app_from,
            "xml": env,
        }
    res = parse_import_result(tally_post(env, timeout=20))
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "gst_classification": clean_name,
        "action": act,
        "hsn_code": clean_hsn,
        "gst_rate": round(float(gst_rate), 2),
        "applicable_from": app_from,
        "result": res,
    }


def tool_create_or_update_stock_group(
    name: str,
    parent: str = "Primary",
    action: str = "Create",
    gst_source: str = "specify_here",
    gst_classification: str = "",
    hsn_code: str = "",
    hsn_description: str = "",
    gst_rate: float = None,
    taxability: str = "Taxable",
    applicable_from: str = "",
    dry_run: bool = False,
    company: str = "",
) -> dict:
    """
    Create or alter a TallyPrime Stock Group with group-level HSN/GST details
    or linked to a reusable GST Classification so child Stock Items inherit rates cleanly.
    """
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("'name' is required for a Stock Group.")
    act = "Alter" if (action or "").strip().lower() == "alter" else "Create"
    app_from = norm_date(applicable_from) if applicable_from else _default_indian_fy_start()
    parent_clean = (parent or "Primary").strip()

    parts = [
        f'<NAME.LIST TYPE="String"><NAME>{xml_escape(clean_name)}</NAME></NAME.LIST>',
        f"<PARENT>{xml_escape(parent_clean)}</PARENT>",
        "<ISADDABLE>Yes</ISADDABLE>",
    ]
    parts.extend(
        _build_gst_and_hsn_blocks(
            app_from=app_from,
            gst_source=gst_source,
            hsn_code=hsn_code,
            hsn_description=hsn_description or clean_name,
            gst_rate=gst_rate,
            taxability=taxability,
            gst_classification=gst_classification,
        )
    )
    env = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        f"<BODY><IMPORTDATA>{_import_request_desc('All Masters', company)}"
        '<REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">'
        f'<STOCKGROUP NAME="{xml_escape(clean_name)}" ACTION="{act}">'
        f"{''.join(parts)}</STOCKGROUP></TALLYMESSAGE>"
        "</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )
    if dry_run:
        return {
            "dry_run": True,
            "stock_group": clean_name,
            "parent": parent_clean,
            "gst_source": gst_source,
            "gst_classification": gst_classification,
            "hsn_code": hsn_code,
            "gst_rate": gst_rate,
            "xml": env,
        }
    res = parse_import_result(tally_post(env, timeout=20))
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "stock_group": clean_name,
        "parent": parent_clean,
        "action": act,
        "gst_source": gst_source,
        "result": res,
    }


def tool_create_or_update_stock_item(
    name: str,
    base_unit: str = "NOS",
    group: str = "",
    action: str = "Create",
    gst_source: str = "",
    gst_classification: str = "",
    hsn_code: str = "",
    hsn_description: str = "",
    gst_rate: float = None,
    taxability: str = "Taxable",
    gst_applicable: str = "Applicable",
    type_of_supply: str = "Goods",
    uqc: str = "",
    applicable_from: str = "",
    create_unit_if_missing: bool = True,
    dry_run: bool = False,
    company: str = "",
) -> dict:
    """
    Create or alter a TallyPrime 3.x-7.x StockItem with valid BASEUNITS + official GST UQC
    (REPORTINGUQCNAME), and clean HSN/GST configuration via GST Classification, Stock Group
    inheritance, or explicit item-level override.
    """
    clean_name = (name or "").strip()
    unit_clean = (base_unit or "").strip()
    if not clean_name:
        raise ValueError("'name' is required.")
    if not unit_clean or "not applicable" in unit_clean.lower():
        raise ValueError("A valid 'base_unit' (e.g. 'NOS', 'PCS', 'SET', 'KGS') is required; never 'Not Applicable'.")

    act = "Alter" if (action or "").strip().lower() == "alter" else "Create"
    app_from = norm_date(applicable_from) if applicable_from else _default_indian_fy_start()
    resolved_uqc = _resolve_uqc(unit_clean, uqc)
    supply_clean = "Services" if (type_of_supply or "").strip().lower().startswith("serv") else "Goods"

    effective_source = (gst_source or "").strip().lower()
    if not effective_source:
        if (gst_classification or "").strip():
            effective_source = "gst_classification"
        elif hsn_code.strip() or gst_rate is not None:
            effective_source = "specify_here"
        elif group.strip():
            effective_source = "stock_group"
        else:
            effective_source = "specify_here"

    unit_msg = ""
    if create_unit_if_missing:
        uqc_esc = xml_escape(resolved_uqc)
        unit_msg = (
            '<TALLYMESSAGE xmlns:UDF="TallyUDF">'
            f'<UNIT NAME="{xml_escape(unit_clean)}" ACTION="Create">'
            f"<NAME>{xml_escape(unit_clean)}</NAME>"
            "<ISSIMPLEUNIT>Yes</ISSIMPLEUNIT>"
            f"<GSTREPUOM>{uqc_esc}</GSTREPUOM>"
            "<REPORTINGUQCDETAILS.LIST>"
            f"<APPLICABLEFROM>{app_from}</APPLICABLEFROM>"
            f"<REPORTINGUQCNAME>{uqc_esc}</REPORTINGUQCNAME>"
            "</REPORTINGUQCDETAILS.LIST>"
            "</UNIT></TALLYMESSAGE>"
        )

    parts = [
        f'<NAME.LIST TYPE="String"><NAME>{xml_escape(clean_name)}</NAME></NAME.LIST>',
        f"<BASEUNITS>{xml_escape(unit_clean)}</BASEUNITS>",
        f"<GSTTYPEOFSUPPLY>{supply_clean}</GSTTYPEOFSUPPLY>",
    ]
    if group.strip():
        parts.append(f"<PARENT>{xml_escape(group.strip())}</PARENT>")

    if gst_applicable.strip().lower() == "not applicable":
        parts.append("<GSTAPPLICABLE>&#4; Not Applicable</GSTAPPLICABLE>")
    else:
        parts.append("<GSTAPPLICABLE>&#4; Applicable</GSTAPPLICABLE>")
        parts.extend(
            _build_gst_and_hsn_blocks(
                app_from=app_from,
                gst_source=effective_source,
                hsn_code=hsn_code,
                hsn_description=hsn_description or clean_name,
                gst_rate=gst_rate,
                taxability=taxability,
                gst_classification=gst_classification,
            )
        )

    env = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        f"<BODY><IMPORTDATA>{_import_request_desc('All Masters', company)}"
        f"<REQUESTDATA>{unit_msg}"
        '<TALLYMESSAGE xmlns:UDF="TallyUDF">'
        f'<STOCKITEM NAME="{xml_escape(clean_name)}" ACTION="{act}">'
        f"{''.join(parts)}</STOCKITEM></TALLYMESSAGE>"
        "</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )

    if dry_run:
        return {
            "dry_run": True,
            "stock_item": clean_name,
            "base_unit": unit_clean,
            "uqc": resolved_uqc,
            "gst_source": effective_source,
            "gst_classification": gst_classification,
            "hsn_code": hsn_code,
            "gst_rate": gst_rate,
            "xml": env,
        }

    res = parse_import_result(tally_post(env, timeout=20))
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "stock_item": clean_name,
        "action": act,
        "base_unit": unit_clean,
        "uqc": resolved_uqc,
        "gst_source": effective_source,
        "hsn_code": hsn_code.strip(),
        "gst_rate": gst_rate,
        "result": res,
    }

def tool_audit_gstr1_vs_3b(
    from_date: str,
    to_date: str,
    home_state: str = "",
    company: str = "",
) -> dict:
    """
    Live GSTR-1 vs GSTR-3B reconciliation & Uncertain/Excluded Transactions scanner.
    Fetches live TallyPrime VchGSTStatusIsIncluded / IsUncertain / IsExcluded flags
    and diagnoses exact root causes (invalid GSTIN, missing Place of Supply/State,
    intra-state vs inter-state tax mismatch, missing registration type) with
    actionable fix hints for tally_fix_voucher_for_gst_return.
    """
    fd = norm_date(from_date)
    td = norm_date(to_date)

    resolved_home = (home_state or "").strip()
    if not resolved_home:
        try:
            cmp_info = tool_get_company_details(company=company)
            resolved_home = (cmp_info.get("state") or "").strip()
        except Exception:
            resolved_home = "Rajasthan"

    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>GstAuditVch</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES>
      <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      {_sv_company_tag(company)}
      <SVFROMDATE>{fd}</SVFROMDATE>
      <SVTODATE>{td}</SVTODATE>
    </STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="GstAuditVch">
        <TYPE>Voucher</TYPE>
        <FETCH>MasterID, Date, VoucherTypeName, VoucherNumber, PartyLedgerName, PartyGSTIN, StateName, PlaceOfSupply, CountryOfResidence, GSTRegistrationType, IsCancelled, IsOptional, VchGSTStatusIsIncluded, VchGSTStatusIsUncertain, VchGSTStatusIsExcluded, VchGSTStatusIsApplicable, GSTReasonForRejection, AllLedgerEntries.LedgerName, AllLedgerEntries.Amount, LedgerEntries.LedgerName, LedgerEntries.Amount</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    root = parse_xml_safe(tally_post(xml, timeout=30))

    gstr1_included = {"IGST": 0.0, "CGST": 0.0, "SGST": 0.0, "count": 0}
    gstr1_uncertain = {"IGST": 0.0, "CGST": 0.0, "SGST": 0.0, "count": 0}
    gstr3b_output_all = {"IGST": 0.0, "CGST": 0.0, "SGST": 0.0}
    gstr3b_input_itc = {"IGST": 0.0, "CGST": 0.0, "SGST": 0.0}
    uncertain_vouchers = []
    home_l = resolved_home.lower()

    for v in root.findall(".//VOUCHER"):
        if (v.findtext("ISCANCELLED") or "").strip().lower() == "yes":
            continue
        if (v.findtext("ISOPTIONAL") or "").strip().lower() == "yes":
            continue
        dt = (v.findtext("DATE") or "").strip()
        if dt < fd or dt > td:
            continue

        vt = (v.findtext("VOUCHERTYPENAME") or "").strip()
        vtu = vt.upper()
        is_outward = ("SALES" in vtu) or ("CREDIT NOTE" in vtu)
        is_inward = ("PURCHASE" in vtu) or ("DEBIT NOTE" in vtu)
        is_journal = ("JOURNAL" in vtu)
        if not (is_outward or is_inward or is_journal):
            continue

        entries = v.findall("ALLLEDGERENTRIES.LIST") or v.findall("LEDGERENTRIES.LIST")
        v_tax = {"IGST": 0.0, "CGST": 0.0, "SGST": 0.0}
        for e in entries:
            head = _classify_gst_head(e.findtext("LEDGERNAME") or "")
            if not head:
                continue
            amt = float(e.findtext("AMOUNT") or 0.0)
            if abs(amt) < 0.005:
                continue
            if is_outward:
                # Sales: tax Cr (+amt); Credit Note: tax Dr (-amt) -> net outward tax = amt
                v_tax[head] += amt
            elif is_inward:
                # Purchase: tax Dr (-amt); Debit Note: tax Cr (+amt) -> net ITC = -amt
                v_tax[head] += -amt
            else:
                v_tax[head] += -amt

        has_gst = any(abs(val) >= 0.01 for val in v_tax.values())
        is_inc = (v.findtext("VCHGSTSTATUSISINCLUDED") or "").strip().lower()
        is_unc = (v.findtext("VCHGSTSTATUSISUNCERTAIN") or "").strip().lower()
        is_exc = (v.findtext("VCHGSTSTATUSISEXCLUDED") or "").strip().lower()

        if is_outward:
            for h in ("IGST", "CGST", "SGST"):
                gstr3b_output_all[h] += v_tax[h]
            if is_unc == "yes" or is_exc == "yes":
                gstr1_uncertain["count"] += 1
                for h in ("IGST", "CGST", "SGST"):
                    gstr1_uncertain[h] += v_tax[h]
            else:
                gstr1_included["count"] += 1
                for h in ("IGST", "CGST", "SGST"):
                    gstr1_included[h] += v_tax[h]
        elif is_inward:
            for h in ("IGST", "CGST", "SGST"):
                gstr3b_input_itc[h] += v_tax[h]
        elif is_journal and has_gst:
            for h in ("IGST", "CGST", "SGST"):
                gstr3b_input_itc[h] += v_tax[h]

        if not (is_outward or is_inward):
            continue

        # Run deterministic diagnostic checks on every outward/inward GST voucher
        mid = (v.findtext("MASTERID") or "").strip()
        vno = (v.findtext("VOUCHERNUMBER") or "").strip()
        party = (v.findtext("PARTYLEDGERNAME") or "").strip()
        pgstin = (v.findtext("PARTYGSTIN") or "").strip().upper()
        st = (v.findtext("STATENAME") or "").strip()
        pos = (v.findtext("PLACEOFSUPPLY") or "").strip()
        reg = (v.findtext("GSTREGISTRATIONTYPE") or "").strip()
        rej = (v.findtext("GSTREASONFORREJECTION") or "").strip()

        issues = []
        suggested_fix = {"master_id": mid, "date": dt}
        if is_unc == "yes":
            issues.append(f"TALLY_FLAGGED_UNCERTAIN{(': ' + rej) if rej else ''}")
        if is_exc == "yes" and has_gst:
            issues.append("TALLY_FLAGGED_EXCLUDED_WITH_GST")

        gstin_state = ""
        if pgstin:
            gv = validate_gstin(pgstin)
            if not gv["valid"]:
                issues.append(f"INVALID_GSTIN ({pgstin})")
            else:
                gstin_state = gv["state_name"]
                if reg and "unregistered" in reg.lower():
                    issues.append("UNREGISTERED_TYPE_WITH_VALID_GSTIN")
                    suggested_fix["gst_reg_type"] = "Regular"
        elif reg and reg.lower() in ("regular", "composition"):
            issues.append(f"MISSING_GSTIN_FOR_{reg.upper()}_PARTY")

        if has_gst and not pos and not st:
            issues.append("MISSING_STATE_AND_PLACE_OF_SUPPLY")
            suggested_fix["state"] = gstin_state or resolved_home
            suggested_fix["place_of_supply"] = gstin_state or resolved_home
        elif has_gst and not pos:
            issues.append("MISSING_PLACE_OF_SUPPLY")
            suggested_fix["place_of_supply"] = st or gstin_state or resolved_home

        if has_gst and not reg:
            issues.append("MISSING_GST_REGISTRATION_TYPE")
            suggested_fix["gst_reg_type"] = "Regular" if pgstin else "Unregistered/Consumer"

        eff_pos = (pos or st or gstin_state).strip().lower()
        if eff_pos and home_l:
            is_inter = (eff_pos != home_l)
            has_cgst_sgst = (abs(v_tax["CGST"]) >= 0.01 or abs(v_tax["SGST"]) >= 0.01)
            has_igst = (abs(v_tax["IGST"]) >= 0.01)
            if is_inter and has_cgst_sgst:
                issues.append(f"INTERSTATE_PARTY_CHARGED_CGST_SGST (Home={resolved_home}, POS={pos or st})")
            elif (not is_inter) and has_igst:
                issues.append(f"INTRASTATE_PARTY_CHARGED_IGST (Home={resolved_home}, POS={pos or st})")

        if issues:
            uncertain_vouchers.append({
                "master_id": mid,
                "date": dt,
                "voucher_type": vt,
                "voucher_number": vno,
                "party_name": party,
                "party_gstin": pgstin,
                "state": st,
                "place_of_supply": pos,
                "gst_reg_type": reg,
                "tally_status": (
                    "Uncertain" if is_unc == "yes" else ("Excluded" if is_exc == "yes" else ("Included" if is_inc == "yes" else "Unknown"))
                ),
                "tax": {k: round(val, 2) for k, val in v_tax.items()},
                "issues": issues,
                "suggested_fix": suggested_fix,
            })

    variance = {
        h: round(gstr3b_output_all[h] - gstr1_included[h], 2)
        for h in ("IGST", "CGST", "SGST")
    }
    variance["total"] = round(sum(variance.values()), 2)

    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "home_state": resolved_home,
        "from_date": fd,
        "to_date": td,
        "gstr1_included_output": {k: round(v, 2) if isinstance(v, float) else v for k, v in gstr1_included.items()},
        "gstr1_uncertain_or_excluded_output": {k: round(v, 2) if isinstance(v, float) else v for k, v in gstr1_uncertain.items()},
        "gstr3b_total_output": {k: round(v, 2) for k, v in gstr3b_output_all.items()},
        "gstr3b_total_input_itc": {k: round(v, 2) for k, v in gstr3b_input_itc.items()},
        "gstr1_vs_3b_output_variance": variance,
        "mismatch_detected": abs(variance["total"]) >= 0.01 or len(uncertain_vouchers) > 0,
        "flagged_voucher_count": len(uncertain_vouchers),
        "flagged_vouchers": uncertain_vouchers,
    }


def tool_fix_voucher_for_gst_return(
    master_id: str,
    date: str,
    party_gstin: str = "",
    state: str = "",
    place_of_supply: str = "",
    gst_reg_type: str = "",
    country: str = "India",
    gst_nature_of_transaction: str = "",
    vch_status_tax_adjustment: str = "Default",
    is_gst_overridden: bool = None,
    fix_round_off_sign: bool = True,
    sync_party_ledger: bool = False,
    party_ledger_group: str = "Sundry Debtors",
    dry_run: bool = False,
    company: str = "",
) -> dict:
    """
    Safely alter an Uncertain/Excluded voucher by Master ID + Date to move it
    into 'Included in Return' (GSTR-1 / GSTR-3B) while preserving all inventory
    lines & descriptions verbatim, enforcing the IRN/E-Way-Bill safety lock,
    and verifying VchGSTStatusIsIncluded via live read-back.
    """
    dt = norm_date(date)
    live_v = _fetch_voucher_by_master_id(master_id, dt, company=company)
    vt = (live_v.findtext("VOUCHERTYPENAME") or "").strip()
    vno = (live_v.findtext("VOUCHERNUMBER") or "").strip()
    party = (live_v.findtext("PARTYLEDGERNAME") or "").strip()

    # Safety Guard: Never alter a voucher with IRN or E-Way Bill
    irn = (live_v.findtext(".//IRN") or "").strip()
    ewb = (live_v.findtext(".//EWAYBILLNO") or live_v.findtext(".//BILLNO") or "").strip()
    if irn or (ewb and len(ewb) >= 12 and ewb.isdigit()):
        raise RuntimeError(
            f"SAFETY BLOCK: Voucher #{vno} (MID {master_id}) has IRN='{irn}' / EWB='{ewb}'. "
            "Never alter an invoice with an IRN or E-Way Bill."
        )

    before_status = {
        "included": (live_v.findtext("VCHGSTSTATUSISINCLUDED") or "").strip(),
        "uncertain": (live_v.findtext("VCHGSTSTATUSISUNCERTAIN") or "").strip(),
        "excluded": (live_v.findtext("VCHGSTSTATUSISEXCLUDED") or "").strip(),
    }

    gstin_clean = (party_gstin or "").strip().upper()
    resolved_state = (state or "").strip()
    if gstin_clean:
        gv = validate_gstin(gstin_clean)
        if not gv["valid"]:
            raise ValueError(f"GSTIN checksum failed for '{gstin_clean}': {gv}")
        if not resolved_state and gv["state_name"] != "Unknown":
            resolved_state = gv["state_name"]

    resolved_pos = (place_of_supply or resolved_state or (live_v.findtext("PLACEOFSUPPLY") or "").strip()).strip()
    resolved_reg = (gst_reg_type or ("Regular" if gstin_clean else (live_v.findtext("GSTREGISTRATIONTYPE") or "").strip())).strip()

    def _set_or_add(parent_el: ET.Element, tag: str, val: str) -> None:
        if not val:
            return
        child = parent_el.find(tag)
        if child is None:
            child = ET.SubElement(parent_el, tag)
        child.text = val

    # Mutate a copy of the live VOUCHER XML element so ALL inventory/descriptions/bills stay intact
    v_copy = ET.fromstring(ET.tostring(live_v, encoding="unicode"))
    v_copy.attrib["VCHTYPE"] = vt
    v_copy.attrib["ACTION"] = "Alter"
    v_copy.attrib["DATE"] = dt
    v_copy.attrib["TAGNAME"] = "Master ID"
    v_copy.attrib["TAGVALUE"] = str(master_id).strip()

    _set_or_add(v_copy, "COUNTRYOFRESIDENCE", (country or "India").strip())
    _set_or_add(v_copy, "CONSIGNEECOUNTRYNAME", (country or "India").strip())
    if resolved_state:
        _set_or_add(v_copy, "STATENAME", resolved_state)
    if resolved_pos:
        _set_or_add(v_copy, "PLACEOFSUPPLY", resolved_pos)
        _set_or_add(v_copy, "CONSIGNEESTATENAME", resolved_pos)
    if gstin_clean:
        _set_or_add(v_copy, "PARTYGSTIN", gstin_clean)
        _set_or_add(v_copy, "CONSIGNEEGSTIN", gstin_clean)
    if resolved_reg:
        _set_or_add(v_copy, "GSTREGISTRATIONTYPE", resolved_reg)
    if gst_nature_of_transaction.strip():
        _set_or_add(v_copy, "GSTNATUREOFTRANSACTION", gst_nature_of_transaction.strip())
    if vch_status_tax_adjustment.strip():
        _set_or_add(v_copy, "VCHSTATUSTAXADJUSTMENT", vch_status_tax_adjustment.strip())
    if is_gst_overridden is not None:
        _set_or_add(v_copy, "ISGSTOVERRIDDEN", _bool_yes_no(is_gst_overridden))

    # Enforce Sales Invoice View ROUND OFF rule (ISDEEMEDPOSITIVE=No even for negative amounts)
    if fix_round_off_sign and "sales" in vt.lower():
        for le in v_copy.findall("LEDGERENTRIES.LIST") + v_copy.findall("ALLLEDGERENTRIES.LIST"):
            if "round" in (le.findtext("LEDGERNAME") or "").strip().lower():
                _set_or_add(le, "ISDEEMEDPOSITIVE", "No")

    v_xml_str = ET.tostring(v_copy, encoding="unicode")
    env = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        f"<BODY><IMPORTDATA>{_import_request_desc('Vouchers', company)}"
        f'<REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF">{v_xml_str}</TALLYMESSAGE></REQUESTDATA>'
        "</IMPORTDATA></BODY></ENVELOPE>"
    )

    if dry_run:
        return {
            "dry_run": True,
            "master_id": str(master_id),
            "voucher_number": vno,
            "voucher_type": vt,
            "before_status": before_status,
            "applied_fields": {
                "party_gstin": gstin_clean,
                "state": resolved_state,
                "place_of_supply": resolved_pos,
                "gst_reg_type": resolved_reg,
                "gst_nature_of_transaction": gst_nature_of_transaction.strip(),
            },
            "xml": env,
        }

    ledger_sync_res = None
    if sync_party_ledger and party:
        ledger_sync_res = tool_create_or_update_ledger(
            name=party,
            group=party_ledger_group,
            action="Alter",
            gstin=gstin_clean,
            state=resolved_state or resolved_pos,
            gst_reg_type=resolved_reg,
            company=company,
        )

    res = parse_import_result(tally_post(env, timeout=20))
    after_status = {}
    try:
        chk = _fetch_voucher_by_master_id(master_id, dt, company=company)
        after_status = {
            "included": (chk.findtext("VCHGSTSTATUSISINCLUDED") or "").strip(),
            "uncertain": (chk.findtext("VCHGSTSTATUSISUNCERTAIN") or "").strip(),
            "excluded": (chk.findtext("VCHGSTSTATUSISEXCLUDED") or "").strip(),
        }
    except Exception:
        pass

    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "master_id": str(master_id),
        "voucher_number": vno,
        "voucher_type": vt,
        "party_name": party,
        "before_status": before_status,
        "after_status": after_status,
        "included_in_return_now": after_status.get("included", "").lower() == "yes",
        "ledger_sync": ledger_sync_res,
        "result": res,
    }


def tool_compute_gst_setoff(
    output_igst: float = None,
    output_cgst: float = None,
    output_sgst: float = None,
    input_igst: float = None,
    input_cgst: float = None,
    input_sgst: float = None,
    from_date: str = "",
    to_date: str = "",
    journal_date: str = "",
    output_igst_ledger: str = "Output IGST",
    output_cgst_ledger: str = "Output CGST",
    output_sgst_ledger: str = "Output SGST",
    input_igst_ledger: str = "Input IGST",
    input_cgst_ledger: str = "Input CGST",
    input_sgst_ledger: str = "Input SGST",
    post_journal: bool = False,
    dry_run: bool = False,
    company: str = "",
) -> dict:
    """
    Compute legal Indian GST Section 49 / Rule 88A ITC Set-Off:
      1) Exhaust Input IGST first: Output IGST -> Output CGST -> Output SGST
      2) Input CGST -> Output CGST -> remaining Output IGST (NEVER Output SGST)
      3) Input SGST -> Output SGST -> remaining Output IGST (NEVER Output CGST)
    Generates the exact balanced month-end GST Set-Off Journal entries and
    optionally posts them to TallyPrime when post_journal=True.
    """
    if all(v is None for v in (output_igst, output_cgst, output_sgst, input_igst, input_cgst, input_sgst)):
        if not from_date or not to_date:
            raise ValueError("Pass either explicit tax amounts OR both from_date and to_date to fetch live Tally GST balances.")
        audit = tool_audit_gstr1_vs_3b(from_date=from_date, to_date=to_date, company=company)
        out_i = max(0.0, float(audit["gstr3b_total_output"]["IGST"]))
        out_c = max(0.0, float(audit["gstr3b_total_output"]["CGST"]))
        out_s = max(0.0, float(audit["gstr3b_total_output"]["SGST"]))
        in_i = max(0.0, float(audit["gstr3b_total_input_itc"]["IGST"]))
        in_c = max(0.0, float(audit["gstr3b_total_input_itc"]["CGST"]))
        in_s = max(0.0, float(audit["gstr3b_total_input_itc"]["SGST"]))
    else:
        out_i = max(0.0, round(float(output_igst or 0.0), 2))
        out_c = max(0.0, round(float(output_cgst or 0.0), 2))
        out_s = max(0.0, round(float(output_sgst or 0.0), 2))
        in_i = max(0.0, round(float(input_igst or 0.0), 2))
        in_c = max(0.0, round(float(input_cgst or 0.0), 2))
        in_s = max(0.0, round(float(input_sgst or 0.0), 2))

    rem_out = {"IGST": out_i, "CGST": out_c, "SGST": out_s}
    rem_in = {"IGST": in_i, "CGST": in_c, "SGST": in_s}
    util = {}

    def _apply(in_head: str, out_head: str) -> None:
        used = round(min(rem_in[in_head], rem_out[out_head]), 2)
        if used > 0:
            rem_in[in_head] = round(rem_in[in_head] - used, 2)
            rem_out[out_head] = round(rem_out[out_head] - used, 2)
            util[f"{in_head}_to_{out_head}"] = used

    # Rule 88A strict order
    _apply("IGST", "IGST")
    _apply("IGST", "CGST")
    _apply("IGST", "SGST")
    _apply("CGST", "CGST")
    _apply("CGST", "IGST")
    _apply("SGST", "SGST")
    _apply("SGST", "IGST")

    # Build balanced Journal entries (Dr Output Tax settled, Cr Input ITC utilized)
    dr_map = {
        output_igst_ledger: round(out_i - rem_out["IGST"], 2),
        output_cgst_ledger: round(out_c - rem_out["CGST"], 2),
        output_sgst_ledger: round(out_s - rem_out["SGST"], 2),
    }
    cr_map = {
        input_igst_ledger: round(in_i - rem_in["IGST"], 2),
        input_cgst_ledger: round(in_c - rem_in["CGST"], 2),
        input_sgst_ledger: round(in_s - rem_in["SGST"], 2),
    }
    journal_entries = []
    for led, amt in dr_map.items():
        if amt >= 0.01:
            journal_entries.append({"ledger": led, "amount": amt, "drcr": "Dr"})
    for led, amt in cr_map.items():
        if amt >= 0.01:
            journal_entries.append({"ledger": led, "amount": amt, "drcr": "Cr"})

    journal_res = None
    if post_journal and journal_entries:
        jdate = journal_date or to_date or datetime.date.today().strftime("%Y%m%d")
        journal_res = tool_post_journal_voucher(
            date=jdate,
            entries=journal_entries,
            narration=f"GST Rule 88A ITC Set-off ({from_date or jdate} to {to_date or jdate})",
            gst_adjustment_type="ITC Set-off",
            dry_run=dry_run,
            company=company,
        )

    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "input_opening": {"IGST": in_i, "CGST": in_c, "SGST": in_s},
        "output_liability": {"IGST": out_i, "CGST": out_c, "SGST": out_s},
        "rule_88a_utilization": util,
        "total_itc_utilized": round(sum(util.values()), 2),
        "net_cash_payable_pmt06": rem_out,
        "total_cash_payable": round(sum(rem_out.values()), 2),
        "closing_itc_carryforward": rem_in,
        "total_closing_itc": round(sum(rem_in.values()), 2),
        "journal_entries": journal_entries,
        "journal_result": journal_res,
    }



# ---------------------------------------------------------------------------
# v2.3.0 Tools: Cold Backup, GSTR-2B Reconciler, Outstanding Bills Ageing,
# Ledger Statement, Financial Summary (TB/P&L/BS), Batch Uncertain Fixer
# ---------------------------------------------------------------------------

def tool_backup_company(
    company_number: str = "",
    backup_dir: str = "",
    dry_run: bool = False,
) -> dict:
    """
    Take a cold timestamped .zip backup of a Tally company data folder
    (e.g. before bulk alterations, deletions, or month-end GST filing).
    """
    ini = _read_tally_ini()
    data_dir = ini["data_dir"]
    code = re.sub(r"\D", "", str(company_number or ""))
    if not code:
        try:
            st = tool_check_connection()
            active = (st.get("active_company") or SELECTED_COMPANY or "").strip().lower()
            for c in st.get("loaded_companies", []):
                if active and c["name"].strip().lower() == active:
                    code = c["company_number"]
                    break
            if not code and st.get("loaded_companies"):
                code = st["loaded_companies"][0]["company_number"]
        except Exception:
            pass
    if not code:
        code = re.sub(r"\D", "", ini.get("load_code", ""))
    if not code:
        raise ValueError("Pass company_number (e.g. '100064') or have a company loaded in TallyPrime.")

    src_dir = os.path.join(data_dir, code)
    if not os.path.isdir(src_dir):
        raise FileNotFoundError(f"Company folder not found: {src_dir}")
    meta = _inspect_company_folder(src_dir)
    if not meta["valid_tally_folder"]:
        raise ValueError(f"Folder {src_dir} does not contain Company.900 or Company.1800.")

    safe_name = re.sub(r"[^A-Za-z0-9]+", "_", meta.get("name") or f"company_{code}").strip("_")[:40]
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    target_dir = (backup_dir or "").strip() or BACKUP_DIR
    zip_path = os.path.join(target_dir, f"{code}_{safe_name}_{ts}.zip")

    if dry_run:
        return {
            "dry_run": True,
            "company_number": code,
            "source_dir": src_dir,
            "backup_zip_path": zip_path,
            "company_metadata": meta,
        }

    os.makedirs(target_dir, exist_ok=True)
    files_added = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for root_d, _, filenames in os.walk(src_dir):
            for fname in sorted(filenames):
                full = os.path.join(root_d, fname)
                rel = os.path.relpath(full, os.path.dirname(src_dir))
                zf.write(full, rel)
                files_added += 1

    size_kb = round(os.path.getsize(zip_path) / 1024.0, 2)
    return {
        "backed_up": True,
        "company_number": code,
        "company_name": meta.get("name", ""),
        "backup_zip_path": zip_path,
        "files_archived": files_added,
        "zip_size_kb": size_kb,
        "company_metadata": meta,
    }


def _norm_inv_key(inv_no: str) -> str:
    """Normalize invoice numbers for GSTR-2B matching (uppercase, strip spaces/leading zeros)."""
    s = re.sub(r"\s+", "", (inv_no or "").upper())
    return s.lstrip("0") or s


def _parse_gstr2b_file(gstr2b_path: str) -> list:
    """Parse official GST Portal GSTR-2B JSON or flat CSV into normalized invoice records."""
    if not os.path.isfile(gstr2b_path):
        raise FileNotFoundError(f"GSTR-2B file not found: {gstr2b_path}")
    ext = os.path.splitext(gstr2b_path)[1].lower()
    rows = []

    if ext == ".json":
        with open(gstr2b_path, "r", encoding="utf-8-sig") as f:
            payload = json.load(f)
        docdata = (payload.get("data") or payload).get("docdata") or payload
        for supplier in docdata.get("b2b") or []:
            ctin = (supplier.get("ctin") or "").strip().upper()
            trdnm = (supplier.get("trdnm") or "").strip()
            for inv in supplier.get("inv") or []:
                inum = (inv.get("inum") or "").strip()
                idt = (inv.get("idt") or "").strip()
                igst = cgst = sgst = txval = 0.0
                for item in inv.get("items") or []:
                    txval += float(item.get("txval") or 0.0)
                    igst += float(item.get("igst") or 0.0)
                    cgst += float(item.get("cgst") or 0.0)
                    sgst += float(item.get("sgst") or 0.0)
                if not inv.get("items"):
                    txval = float(inv.get("txval") or 0.0)
                    igst = float(inv.get("igst") or 0.0)
                    cgst = float(inv.get("cgst") or 0.0)
                    sgst = float(inv.get("sgst") or 0.0)
                rows.append({
                    "gstin": ctin,
                    "supplier_name": trdnm,
                    "invoice_no": inum,
                    "date": idt,
                    "taxable": round(txval, 2),
                    "igst": round(igst, 2),
                    "cgst": round(cgst, 2),
                    "sgst": round(sgst, 2),
                    "total_tax": round(igst + cgst + sgst, 2),
                })
        return rows

    # Flat CSV fallback
    with open(gstr2b_path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for r in reader:
            rl = {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
            ctin = (rl.get("gstin") or rl.get("ctin") or rl.get("supplier_gstin") or "").upper()
            inum = rl.get("invoice_no") or rl.get("inum") or rl.get("inv_no") or ""
            if not inum:
                continue
            txval = float(rl.get("taxable") or rl.get("taxable_value") or rl.get("txval") or 0.0)
            igst = float(rl.get("igst") or 0.0)
            cgst = float(rl.get("cgst") or 0.0)
            sgst = float(rl.get("sgst") or 0.0)
            rows.append({
                "gstin": ctin,
                "supplier_name": rl.get("supplier_name") or rl.get("trdnm") or rl.get("party_name") or "",
                "invoice_no": inum,
                "date": rl.get("date") or rl.get("idt") or "",
                "taxable": round(txval, 2),
                "igst": round(igst, 2),
                "cgst": round(cgst, 2),
                "sgst": round(sgst, 2),
                "total_tax": round(igst + cgst + sgst, 2),
            })
    return rows


def tool_reconcile_gstr2b(
    gstr2b_path: str,
    from_date: str,
    to_date: str,
    tolerance: float = 1.0,
    company: str = "",
) -> dict:
    """
    100% local GSTR-2B (JSON or CSV) vs live TallyPrime Purchase Register reconciler.
    Classifies invoices into matched, value_or_tax_mismatch, only_in_gstr2b, and only_in_tally_books.
    """
    fd = norm_date(from_date)
    td = norm_date(to_date)
    tol = abs(float(tolerance or 1.0))
    portal_rows = _parse_gstr2b_file(gstr2b_path)

    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>Pur2B</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES>
      <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      {_sv_company_tag(company)}
      <SVFROMDATE>{fd}</SVFROMDATE>
      <SVTODATE>{td}</SVTODATE>
    </STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="Pur2B">
        <TYPE>Voucher</TYPE>
        <FETCH>MasterID, Date, VoucherTypeName, VoucherNumber, Reference, PartyLedgerName, PartyGSTIN, IsCancelled, IsOptional, AllLedgerEntries.LedgerName, AllLedgerEntries.Amount, LedgerEntries.LedgerName, LedgerEntries.Amount</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    root = parse_xml_safe(tally_post(xml, timeout=30))

    books_rows = []
    for v in root.findall(".//VOUCHER"):
        if (v.findtext("ISCANCELLED") or "").strip().lower() == "yes":
            continue
        if (v.findtext("ISOPTIONAL") or "").strip().lower() == "yes":
            continue
        dt = (v.findtext("DATE") or "").strip()
        if dt < fd or dt > td:
            continue
        vtu = (v.findtext("VOUCHERTYPENAME") or "").strip().upper()
        if "PURCHASE" not in vtu:
            continue
        entries = v.findall("ALLLEDGERENTRIES.LIST") or v.findall("LEDGERENTRIES.LIST")
        tax = {"IGST": 0.0, "CGST": 0.0, "SGST": 0.0}
        for e in entries:
            h = _classify_gst_head(e.findtext("LEDGERNAME") or "")
            if h:
                tax[h] += -float(e.findtext("AMOUNT") or 0.0)
        tot_tax = round(sum(tax.values()), 2)
        if tot_tax < 0.01:
            continue
        inv_no = (v.findtext("REFERENCE") or v.findtext("VOUCHERNUMBER") or "").strip()
        books_rows.append({
            "master_id": (v.findtext("MASTERID") or "").strip(),
            "date": dt,
            "party_name": (v.findtext("PARTYLEDGERNAME") or "").strip(),
            "gstin": (v.findtext("PARTYGSTIN") or "").strip().upper(),
            "invoice_no": inv_no,
            "igst": round(tax["IGST"], 2),
            "cgst": round(tax["CGST"], 2),
            "sgst": round(tax["SGST"], 2),
            "total_tax": tot_tax,
        })

    # Index books by (gstin, norm_inv) and fallback by norm_inv
    books_by_pair = {}
    books_by_inv = {}
    for idx, b in enumerate(books_rows):
        k_inv = _norm_inv_key(b["invoice_no"])
        if b["gstin"]:
            books_by_pair.setdefault((b["gstin"], k_inv), []).append(idx)
        books_by_inv.setdefault(k_inv, []).append(idx)

    matched_book_idxs = set()
    matched = []
    mismatched = []
    only_in_2b = []

    for p in portal_rows:
        k_inv = _norm_inv_key(p["invoice_no"])
        cand_idxs = [i for i in books_by_pair.get((p["gstin"], k_inv), []) if i not in matched_book_idxs]
        match_mode = "gstin+invoice"
        if not cand_idxs:
            cand_idxs = [i for i in books_by_inv.get(k_inv, []) if i not in matched_book_idxs]
            match_mode = "invoice_only"

        if not cand_idxs:
            only_in_2b.append(p)
            continue

        b_idx = cand_idxs[0]
        matched_book_idxs.add(b_idx)
        b = books_rows[b_idx]
        diff_tax = round(b["total_tax"] - p["total_tax"], 2)
        if abs(diff_tax) <= tol and match_mode == "gstin+invoice":
            matched.append({"portal": p, "books": b, "tax_diff": diff_tax})
        else:
            mismatched.append({
                "match_mode": match_mode,
                "portal": p,
                "books": b,
                "tax_diff": diff_tax,
                "note": (
                    "Matched by invoice number only (PartyGSTIN missing/different in Tally)."
                    if match_mode == "invoice_only"
                    else f"Tax difference of {diff_tax:.2f} exceeds tolerance {tol:.2f}."
                ),
            })

    only_in_books = [b for idx, b in enumerate(books_rows) if idx not in matched_book_idxs]

    portal_itc = round(sum(p["total_tax"] for p in portal_rows), 2)
    books_itc = round(sum(b["total_tax"] for b in books_rows), 2)
    itc_at_risk = round(sum(b["total_tax"] for b in only_in_books), 2)

    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "from_date": fd,
        "to_date": td,
        "tolerance": tol,
        "summary": {
            "portal_2b_count": len(portal_rows),
            "tally_books_count": len(books_rows),
            "matched_count": len(matched),
            "mismatch_count": len(mismatched),
            "only_in_gstr2b_count": len(only_in_2b),
            "only_in_tally_books_count": len(only_in_books),
            "portal_2b_total_itc": portal_itc,
            "tally_books_total_itc": books_itc,
            "itc_at_risk_only_in_books": itc_at_risk,
        },
        "matched": matched,
        "value_or_tax_mismatch": mismatched,
        "only_in_gstr2b": only_in_2b,
        "only_in_tally_books": only_in_books,
    }


def tool_get_outstanding_bills(
    bill_type: str = "Receivables",
    party_search: str = "",
    as_of_date: str = "",
    company: str = "",
) -> dict:
    """
    Fetch live bill-wise outstanding Receivables or Payables from TallyPrime
    with 0-30 / 31-60 / 61-90 / 90+ days ageing buckets.
    """
    bt = (bill_type or "Receivables").strip().title()
    if bt not in ("Receivables", "Payables"):
        raise ValueError("bill_type must be 'Receivables' or 'Payables'.")

    as_of = norm_date(as_of_date) if as_of_date else datetime.date.today().strftime("%Y%m%d")
    as_of_dt = datetime.date(int(as_of[:4]), int(as_of[4:6]), int(as_of[6:8]))
    coll_type = "BillsReceivable" if bt == "Receivables" else "BillsPayable"

    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>OutBills</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>{_sv_company_tag(company)}<SVTODATE>{as_of}</SVTODATE></STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="OutBills">
        <TYPE>Bill</TYPE>
        <FILTERS>{coll_type}</FILTERS>
        <FETCH>Name, Parent, BillDate, BillCreditPeriod, ClosingBalance, OpeningBalance</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    root = parse_xml_safe(tally_post(xml, timeout=25))
    q = (party_search or "").strip().lower()
    buckets = {"0_30": 0.0, "31_60": 0.0, "61_90": 0.0, "90_plus": 0.0}
    bills = []

    for b in root.findall(".//BILL"):
        bname = (b.attrib.get("NAME") or (b.findtext("NAME") or "")).strip()
        party = (b.findtext("PARENT") or "").strip()
        if q and q not in party.lower():
            continue
        cl_raw = (b.findtext("CLOSINGBALANCE") or "0").strip()
        try:
            cl_val = float(cl_raw)
        except ValueError:
            cl_val = 0.0
        if abs(cl_val) < 0.01:
            continue
        # Receivables are Dr (negative in Tally), Payables are Cr (positive in Tally)
        if bt == "Receivables" and cl_val > 0:
            continue
        if bt == "Payables" and cl_val < 0:
            continue

        amt = round(abs(cl_val), 2)
        bdate_str = (b.findtext("BILLDATE") or "").strip()
        age_days = 0
        if re.fullmatch(r"\d{8}", bdate_str):
            bdt = datetime.date(int(bdate_str[:4]), int(bdate_str[4:6]), int(bdate_str[6:8]))
            age_days = max(0, (as_of_dt - bdt).days)

        if age_days <= 30:
            bucket = "0_30"
        elif age_days <= 60:
            bucket = "31_60"
        elif age_days <= 90:
            bucket = "61_90"
        else:
            bucket = "90_plus"
        buckets[bucket] = round(buckets[bucket] + amt, 2)

        bills.append({
            "party": party,
            "bill_ref": bname,
            "bill_date": bdate_str,
            "age_days": age_days,
            "ageing_bucket": bucket,
            "pending_amount": amt,
        })

    bills.sort(key=lambda x: (-x["age_days"], -x["pending_amount"]))
    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "bill_type": bt,
        "as_of_date": as_of,
        "bill_count": len(bills),
        "total_pending": round(sum(b["pending_amount"] for b in bills), 2),
        "ageing_buckets": buckets,
        "bills": bills,
    }


def tool_get_ledger_statement(
    ledger_name: str,
    from_date: str,
    to_date: str,
    company: str = "",
) -> dict:
    """
    Fetch date-range ledger statement for any party/expense/bank ledger with
    Opening Balance, chronological Dr/Cr rows, running balance, and Closing Balance.
    """
    lname = (ledger_name or "").strip()
    if not lname:
        raise ValueError("'ledger_name' is required.")
    fd = norm_date(from_date)
    td = norm_date(to_date)

    # 1. Opening & Closing balance from ledger master
    led_res = tool_list_ledgers(search=lname, company=company)
    op_bal = 0.0
    cl_bal = 0.0
    exact_name = lname
    for l in led_res["ledgers"]:
        if l["name"].strip().lower() == lname.lower():
            op_bal = float(l["opening_balance"])
            cl_bal = float(l["closing_balance"])
            exact_name = l["name"]
            break

    # 2. Vouchers touching this ledger in date range
    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>LedStmt</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES>
      <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      {_sv_company_tag(company)}
      <SVFROMDATE>{fd}</SVFROMDATE>
      <SVTODATE>{td}</SVTODATE>
    </STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="LedStmt">
        <TYPE>Voucher</TYPE>
        <FETCH>MasterID, Date, VoucherTypeName, VoucherNumber, IsCancelled, Narration, AllLedgerEntries.LedgerName, AllLedgerEntries.Amount, LedgerEntries.LedgerName, LedgerEntries.Amount</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    root = parse_xml_safe(tally_post(xml, timeout=25))
    target_l = exact_name.lower()
    txns = []
    for v in root.findall(".//VOUCHER"):
        if (v.findtext("ISCANCELLED") or "").strip().lower() == "yes":
            continue
        dt = (v.findtext("DATE") or "").strip()
        if dt < fd or dt > td:
            continue
        ents = [
            ((e.findtext("LEDGERNAME") or "").strip(), float(e.findtext("AMOUNT") or 0.0))
            for e in (v.findall("ALLLEDGERENTRIES.LIST") or v.findall("LEDGERENTRIES.LIST"))
        ]
        hits = [amt for n, amt in ents if n.lower() == target_l]
        if not hits:
            continue
        net = round(sum(hits), 2)
        others = [n for n, _ in ents if n.lower() != target_l]
        txns.append({
            "master_id": (v.findtext("MASTERID") or "").strip(),
            "date": dt,
            "voucher_type": (v.findtext("VOUCHERTYPENAME") or "").strip(),
            "voucher_number": (v.findtext("VOUCHERNUMBER") or "").strip(),
            "particulars": others[0] if len(others) == 1 else ", ".join(others[:3]),
            "debit": round(abs(net), 2) if net < 0 else 0.0,
            "credit": round(net, 2) if net > 0 else 0.0,
            "signed_amount": net,
            "narration": (v.findtext("NARRATION") or "").strip(),
        })

    txns.sort(key=lambda x: (x["date"], x["master_id"]))
    running = op_bal
    total_dr = 0.0
    total_cr = 0.0
    for t in txns:
        running = round(running + t["signed_amount"], 2)
        total_dr += t["debit"]
        total_cr += t["credit"]
        t["running_balance"] = round(abs(running), 2)
        t["running_drcr"] = "Dr" if running < 0 else ("Cr" if running > 0 else "Nil")
        del t["signed_amount"]

    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "ledger": exact_name,
        "from_date": fd,
        "to_date": td,
        "opening_balance": round(abs(op_bal), 2),
        "opening_drcr": "Dr" if op_bal < 0 else ("Cr" if op_bal > 0 else "Nil"),
        "period_total_debit": round(total_dr, 2),
        "period_total_credit": round(total_cr, 2),
        "closing_balance": round(abs(cl_bal), 2),
        "closing_drcr": "Dr" if cl_bal < 0 else ("Cr" if cl_bal > 0 else "Nil"),
        "transaction_count": len(txns),
        "transactions": txns,
    }


def tool_get_financial_summary(company: str = "") -> dict:
    """
    Fetch live Trial Balance totals, Trading/P&L summary, and Balance Sheet
    key heads (Cash/Bank, Debtors, Creditors, Duties & Taxes, Capital) from TallyPrime.
    """
    all_led = tool_list_ledgers(include_zero=False, company=company)["ledgers"]
    tb_dr = 0.0
    tb_cr = 0.0
    by_group = defaultdict(float)

    for l in all_led:
        cb = float(l["closing_balance"])
        if cb < 0:
            tb_dr += abs(cb)
        elif cb > 0:
            tb_cr += cb
        grp = (l.get("group") or "Unclassified").strip()
        by_group[grp] += cb

    def _grp_sum(keywords: tuple, exclude: tuple = ()) -> float:
        tot = 0.0
        for g, val in by_group.items():
            gl = g.lower()
            if exclude and any(e in gl for e in exclude):
                continue
            if any(k in gl for k in keywords):
                tot += val
        return round(tot, 2)

    sales_cr = round(max(0.0, _grp_sum(("sales accounts", "direct incomes"), exclude=("indirect",))), 2)
    indirect_inc_cr = round(max(0.0, _grp_sum(("indirect incomes",))), 2)
    purchases_dr = round(abs(min(0.0, _grp_sum(("purchase accounts", "direct expenses"), exclude=("indirect",)))), 2)
    indirect_exp_dr = round(abs(min(0.0, _grp_sum(("indirect expenses",)))), 2)
    gross_profit = round(sales_cr - purchases_dr, 2)
    net_profit = round(gross_profit + indirect_inc_cr - indirect_exp_dr, 2)

    cash_bank = _grp_sum(("bank accounts", "cash-in-hand", "bank od"))
    debtors = _grp_sum(("sundry debtors",))
    creditors = _grp_sum(("sundry creditors",))
    duties = _grp_sum(("duties & taxes",))
    capital = _grp_sum(("capital account", "reserves & surplus"))

    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "active_ledger_count": len(all_led),
        "trial_balance": {
            "total_debit": round(tb_dr, 2),
            "total_credit": round(tb_cr, 2),
            "difference": round(tb_dr - tb_cr, 2),
        },
        "profit_and_loss_summary": {
            "sales_and_direct_income": sales_cr,
            "purchases_and_direct_expenses": purchases_dr,
            "gross_profit": gross_profit,
            "indirect_incomes": indirect_inc_cr,
            "indirect_expenses": indirect_exp_dr,
            "estimated_net_profit": net_profit,
        },
        "balance_sheet_snapshot": {
            "cash_and_bank": {"amount": round(abs(cash_bank), 2), "drcr": "Dr" if cash_bank < 0 else "Cr"},
            "sundry_debtors": {"amount": round(abs(debtors), 2), "drcr": "Dr" if debtors < 0 else "Cr"},
            "sundry_creditors": {"amount": round(abs(creditors), 2), "drcr": "Dr" if creditors < 0 else "Cr"},
            "duties_and_taxes": {"amount": round(abs(duties), 2), "drcr": "Dr (ITC)" if duties < 0 else "Cr (Payable)"},
            "capital_and_reserves": {"amount": round(abs(capital), 2), "drcr": "Dr" if capital < 0 else "Cr"},
        },
        "group_balances": {k: round(v, 2) for k, v in sorted(by_group.items())},
    }


def tool_batch_fix_uncertain_vouchers(
    fixes: list,
    dry_run: bool = False,
    company: str = "",
) -> dict:
    """
    Safely fix up to 10 Uncertain/Excluded vouchers in one batch using
    tally_fix_voucher_for_gst_return. Skips IRN/E-Way-Bill locked vouchers
    without aborting the rest of the batch.
    """
    if not isinstance(fixes, list) or not fixes:
        raise ValueError("'fixes' must be a non-empty list of fix dicts (max 10 per batch).")
    if len(fixes) > 10:
        raise ValueError(
            f"Batch size {len(fixes)} exceeds safety limit of 10 vouchers per batch. Split into smaller batches."
        )

    results = []
    succeeded = 0
    blocked_or_failed = 0
    for item in fixes:
        kw = dict(item)
        kw["dry_run"] = dry_run
        if company and not kw.get("company"):
            kw["company"] = company
        try:
            r = tool_fix_voucher_for_gst_return(**kw)
            results.append({"status": "ok", "master_id": str(kw.get("master_id", "")), "detail": r})
            succeeded += 1
        except Exception as e:
            results.append({"status": "skipped_or_error", "master_id": str(kw.get("master_id", "")), "error": str(e)})
            blocked_or_failed += 1

    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "dry_run": dry_run,
        "total_requested": len(fixes),
        "succeeded": succeeded,
        "skipped_or_failed": blocked_or_failed,
        "results": results,
    }


# ---------------------------------------------------------------------------
# MCP Tool Registry (JSON-RPC 2.0 over Stdio)
# ---------------------------------------------------------------------------

TOOLS_SCHEMA = [
    {
        "name": "tally_check_connection",
        "description": "Check live TallyPrime connection on localhost:9000 and return active company, FY dates, and ledger count. 100% local.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "tally_list_data_companies",
        "description": "List all Tally company folders on disk (with offline Company.900/.1800 name, GUID, format, and size metadata), default startup company, and currently loaded companies in TallyPrime.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "tally_select_company",
        "description": "Select the target Tally company for MCP operations and optionally set it as TallyPrime's default auto-load company in tally.ini.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "company_name": {"type": "string", "description": "Exact company name (e.g. PADMANABH TRADERS)"},
                "company_number": {"type": "string", "description": "Numeric company folder code (e.g. 100064)"},
                "set_as_default_startup": {"type": "boolean", "default": False},
            },
            "required": [],
        },
    },
    {
        "name": "tally_launch",
        "description": "Launch TallyPrime if not already running (optionally configuring tally.ini Load= company_number first) and wait for port 9000.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "company_number": {"type": "string"},
                "wait_seconds": {"type": "integer", "default": 15},
            },
            "required": [],
        },
    },
    {
        "name": "tally_get_company_details",
        "description": "Read full live company profile (address, state, FY dates, contact info) and F11 feature flags (Accounts, Inventory, Bill-wise, GST, etc.) for a loaded TallyPrime company.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "company": {"type": "string", "description": "Optional target company name (defaults to active/selected company)"},
            },
            "required": [],
        },
    },
    {
        "name": "tally_create_company",
        "description": "Create a new company in TallyPrime (mode='ui' via zero-dependency Windows UI automation Alt+K -> C + live port 9000 verification + XML F11/GST setup; or mode='clone' for headless template folder cloning). Supports dry_run=True to preview steps & XML.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "New Company Name (required)"},
                "mailing_name": {"type": "string", "description": "Optional mailing/print name (defaults to name)"},
                "address_lines": {"type": "array", "items": {"type": "string"}, "description": "Optional address lines"},
                "state": {"type": "string", "default": "Rajasthan", "description": "Indian State name (auto-derived if gstin is provided)"},
                "country": {"type": "string", "default": "India"},
                "pincode": {"type": "string"},
                "telephone": {"type": "string"},
                "mobile": {"type": "string"},
                "fax": {"type": "string"},
                "email": {"type": "string"},
                "website": {"type": "string"},
                "financial_year_from": {"type": "string", "description": "YYYY-MM-DD or YYYYMMDD (defaults to current Indian FY April 1)"},
                "books_from": {"type": "string", "description": "YYYY-MM-DD or YYYYMMDD (defaults to financial_year_from)"},
                "enable_gst": {"type": "boolean", "default": False},
                "gstin": {"type": "string", "description": "Optional 15-character Indian GSTIN (validated via Modulo-36)"},
                "gst_reg_type": {"type": "string", "default": "Regular"},
                "maintain_accounts": {"type": "boolean", "default": True},
                "enable_bill_wise": {"type": "boolean", "default": True},
                "enable_inventory": {"type": "boolean", "default": True},
                "integrate_accounts_inventory": {"type": "boolean", "default": True},
                "enable_cost_centres": {"type": "boolean", "default": False},
                "enable_multi_godown": {"type": "boolean", "default": False},
                "mode": {"type": "string", "enum": ["ui", "clone", "import_zip"], "default": "ui"},
                "template_company_number": {"type": "string", "description": "Required for mode='clone': numeric folder code of blank template company"},
                "zip_path": {"type": "string", "description": "Required for mode='import_zip': path to Tally company .zip archive (e.g. TallyPrime_Demo.zip)"},
                "allow_non_empty_template": {"type": "boolean", "default": False, "description": "Set True to allow cloning a template folder that already contains transactions"},
                "select_after_create": {"type": "boolean", "default": True},
                "set_as_default_startup": {"type": "boolean", "default": False},
                "wait_seconds": {"type": "integer", "default": 15},
                "key_delay_ms": {"type": "integer", "default": 180},
                "dry_run": {"type": "boolean", "default": False},
            },
            "required": ["name"],
        },
    },
    {
        "name": "tally_configure_company_features",
        "description": "Configure an existing TallyPrime company's profile and F11 Features (Accounts, Inventory, Bill-wise, Cost Centres, Multi-Godown, Invoicing, Zero-Valued, Multi-Currency, GST & GSTIN) 100% over XML HTTP.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "company": {"type": "string", "description": "Target company name (defaults to active/selected company)"},
                "mailing_name": {"type": "string"},
                "address_lines": {"type": "array", "items": {"type": "string"}},
                "state": {"type": "string", "description": "Indian state name (must match GSTIN first 2 digits if GSTIN provided)"}, "country": {"type": "string", "default": "India"}, "gst_duty_head": {"type": "string", "enum": ["CGST", "SGST/UTGST", "IGST"], "description": "For Duties & Taxes GST ledgers"},
                "country": {"type": "string"},
                "pincode": {"type": "string"},
                "telephone": {"type": "string"},
                "mobile": {"type": "string"},
                "email": {"type": "string"},
                "website": {"type": "string"},
                "maintain_accounts": {"type": "boolean"},
                "enable_bill_wise": {"type": "boolean"},
                "enable_cost_centres": {"type": "boolean"},
                "enable_inventory": {"type": "boolean"},
                "integrate_accounts_inventory": {"type": "boolean"},
                "enable_multi_godown": {"type": "boolean"},
                "enable_invoicing": {"type": "boolean"},
                "enable_zero_valued": {"type": "boolean"},
                "enable_multi_currency": {"type": "boolean"},
                "enable_gst": {"type": "boolean"},
                "gstin": {"type": "string"},
                "gst_reg_type": {"type": "string", "default": "Regular"},
                "gst_applicable_from": {"type": "string"},
                "dry_run": {"type": "boolean", "default": False},
            },
            "required": [],
        },
    },
    {
        "name": "tally_validate_gstin",
        "description": "Offline Modulo-36 Indian GSTIN checksum validator; also extracts PAN and State Name. Zero API calls.",
        "inputSchema": {
            "type": "object",
            "properties": {"gstin": {"type": "string", "description": "15-character Indian GSTIN"}},
            "required": ["gstin"],
        },
    },
    {
        "name": "tally_list_ledgers",
        "description": "List ledgers in TallyPrime with Opening/Closing balances and GSTINs. Uses fast server-side CHILDOF group filtering.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "group": {"type": "string", "description": "Optional group filter (e.g. Bank Accounts, Duties & Taxes, Sundry Debtors)"},
                "search": {"type": "string", "description": "Optional substring filter on ledger name"},
                "include_zero": {"type": "boolean", "default": True},
                "company": {"type": "string", "description": "Optional target company name override"},
            },
            "required": [],
        },
    },
    {
        "name": "tally_get_stock_items",
        "description": "Fetch live StockItem BASEUNITS and closing quantities; flags 'Not Applicable' units so inventory vouchers never have MissingQty.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "search": {"type": "string", "description": "Optional substring filter on stock item name"},
                "company": {"type": "string", "description": "Optional target company name override"},
            },
            "required": [],
        },
    },
    {
        "name": "tally_get_voucher_summary",
        "description": "Get active and cancelled voucher counts grouped by voucher type in TallyPrime.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "company": {"type": "string"},
                "from_date": {"type": "string"},
                "to_date": {"type": "string"},
            },
            "required": [],
        },
    },
    {
        "name": "tally_get_bank_statement",
        "description": "Fetch live closing balance of a bank ledger and all non-cancelled vouchers touching it in a date range (for duplicate detection & ₹0.00 reconciliation).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bank_ledger": {"type": "string", "description": "Exact bank ledger name (e.g. ICICI BANK)"},
                "from_date": {"type": "string", "description": "YYYY-MM-DD or YYYYMMDD"},
                "to_date": {"type": "string", "description": "YYYY-MM-DD or YYYYMMDD"},
                "company": {"type": "string"},
            },
            "required": ["bank_ledger", "from_date", "to_date"],
        },
    },
    {
        "name": "tally_get_gst_summary",
        "description": "Run a live month-by-month GST Input vs Output audit across Duties & Taxes and vouchers in TallyPrime.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_date": {"type": "string", "default": "20260401"},
                "to_date": {"type": "string", "default": "20261130"},
                "company": {"type": "string"},
            },
            "required": [],
        },
    },
    {
        "name": "tally_create_or_update_ledger",
        "description": "Safely create, alter, or rename a TallyPrime ledger with TallyPrime 7.x LEDMAILINGDETAILS, GSTIN validation, and crash-proof XML.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "group": {"type": "string", "default": "Sundry Creditors"},
                "action": {"type": "string", "enum": ["Create", "Alter"], "default": "Create"},
                "new_name": {"type": "string", "description": "Optional new name to rename an existing ledger"},
                "mailing_name": {"type": "string", "description": "Optional print/mailing name if different from ledger name"},
                "gstin": {"type": "string"},
                "pan": {"type": "string"},
                "address_lines": {"type": "array", "items": {"type": "string"}},
                "state": {"type": "string"},
                "pincode": {"type": "string"},
                "mobile": {"type": "string"},
                "email": {"type": "string"},
                "opening_balance": {"type": "number"},
                "opening_drcr": {"type": "string", "enum": ["Cr", "Dr"], "default": "Cr"},
                "bill_wise": {"type": "boolean", "default": True},
                "gst_applicable": {"type": "string"},
                "gst_reg_type": {"type": "string", "description": "e.g. Regular or Unregistered/Consumer"},
                "applicable_from": {"type": "string", "default": "20250401"},
                "company": {"type": "string"},
            },
            "required": ["name", "group"],
        },
    },
    {
        "name": "tally_post_purchase_voucher",
        "description": "Post a Purchase voucher (GST or Non-GST) into TallyPrime in Accounting Voucher mode.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string"},
                "party_name": {"type": "string"},
                "invoice_no": {"type": "string"},
                "taxable_amount": {"type": "number"},
                "purchase_ledger": {"type": "string", "default": "Purchases (Manual Register)"},
                "cgst_amount": {"type": "number", "default": 0},
                "sgst_amount": {"type": "number", "default": 0},
                "igst_amount": {"type": "number", "default": 0},
                "round_off": {"type": "number", "default": 0},
                "cgst_ledger": {"type": "string", "default": "Input CGST"},
                "sgst_ledger": {"type": "string", "default": "Input SGST"},
                "igst_ledger": {"type": "string", "default": "Input IGST"},
                "round_off_ledger": {"type": "string", "default": "Round Off"},
                "narration": {"type": "string"},
                "invoice_date": {"type": "string", "description": "Supplier invoice date YYYY-MM-DD (emits REFERENCEDATE for GSTR-2B)"},
                "party_gstin": {"type": "string", "description": "Supplier 15-char GSTIN (validated; auto-fills state/Regular)"},
                "state": {"type": "string", "description": "Supplier state (must match party_gstin if given)"},
                "place_of_supply": {"type": "string", "description": "GST Place of Supply state"},
                "country": {"type": "string", "default": "India"},
                "gst_reg_type": {"type": "string", "enum": ["Regular", "Composition", "Unregistered/Consumer"]},
                "company": {"type": "string"},
            },
            "required": ["date", "party_name", "invoice_no", "taxable_amount"],
        },
    },
    {
        "name": "tally_post_sales_voucher",
        "description": "Post a Sales Invoice in Invoice Voucher View with automatic 70:30 solar composite GST split (or custom items), live BASEUNITS check, serial numbers, Buyer+Consignee address, and live MissingQty==0 verification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string"},
                "party_name": {"type": "string"},
                "voucher_number": {"type": "string"},
                "mailing_name": {"type": "string"},
                "address_lines": {"type": "array", "items": {"type": "string"}},
                "state": {"type": "string", "default": "Rajasthan"},
                "pincode": {"type": "string"},
                "gst_reg_type": {"type": "string", "default": "Unregistered/Consumer"},
                "terms": {"type": "string", "default": "responsible for 5-year solar service & warranty support"},
                "narration": {"type": "string"},
                "composite_70_30": {"type": "boolean", "default": False},
                "grand_total": {"type": "number", "default": 0},
                "solar_item": {"type": "string", "description": "e.g. 6 KW ON GRID SOLAR SYSTEM"},
                "install_item": {"type": "string", "default": "Solar Items With Installation &Commissioning"},
                "serial_numbers": {"type": "array", "items": {"type": "string"}},
                "items": {"type": "array", "items": {"type": "object"}},
                "tax_entries": {"type": "array", "items": {"type": "object"}},
                "round_off": {"type": "number", "default": 0},
                "company": {"type": "string"},
            },
            "required": ["date", "party_name"],
        },
    },
    {
        "name": "tally_post_payment_receipt",
        "description": "Post a Payment, Receipt, or Journal voucher into TallyPrime with built-in duplicate guard.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string"},
                "party_name": {"type": "string"},
                "amount": {"type": "number"},
                "voucher_type": {"type": "string", "enum": ["Payment", "Receipt", "Journal"], "default": "Payment"},
                "contra_ledger": {"type": "string", "default": "Bank Account"},
                "narration": {"type": "string"},
                "bill_ref": {"type": "string"},
                "check_duplicate": {"type": "boolean", "default": True},
                "company": {"type": "string"},
            },
            "required": ["date", "party_name", "amount"],
        },
    },
    {
        "name": "tally_alter_or_cancel_voucher",
        "description": "Safely Cancel, Delete, or ReassignParty (e.g. Suspense -> Customer) on a voucher by Master ID + Date, with IRN/E-Way-Bill safety lock and live read-back verification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["Cancel", "Delete", "ReassignParty"]},
                "master_id": {"type": "string"},
                "date": {"type": "string"},
                "voucher_type": {"type": "string"},
                "new_party_name": {"type": "string"},
                "new_narration": {"type": "string"},
                "company": {"type": "string"},
            },
            "required": ["action", "master_id", "date"],
        },
    },
    {
        "name": "tally_import_csv_purchases",
        "description": "Bulk-import purchase bills from a local CSV file in safe batches of 20. 100% local, zero API calls.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "csv_path": {"type": "string"},
                "batch_size": {"type": "integer", "default": 20},
                "dry_run": {"type": "boolean", "default": False},
                "company": {"type": "string"},
            },
            "required": ["csv_path"],
        },
    },
    {
        "name": "tally_post_journal_voucher",
        "description": "Post a balanced multi-line Journal Voucher (standard accounting or GST Statutory Adjustment like ITC Reversal, ITC Set-off, Increase/Decrease Tax Liability). Enforces Dr == Cr balance and supports dry_run=True.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string", "description": "YYYY-MM-DD or YYYYMMDD"},
                "entries": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "ledger": {"type": "string"},
                            "amount": {"type": "number"},
                            "drcr": {"type": "string", "enum": ["Dr", "Cr"]},
                            "bill_ref": {"type": "string"},
                            "cost_centre": {"type": "string"},
                        },
                        "required": ["ledger", "amount", "drcr"],
                    },
                },
                "narration": {"type": "string"},
                "voucher_number": {"type": "string"},
                "gst_adjustment_type": {
                    "type": "string",
                    "enum": ["", "None", "ITC Set-off", "Reversal of Input Tax Credit", "Increase of Tax Liability", "Decrease of Tax Liability", "Increase of Input Tax Credit", "Increase of Tax Liability & Input Tax Credit", "Refund"],
                },
                "gst_nature_of_return": {"type": "string", "description": "Optional e.g. GSTR-3B"},
                "dry_run": {"type": "boolean", "default": False},
                "company": {"type": "string"},
            },
            "required": ["date", "entries"],
        },
    },
    {
        "name": "tally_post_contra_voucher",
        "description": "Post a Contra voucher (Cash <-> Bank or Bank <-> Bank transfer) with built-in duplicate guard and dry_run=True.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string"},
                "from_ledger": {"type": "string", "description": "Source Cash/Bank ledger (Credited)"},
                "to_ledger": {"type": "string", "description": "Destination Cash/Bank ledger (Debited)"},
                "amount": {"type": "number"},
                "narration": {"type": "string"},
                "check_duplicate": {"type": "boolean", "default": True},
                "dry_run": {"type": "boolean", "default": False},
                "company": {"type": "string"},
            },
            "required": ["date", "from_ledger", "to_ledger", "amount"],
        },
    },
    {
        "name": "tally_post_credit_debit_note",
        "description": "Post a GST Credit Note (Sales Return) or Debit Note (Purchase Return) with Original Invoice No/Date, GST Reason, and validated Party GSTIN / Place of Supply.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "voucher_type": {"type": "string", "enum": ["Credit Note", "Debit Note"]},
                "date": {"type": "string"},
                "party_name": {"type": "string"},
                "note_number": {"type": "string"},
                "taxable_amount": {"type": "number"},
                "account_ledger": {"type": "string"},
                "cgst_amount": {"type": "number", "default": 0},
                "sgst_amount": {"type": "number", "default": 0},
                "igst_amount": {"type": "number", "default": 0},
                "round_off": {"type": "number", "default": 0},
                "cgst_ledger": {"type": "string"},
                "sgst_ledger": {"type": "string"},
                "igst_ledger": {"type": "string"},
                "round_off_ledger": {"type": "string", "default": "Round Off"},
                "original_invoice_no": {"type": "string"},
                "original_invoice_date": {"type": "string"},
                "reason": {"type": "string", "default": "01-Sales Return"},
                "party_gstin": {"type": "string"},
                "state": {"type": "string", "default": "Rajasthan"},
                "place_of_supply": {"type": "string"},
                "gst_reg_type": {"type": "string"},
                "narration": {"type": "string"},
                "dry_run": {"type": "boolean", "default": False},
                "company": {"type": "string"},
            },
            "required": ["voucher_type", "date", "party_name", "note_number", "taxable_amount"],
        },
    },
    {
        "name": "tally_create_or_update_stock_item",
        "description": "Create or alter a TallyPrime 3.x-7.x StockItem with valid BASEUNITS (auto-creates Unit if missing), HSNDETAILS.LIST, and GSTDETAILS.LIST (CGST/SGST/IGST rates).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "base_unit": {"type": "string", "default": "NOS"},
                "group": {"type": "string"},
                "action": {"type": "string", "enum": ["Create", "Alter"], "default": "Create"},
                "hsn_code": {"type": "string"},
                "hsn_description": {"type": "string"},
                "gst_rate": {"type": "number", "description": "Total IGST rate e.g. 18 or 5 (auto-splits CGST/SGST)"},
                "gst_source": {"type": "string", "enum": ["gst_classification", "stock_group", "specify_here"], "description": "Prefer gst_classification or stock_group for 1-click bulk rate updates"},
                "gst_classification": {"type": "string", "description": "GST Classification name when gst_source=gst_classification"},
                "type_of_supply": {"type": "string", "enum": ["Goods", "Services"], "default": "Goods"},
                "uqc": {"type": "string", "description": "Optional explicit GST UQC e.g. NOS-NUMBERS (auto-mapped from base_unit if omitted)"},
                "taxability": {"type": "string", "enum": ["Taxable", "Exempt", "Nil Rated", "Non-GST"], "default": "Taxable"},
                "gst_applicable": {"type": "string", "default": "Applicable"},
                "applicable_from": {"type": "string"},
                "create_unit_if_missing": {"type": "boolean", "default": True},
                "dry_run": {"type": "boolean", "default": False},
                "company": {"type": "string"},
            },
            "required": ["name", "base_unit"],
        },
    },
    {
        "name": "tally_audit_gstr1_vs_3b",
        "description": "Audit GSTR-1 vs GSTR-3B output/ITC variance and scan all Uncertain/Excluded vouchers in TallyPrime with exact root causes (invalid GSTIN, missing Place of Supply/State, intra vs inter-state tax mismatch) and ready-to-run fix parameters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_date": {"type": "string", "description": "YYYY-MM-DD or YYYYMMDD"},
                "to_date": {"type": "string", "description": "YYYY-MM-DD or YYYYMMDD"},
                "home_state": {"type": "string", "description": "Optional company home state (auto-fetched from Tally if omitted)"},
                "company": {"type": "string"},
            },
            "required": ["from_date", "to_date"],
        },
    },
    {
        "name": "tally_fix_voucher_for_gst_return",
        "description": "Safely alter an Uncertain/Excluded voucher by Master ID + Date to move it into 'Included in Return' (GSTR-1 / GSTR-3B), preserving all inventory/descriptions, enforcing IRN/EWB lock, and verifying VchGSTStatusIsIncluded via live read-back.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "master_id": {"type": "string"},
                "date": {"type": "string"},
                "party_gstin": {"type": "string"},
                "state": {"type": "string"},
                "place_of_supply": {"type": "string"},
                "gst_reg_type": {"type": "string"},
                "country": {"type": "string", "default": "India"},
                "gst_nature_of_transaction": {"type": "string"},
                "vch_status_tax_adjustment": {"type": "string", "default": "Default"},
                "is_gst_overridden": {"type": "boolean"},
                "fix_round_off_sign": {"type": "boolean", "default": True},
                "sync_party_ledger": {"type": "boolean", "default": False},
                "party_ledger_group": {"type": "string", "default": "Sundry Debtors"},
                "dry_run": {"type": "boolean", "default": False},
                "company": {"type": "string"},
            },
            "required": ["master_id", "date"],
        },
    },
    {
        "name": "tally_compute_gst_setoff",
        "description": "Compute Indian GST Section 49 / Rule 88A ITC set-off (IGST first, then CGST/SGST without cross-utilization), calculate Net Cash Payable (PMT-06) & Closing ITC, and optionally auto-post the month-end Set-Off Journal to TallyPrime.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_igst": {"type": "number"},
                "output_cgst": {"type": "number"},
                "output_sgst": {"type": "number"},
                "input_igst": {"type": "number"},
                "input_cgst": {"type": "number"},
                "input_sgst": {"type": "number"},
                "from_date": {"type": "string"},
                "to_date": {"type": "string"},
                "journal_date": {"type": "string"},
                "output_igst_ledger": {"type": "string", "default": "Output IGST"},
                "output_cgst_ledger": {"type": "string", "default": "Output CGST"},
                "output_sgst_ledger": {"type": "string", "default": "Output SGST"},
                "input_igst_ledger": {"type": "string", "default": "Input IGST"},
                "input_cgst_ledger": {"type": "string", "default": "Input CGST"},
                "input_sgst_ledger": {"type": "string", "default": "Input SGST"},
                "post_journal": {"type": "boolean", "default": False},
                "dry_run": {"type": "boolean", "default": False},
                "company": {"type": "string"},
            },
            "required": [],
        },
    },
    {
        "name": "tally_backup_company",
        "description": "Create a cold timestamped .zip backup of a TallyPrime company data folder into backups/ before bulk edits or month-end GST filing.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "company_number": {"type": "string", "description": "Optional numeric company folder code (auto-detected if omitted)"},
                "backup_dir": {"type": "string", "description": "Optional target directory (defaults to plugin backups/)"},
                "dry_run": {"type": "boolean", "default": False},
            },
            "required": [],
        },
    },
    {
        "name": "tally_reconcile_gstr2b",
        "description": "100% local GSTR-2B (official GST Portal JSON or CSV) vs live TallyPrime Purchase Register reconciler: flags Matched, Value/Tax Mismatch, Only in 2B, and Only in Books (ITC risk).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "gstr2b_path": {"type": "string", "description": "Path to GSTR-2B .json or .csv file"},
                "from_date": {"type": "string", "description": "YYYY-MM-DD or YYYYMMDD"},
                "to_date": {"type": "string", "description": "YYYY-MM-DD or YYYYMMDD"},
                "tolerance": {"type": "number", "default": 1.0},
                "company": {"type": "string"},
            },
            "required": ["gstr2b_path", "from_date", "to_date"],
        },
    },
    {
        "name": "tally_get_outstanding_bills",
        "description": "Fetch live bill-wise pending Receivables or Payables from TallyPrime with 0-30, 31-60, 61-90, and 90+ days ageing buckets.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bill_type": {"type": "string", "enum": ["Receivables", "Payables"], "default": "Receivables"},
                "party_search": {"type": "string"},
                "as_of_date": {"type": "string"},
                "company": {"type": "string"},
            },
            "required": [],
        },
    },
    {
        "name": "tally_get_ledger_statement",
        "description": "Fetch Opening Balance, chronological Dr/Cr entries with running balance, and Closing Balance for any party, bank, or expense ledger.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "ledger_name": {"type": "string"},
                "from_date": {"type": "string"},
                "to_date": {"type": "string"},
                "company": {"type": "string"},
            },
            "required": ["ledger_name", "from_date", "to_date"],
        },
    },
    {
        "name": "tally_get_financial_summary",
        "description": "Fetch live Trial Balance totals, P&L summary (Sales, Purchases, Gross/Net Profit), and Balance Sheet snapshot (Cash/Bank, Debtors, Creditors, Duties & Taxes) from TallyPrime.",
        "inputSchema": {
            "type": "object",
            "properties": {"company": {"type": "string"}},
            "required": [],
        },
    },
    {
        "name": "tally_batch_fix_uncertain_vouchers",
        "description": "Safely fix up to 10 Uncertain/Excluded vouchers in a single batch (skipping any IRN/E-Way-Bill locked vouchers without aborting). Supports dry_run=True.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "fixes": {"type": "array", "items": {"type": "object"}, "description": "List of up to 10 fix dicts (each with master_id, date, and fields to update)"},
                "dry_run": {"type": "boolean", "default": False},
                "company": {"type": "string"},
            },
            "required": ["fixes"],
        },
    },
    {
        "name": "tally_create_or_update_gst_classification",
        "description": "Create or alter a reusable TallyPrime GST Classification master (HSN/SAC + GST Rate). Link Stock Groups, Stock Items, or Ledgers to it so a single GST rate update applies across all linked masters automatically.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Classification name, e.g. 'Solar Panels 5% (8541)' or 'Inverters 18% (8504)'"},
                "hsn_code": {"type": "string", "description": "4/6/8-digit HSN or SAC code"},
                "gst_rate": {"type": "number", "description": "Total IGST rate (e.g. 5, 12, 18, 28); auto-splits into CGST+SGST"},
                "hsn_description": {"type": "string"},
                "taxability": {"type": "string", "enum": ["Taxable", "Exempt", "Nil Rated", "Non-GST"], "default": "Taxable"},
                "reverse_charge": {"type": "boolean", "default": False},
                "ineligible_itc": {"type": "boolean", "default": False},
                "action": {"type": "string", "enum": ["Create", "Alter"], "default": "Create"},
                "applicable_from": {"type": "string", "description": "Effective date YYYY-MM-DD (defaults to current FY start)"},
                "dry_run": {"type": "boolean", "default": False},
                "company": {"type": "string"},
            },
            "required": ["name", "hsn_code", "gst_rate"],
        },
    },
    {
        "name": "tally_create_or_update_stock_group",
        "description": "Create or alter a TallyPrime Stock Group with group-level HSN/GST details or linked to a GST Classification (gst_source='gst_classification') so all child Stock Items inherit rates cleanly.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "parent": {"type": "string", "default": "Primary"},
                "action": {"type": "string", "enum": ["Create", "Alter"], "default": "Create"},
                "gst_source": {"type": "string", "enum": ["specify_here", "gst_classification", "stock_group"], "default": "specify_here"},
                "gst_classification": {"type": "string", "description": "Required when gst_source='gst_classification'"},
                "hsn_code": {"type": "string"},
                "hsn_description": {"type": "string"},
                "gst_rate": {"type": "number"},
                "taxability": {"type": "string", "enum": ["Taxable", "Exempt", "Nil Rated", "Non-GST"], "default": "Taxable"},
                "applicable_from": {"type": "string"},
                "dry_run": {"type": "boolean", "default": False},
                "company": {"type": "string"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "tally_extract_bill_local",
        "description": "Extract text, GSTINs, invoice number, HSN, dates, E-Way Bill, and amounts from a bill photo or PDF 100% locally on CPU (RapidOCR/pdfplumber, zero cloud tokens). If handwritten/low-confidence, also generates a compressed grayscale fallback image to cut Vision tokens by 60-75%.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Absolute path to bill image (.jpg/.png) or PDF"},
                "prepare_fallback_image": {"type": "boolean", "default": True},
            },
            "required": ["file_path"],
        },
    },
]

def tool_extract_bill_local(file_path: str, prepare_fallback_image: bool = True) -> dict:
    srv_dir = os.path.dirname(os.path.abspath(__file__))
    if srv_dir not in sys.path:
        sys.path.insert(0, srv_dir)
    import local_bill_ocr
    return local_bill_ocr.extract_bill_local(file_path, prepare_fallback_image=prepare_fallback_image)


TOOL_HANDLERS = {
    "tally_check_connection": lambda args: tool_check_connection(),
    "tally_list_data_companies": lambda args: tool_list_data_companies(),
    "tally_select_company": lambda args: tool_select_company(**args),
    "tally_launch": lambda args: tool_launch(**args),
    "tally_get_company_details": lambda args: tool_get_company_details(**args),
    "tally_create_company": lambda args: tool_create_company(**args),
    "tally_configure_company_features": lambda args: tool_configure_company_features(**args),
    "tally_validate_gstin": lambda args: validate_gstin(args["gstin"]),
    "tally_list_ledgers": lambda args: tool_list_ledgers(**args),
    "tally_get_stock_items": lambda args: tool_get_stock_items(**args),
    "tally_get_voucher_summary": lambda args: tool_get_voucher_summary(**args),
    "tally_get_bank_statement": lambda args: tool_get_bank_statement(**args),
    "tally_get_gst_summary": lambda args: tool_get_gst_summary(**args),
    "tally_create_or_update_ledger": lambda args: tool_create_or_update_ledger(**args),
    "tally_post_purchase_voucher": lambda args: tool_post_purchase_voucher(**args),
    "tally_post_sales_voucher": lambda args: tool_post_sales_voucher(**args),
    "tally_post_payment_receipt": lambda args: tool_post_payment_receipt(**args),
    "tally_alter_or_cancel_voucher": lambda args: tool_alter_or_cancel_voucher(**args),
    "tally_import_csv_purchases": lambda args: tool_import_csv_purchases(**args),
    "tally_post_journal_voucher": lambda args: tool_post_journal_voucher(**args),
    "tally_post_contra_voucher": lambda args: tool_post_contra_voucher(**args),
    "tally_post_credit_debit_note": lambda args: tool_post_credit_debit_note(**args),
    "tally_create_or_update_stock_item": lambda args: tool_create_or_update_stock_item(**args),
    "tally_audit_gstr1_vs_3b": lambda args: tool_audit_gstr1_vs_3b(**args),
    "tally_fix_voucher_for_gst_return": lambda args: tool_fix_voucher_for_gst_return(**args),
    "tally_compute_gst_setoff": lambda args: tool_compute_gst_setoff(**args),
    "tally_backup_company": lambda args: tool_backup_company(**args),
    "tally_reconcile_gstr2b": lambda args: tool_reconcile_gstr2b(**args),
    "tally_get_outstanding_bills": lambda args: tool_get_outstanding_bills(**args),
    "tally_get_ledger_statement": lambda args: tool_get_ledger_statement(**args),
    "tally_get_financial_summary": lambda args: tool_get_financial_summary(**args),
    "tally_batch_fix_uncertain_vouchers": lambda args: tool_batch_fix_uncertain_vouchers(**args),
    "tally_create_or_update_gst_classification": lambda args: tool_create_or_update_gst_classification(**args),
    "tally_create_or_update_stock_group": lambda args: tool_create_or_update_stock_group(**args),
    "tally_extract_bill_local": lambda args: tool_extract_bill_local(**args),
}


def _send_jsonrpc(obj: dict) -> None:
    line = json.dumps(obj, ensure_ascii=False)
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def run_mcp_stdio() -> None:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue

        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        if method == "initialize":
            _send_jsonrpc({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": params.get("protocolVersion", "2024-11-05"),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "tally-local", "version": SERVER_VERSION},
                },
            })
        elif method == "notifications/initialized":
            continue
        elif method == "ping":
            _send_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "tools/list":
            _send_jsonrpc({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SCHEMA}})
        elif method == "tools/call":
            t_name = params.get("name", "")
            t_args = params.get("arguments") or {}
            handler = TOOL_HANDLERS.get(t_name)
            if not handler:
                _send_jsonrpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": True,
                        "content": [{"type": "text", "text": f"Unknown tool: {t_name}"}],
                    },
                })
                continue
            try:
                result = handler(t_args)
                if t_name in MUTATING_TOOLS:
                    _append_audit_log(
                        t_name,
                        t_args,
                        status="ok",
                        summary={k: result.get(k) for k in ("created", "backed_up", "company_number", "master_id", "voucher_number", "succeeded", "total_created") if isinstance(result, dict) and k in result},
                    )
                _send_jsonrpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(result, indent=2, ensure_ascii=False)}],
                    },
                })
            except Exception as e:
                if t_name in MUTATING_TOOLS:
                    _append_audit_log(t_name, t_args, status="error", error=str(e))
                _send_jsonrpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": True,
                        "content": [{"type": "text", "text": f"Error: {e}"}],
                    },
                })
        elif req_id is not None:
            _send_jsonrpc({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            })


def run_cli(argv: list) -> None:
    cmd = argv[0] if argv else "status"
    if cmd == "status":
        print(json.dumps(tool_check_connection(), indent=2))
    elif cmd == "companies":
        print(json.dumps(tool_list_data_companies(), indent=2))
    elif cmd == "select" and len(argv) >= 2:
        set_def = ("--default" in argv)
        arg1 = argv[1]
        if arg1.isdigit():
            print(json.dumps(tool_select_company(company_number=arg1, set_as_default_startup=set_def), indent=2))
        else:
            print(json.dumps(tool_select_company(company_name=arg1, set_as_default_startup=set_def), indent=2))
    elif cmd == "launch":
        code = argv[1] if len(argv) >= 2 and argv[1].isdigit() else ""
        print(json.dumps(tool_launch(company_number=code), indent=2))
    elif cmd == "company-info":
        cname = argv[1] if len(argv) >= 2 else ""
        print(json.dumps(tool_get_company_details(company=cname), indent=2))
    elif cmd == "create-company" and len(argv) >= 2:
        cname = argv[1]
        opts = {}
        i = 2
        while i < len(argv):
            a = argv[i]
            if a == "--dry-run":
                opts["dry_run"] = True
            elif a == "--default":
                opts["set_as_default_startup"] = True
            elif a == "--enable-gst":
                opts["enable_gst"] = True
            elif a in ("--state", "--fy", "--books", "--gstin", "--mode", "--template", "--zip", "--email", "--mobile", "--pincode") and i + 1 < len(argv):
                val = argv[i + 1]
                key_map = {
                    "--state": "state",
                    "--fy": "financial_year_from",
                    "--books": "books_from",
                    "--gstin": "gstin",
                    "--mode": "mode",
                    "--template": "template_company_number",
                    "--zip": "zip_path",
                    "--email": "email",
                    "--mobile": "mobile",
                    "--pincode": "pincode",
                }
                opts[key_map[a]] = val
                i += 1
            i += 1
        print(json.dumps(tool_create_company(name=cname, **opts), indent=2))
    elif cmd == "validate-gstin" and len(argv) >= 2:
        print(json.dumps(validate_gstin(argv[1]), indent=2))
    elif cmd == "vouchers":
        print(json.dumps(tool_get_voucher_summary(), indent=2))
    elif cmd == "ledgers":
        grp = argv[1] if len(argv) >= 2 else ""
        print(json.dumps(tool_list_ledgers(group=grp), indent=2))
    elif cmd == "stock":
        q = argv[1] if len(argv) >= 2 else ""
        print(json.dumps(tool_get_stock_items(search=q), indent=2))
    elif cmd == "gst":
        fd = argv[1] if len(argv) >= 2 else "20260401"
        td = argv[2] if len(argv) >= 3 else "20261130"
        print(json.dumps(tool_get_gst_summary(from_date=fd, to_date=td), indent=2))
    elif cmd == "gstr1-3b-audit":
        fd = argv[1] if len(argv) >= 2 else "20260401"
        td = argv[2] if len(argv) >= 3 else "20261130"
        print(json.dumps(tool_audit_gstr1_vs_3b(from_date=fd, to_date=td), indent=2))
    elif cmd == "gst-setoff":
        fd = argv[1] if len(argv) >= 2 else "20260401"
        td = argv[2] if len(argv) >= 3 else "20261130"
        print(json.dumps(tool_compute_gst_setoff(from_date=fd, to_date=td), indent=2))
    elif cmd == "backup":
        code = argv[1] if len(argv) >= 2 and argv[1].isdigit() else ""
        print(json.dumps(tool_backup_company(company_number=code, dry_run=("--dry-run" in argv)), indent=2))
    elif cmd == "financials":
        print(json.dumps(tool_get_financial_summary(), indent=2))
    elif cmd == "outstanding":
        bt = argv[1] if len(argv) >= 2 else "Receivables"
        print(json.dumps(tool_get_outstanding_bills(bill_type=bt), indent=2))
    elif cmd == "reconcile-2b" and len(argv) >= 4:
        print(json.dumps(tool_reconcile_gstr2b(gstr2b_path=argv[1], from_date=argv[2], to_date=argv[3]), indent=2))
    else:
        print("Usage: python tally_mcp_server.py --cli [status|companies|company-info [name]|create-company <name> [--state S] [--fy YYYY-MM-DD] [--gstin G] [--mode ui|clone] [--template CODE] [--dry-run] [--default]|select <name|code> [--default]|launch [code]|vouchers|ledgers [group]|stock [search]|gst [from] [to]|validate-gstin <GSTIN>]")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--cli":
        run_cli(sys.argv[2:])
    else:
        run_mcp_stdio()
