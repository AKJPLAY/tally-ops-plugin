#!/usr/bin/env python3
"""
Local TallyPrime MCP Server & CLI Bridge (Zero External Dependencies) — v3.0.0
Talks directly to TallyPrime XML HTTP Server (default http://127.0.0.1:9000).
All Tally operations, GSTIN validation, duplicate checks, 70:30 solar sales
invoices, safe Master-ID alter/cancel, bank reconciliation, GST audits, and
CSV/JSON imports run 100% locally with zero cloud/Google API calls.
"""

from collections import defaultdict
import csv
import calendar
import datetime
import json
import math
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
from pathlib import Path

SERVER_VERSION = "3.2.0"

# Sirf inhi folders ka access milega (apne exact paths yahan dalein)
ALLOWED_DIRS = [
    (Path.home() / "Downloads").resolve(),
    Path(r"D:\\").resolve(),
    Path(r"\\DESKTOP-AUKP8Q0\Desktop"),
    Path(r"\\Pradeep\pradeep pc"),
]

MAX_DOC_CHARS = 15000  # Response bahut bada na ho isliye limit


def _resolve_safe_path(user_path: str) -> Path:
    raw_norm = os.path.normcase(os.path.normpath(user_path))
    for base in ALLOWED_DIRS:
        base_str = os.path.normcase(os.path.normpath(str(base)))
        if raw_norm == base_str or raw_norm.startswith(base_str.rstrip("\\") + "\\"):
            return Path(user_path)
    target = Path(user_path).resolve()
    for base in ALLOWED_DIRS:
        if target == base or base in target.parents:
            return target
    raise ValueError(f"Access denied: '{user_path}' allowed folders ke bahar hai.")


def list_allowed_files(folder_path: str = "", pattern: str = "*") -> dict:
    if not folder_path:
        return {
            "allowed_folders": [str(d) for d in ALLOWED_DIRS if d.exists()],
            "hint": "Kisi folder ke andar ki files dekhne ke liye uska path folder_path mein bhejein."
        }
    target = _resolve_safe_path(folder_path)
    if not target.is_dir():
        return {"error": "Yeh valid folder nahi hai."}

    items = []
    for p in sorted(target.glob(pattern))[:100]:
        items.append({
            "name": p.name,
            "path": str(p),
            "type": "folder" if p.is_dir() else "file",
            "size_kb": round(p.stat().st_size / 1024, 2) if p.is_file() else None,
        })
    return {"folder": str(target), "count": len(items), "items": items}


def _ocr_with_rapidocr(target: Path) -> str:
    """Scanned PDF ya image ko locally tool_extract_bill_local / RapidOCR se scan karta hai."""
    if "tool_extract_bill_local" in globals():
        try:
            res = tool_extract_bill_local(file_path=str(target), prepare_fallback_image=False)
            if isinstance(res, dict):
                return json.dumps(res, ensure_ascii=False, indent=2)
            return str(res)
        except Exception:
            pass

    from rapidocr_onnxruntime import RapidOCR
    ocr = RapidOCR()

    if target.suffix.lower() == ".pdf":
        import fitz  # PyMuPDF
        doc = fitz.open(str(target))
        pages_text = []
        for idx, page in enumerate(doc):
            pix = page.get_pixmap(dpi=200)
            result, _ = ocr(pix.tobytes("png"))
            lines = [item[1] for item in (result or [])]
            pages_text.append(f"--- Page {idx + 1} ---\n" + "\n".join(lines))
        return "\n".join(pages_text)

    result, _ = ocr(str(target))
    return "\n".join(item[1] for item in (result or []))


def read_allowed_document(file_path: str) -> dict:
    target = _resolve_safe_path(file_path)
    if not target.is_file():
        return {"error": "File nahi mili."}

    ext = target.suffix.lower()
    text = ""
    method = "direct"

    if ext in (".txt", ".md", ".csv", ".json", ".xml", ".log"):
        text = target.read_text(encoding="utf-8", errors="replace")

    elif ext == ".pdf":
        try:
            import pypdf
            reader = pypdf.PdfReader(str(target))
            text = "\n".join((page.extract_text() or "") for page in reader.pages).strip()
        except Exception:
            text = ""

        if len(text) < 40:
            try:
                text = _ocr_with_rapidocr(target)
                method = "ocr_fallback"
            except Exception as e:
                return {"error": f"Scanned PDF OCR error: {e}"}

    elif ext in (".jpg", ".jpeg", ".png", ".webp"):
        try:
            text = _ocr_with_rapidocr(target)
            method = "ocr_image"
        except Exception as e:
            return {"error": f"Image OCR error: {e}"}

    elif ext == ".docx":
        try:
            import docx
            doc = docx.Document(str(target))
            text = "\n".join(p.text for p in doc.paragraphs)
        except Exception as e:
            return {"error": f"DOCX read error (check python-docx installed): {e}"}

    elif ext in (".xlsx", ".xls"):
        try:
            import openpyxl
            wb = openpyxl.load_workbook(str(target), data_only=True, read_only=True)
            lines = []
            for sheet in wb.sheetnames[:3]:
                ws = wb[sheet]
                lines.append(f"--- Sheet: {sheet} ---")
                for row in list(ws.iter_rows(values_only=True))[:100]:
                    if any(cell is not None for cell in row):
                        lines.append(" | ".join("" if c is None else str(c) for c in row))
            text = "\n".join(lines)
        except Exception as e:
            return {"error": f"Excel read error (check openpyxl installed): {e}"}

    else:
        return {"error": f"Unsupported file type: {ext}"}

    truncated = len(text) > MAX_DOC_CHARS
    return {
        "file": str(target),
        "method": method,
        "truncated": truncated,
        "content": text[:MAX_DOC_CHARS],
    }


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
PROFILES_DIR = os.environ.get("TALLY_PROFILES_DIR", "").strip() or os.path.join(PLUGIN_ROOT, "profiles")
AUTO_PROFILE_NAME = "_auto_last_good"
_LAST_AUTO_SNAPSHOT_TS = 0.0
AUDIT_LOG_PATH = os.environ.get("TALLY_AUDIT_LOG", "").strip() or os.path.join(PLUGIN_ROOT, "logs", "tally_audit.jsonl")

MUTATING_TOOLS = {
    "tally_create_company",
    "tally_configure_company_features",
    "tally_backup_company",
    "tally_save_company_profile",
    "tally_restore_company_profile",
    "tally_recover_after_crash",
    "tally_create_or_update_ledger",
    "tally_create_or_update_stock_item",
    "tally_create_or_update_gst_classification",
    "tally_create_or_update_stock_group",
    "tally_post_purchase_voucher",
    "tally_post_sales_voucher",
    "tally_post_payment_receipt",
    "tally_post_journal_voucher",
    "tally_auto_fill_journal_narrations",
    "tally_post_month_end_accruals",
    "tally_post_contra_voucher",
    "tally_post_credit_debit_note",
    "tally_alter_or_cancel_voucher",
    "tally_fix_voucher_for_gst_return",
    "tally_batch_fix_uncertain_vouchers",
    "tally_import_csv_purchases",
    "tally_compute_gst_setoff",
    "tally_close_monthly_gst_ledgers",
    "tally_create_voucher_class",
    "tally_batch_import_vouchers",
    "tally_reconcile_bank_statement",
    "tally_duplicate_voucher",
    "tally_compute_and_post_depreciation",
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
    taxable_amount: float = 0.0,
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
    items: list = None,
    extra_ledgers: list = None,
    tax_entries: list = None,
) -> str:
    if items:
        dt = norm_date(date)
        ref_dt = norm_date(invoice_date) if invoice_date else dt
        party_esc = xml_escape(party_name.strip())
        ref_esc = xml_escape(invoice_no.strip())
        nar_esc = xml_escape((narration or f"Inv {invoice_no}").strip())
        inv_blocks = []
        items_sum = 0.0
        for it in items:
            sname = str(it.get("stock_item") or it.get("name") or "").strip()
            qty = float(it.get("qty") or 0)
            unit = str(it.get("unit") or "Nos").strip()
            rate = float(it.get("rate") or 0)
            amt = float(it.get("amount") or round(qty * rate, 2))
            p_led = str(it.get("purchase_ledger") or purchase_ledger).strip()
            descs = it.get("descriptions") or ([] if not it.get("description") else [it.get("description")])
            items_sum += amt
            desc_xml = ""
            if descs:
                dlines = "".join(f"<BASICUSERDESCRIPTION>{xml_escape(str(d))}</BASICUSERDESCRIPTION>" for d in descs if str(d).strip())
                if dlines:
                    desc_xml = f'<BASICUSERDESCRIPTION.LIST TYPE="String">{dlines}</BASICUSERDESCRIPTION.LIST>'
            qty_xml = ""
            if qty > 0:
                q_str = f"{qty:g} {xml_escape(unit)}"
                r_str = f"{rate:.2f}/{xml_escape(unit)}"
                qty_xml = f"<RATE>{r_str}</RATE><ACTUALQTY>{q_str}</ACTUALQTY><BILLEDQTY>{q_str}</BILLEDQTY>"
            inv_blocks.append(f"""<ALLINVENTORYENTRIES.LIST>
          {desc_xml}
          <STOCKITEMNAME>{xml_escape(sname)}</STOCKITEMNAME>
          <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
          <ISLASTDEEMEDPOSITIVE>Yes</ISLASTDEEMEDPOSITIVE>
          <ISAUTONEGATE>No</ISAUTONEGATE>
          {qty_xml}
          <AMOUNT>{fmt_amt(-abs(amt))}</AMOUNT>
          <ACCOUNTINGALLOCATIONS.LIST>
            <LEDGERNAME>{xml_escape(p_led)}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
            <AMOUNT>{fmt_amt(-abs(amt))}</AMOUNT>
          </ACCOUNTINGALLOCATIONS.LIST>
        </ALLINVENTORYENTRIES.LIST>""")

        extra_sum = sum(float(e.get("amount") or 0) for e in (extra_ledgers or []))
        tax_sum = sum(float(t.get("amount") or 0) for t in tax_entries) if tax_entries else (cgst_amount + sgst_amount + igst_amount)
        total_party_cr = round(items_sum + extra_sum + tax_sum + round_off, 2)

        led_blocks = [f"""<LEDGERENTRIES.LIST>
          <LEDGERNAME>{party_esc}</LEDGERNAME>
          <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
          <ISPARTYLEDGER>Yes</ISPARTYLEDGER>
          <AMOUNT>{fmt_amt(total_party_cr)}</AMOUNT>
          <BILLALLOCATIONS.LIST>
            <NAME>{ref_esc or dt}</NAME>
            <BILLTYPE>New Ref</BILLTYPE>
            <AMOUNT>{fmt_amt(total_party_cr)}</AMOUNT>
          </BILLALLOCATIONS.LIST>
        </LEDGERENTRIES.LIST>"""]
        for ex in (extra_ledgers or []):
            eamt = float(ex.get("amount") or 0)
            if eamt:
                led_blocks.append(
                    f"<LEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(str(ex.get('ledger') or ''))}</LEDGERNAME>"
                    f"<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>{fmt_amt(-abs(eamt))}</AMOUNT></LEDGERENTRIES.LIST>"
                )
        if tax_entries:
            for tx in tax_entries:
                tamt = float(tx.get("amount") or 0)
                if tamt:
                    led_blocks.append(
                        f"<LEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(str(tx.get('ledger') or ''))}</LEDGERNAME>"
                        f"<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>{fmt_amt(-abs(tamt))}</AMOUNT></LEDGERENTRIES.LIST>"
                    )
        else:
            for lname, lamt in [(cgst_ledger, cgst_amount), (sgst_ledger, sgst_amount), (igst_ledger, igst_amount)]:
                if lamt:
                    led_blocks.append(
                        f"<LEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(lname)}</LEDGERNAME>"
                        f"<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>{fmt_amt(-abs(lamt))}</AMOUNT></LEDGERENTRIES.LIST>"
                    )
        if round_off:
            ro_amt = -round_off
            led_blocks.append(
                f"<LEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(round_off_ledger)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>{fmt_amt(ro_amt)}</AMOUNT></LEDGERENTRIES.LIST>"
            )

        return f"""<TALLYMESSAGE xmlns:UDF="TallyUDF">
  <VOUCHER VCHTYPE="Purchase" ACTION="Create" OBJVIEW="Invoice Voucher View">
    <DATE>{dt}</DATE>
    <REFERENCEDATE>{ref_dt}</REFERENCEDATE>
    <VOUCHERTYPENAME>Purchase</VOUCHERTYPENAME>
    <REFERENCE>{ref_esc}</REFERENCE>
    <ORIGININVOICENUMBER>{ref_esc}</ORIGININVOICENUMBER>
    <PARTYLEDGERNAME>{party_esc}</PARTYLEDGERNAME>
    <PERSISTEDVIEW>Invoice Voucher View</PERSISTEDVIEW>
    <ISINVOICE>Yes</ISINVOICE>
    <NARRATION>{nar_esc}</NARRATION>
    {"".join(inv_blocks)}
    {"".join(led_blocks)}
  </VOUCHER>
</TALLYMESSAGE>"""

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
    {f"<ORIGININVOICENUMBER>{ref_esc}</ORIGININVOICENUMBER>" if ref_esc else ""}
    {f"<ORIGININVOICEDATE>{ref_dt}</ORIGININVOICEDATE>" if ref_esc else ""}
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
    strict_cash_limits: bool = False,
    company: str = "",
) -> dict:
    dt = norm_date(date)
    vt = voucher_type.strip().capitalize()
    if vt not in ("Payment", "Receipt", "Journal"):
        raise ValueError("voucher_type must be Payment, Receipt, or Journal")

    amt = abs(float(amount))
    compliance_warnings = []
    if "cash" in (contra_ledger or "").lower():
        if vt == "Payment" and amt > 10000.0:
            msg = (
                f"Income Tax Sec 40A(3) Alert: Cash payment of Rs.{amt:,.2f} exceeds Rs.10,000 single-day limit "
                "(Rs.35,000 for GTA). Expense may be 100% disallowed; prefer bank/UPI."
            )
            if strict_cash_limits:
                raise ValueError(msg)
            compliance_warnings.append(msg)
        elif vt == "Receipt" and amt >= 200000.0:
            msg = (
                f"Income Tax Sec 269ST Alert: Cash receipt of Rs.{amt:,.2f} is >= Rs.2,00,000 limit "
                "(100% penalty under Sec 271DA)."
            )
            if strict_cash_limits:
                raise ValueError(msg)
            compliance_warnings.append(msg)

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
    out = {
        "company": company or SELECTED_COMPANY or "(active)",
        "voucher_type": vt,
        "party": party_name,
        "amount": amt,
        "result": parse_import_result(resp),
    }
    if compliance_warnings:
        out["compliance_warnings"] = compliance_warnings
    return out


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



def _generate_smart_journal_narration(entries: list, dt_yyyymmdd: str, gst_adjustment_type: str = "") -> str:
    """Generate a professional CA-grade Indian accounting narration by analyzing Dr/Cr ledgers."""
    try:
        dt_obj = datetime.date(int(dt_yyyymmdd[:4]), int(dt_yyyymmdd[4:6]), int(dt_yyyymmdd[6:8]))
        month_label = dt_obj.strftime("%B %Y")
        day_label = dt_obj.strftime("%d-%b-%Y")
    except Exception:
        month_label = str(dt_yyyymmdd)
        day_label = str(dt_yyyymmdd)

    dr_items = []
    cr_items = []
    all_names_low = []
    for row in entries:
        ln = (row.get("ledger") or "").strip()
        amt = round(float(row.get("amount") or 0.0), 2)
        drcr = (row.get("drcr") or "").strip().lower()
        all_names_low.append(ln.lower())
        tag = f"{ln} Rs.{amt:,.2f}"
        if drcr == "dr":
            dr_items.append(tag)
        else:
            cr_items.append(tag)

    joined = " | ".join(all_names_low)
    adj = (gst_adjustment_type or "").strip()

    if (adj and adj != "None") or any(k in joined for k in ("cgst", "sgst", "igst", "utgst", "electronic credit", "gst payable", "rcm")):
        prefix = f"Being GST {adj} adjustment posted for {month_label}" if (adj and adj != "None") else f"Being GST ITC set-off / statutory adjustment posted for {month_label}"
    elif any(k in joined for k in ("salary", "salaries", "wages", "stipend", "bonus", "epf", "pf payable", "esic")):
        prefix = f"Being Salary & Wages due/provided for the month of {month_label}"
    elif any(k in joined for k in ("rent", "lease")):
        prefix = f"Being Rent due/provided for the month of {month_label}"
    elif any(k in joined for k in ("electricity", "power", "water", "telephone", "internet", "broadband")):
        prefix = f"Being Utility/Electricity expense due for the month of {month_label}"
    elif any(k in joined for k in ("depreciation", "amortisation", "amortization")):
        prefix = f"Being Depreciation provided for {month_label}"
    elif any(k in joined for k in ("interest", "bank charges", "finance charge")):
        prefix = f"Being Interest/Finance charges accounted for {month_label}"
    elif any(k in joined for k in ("audit fee", "professional", "legal", "commission", "tds")):
        prefix = f"Being Professional/Statutory expense accounted for {month_label}"
    elif any(k in joined for k in ("payable", "provision", "outstanding", "accrued")):
        prefix = f"Being monthly expense due/provision created for the month of {month_label}"
    else:
        prefix = f"Being journal adjustment passed on {day_label}"

    dr_str = ", ".join(dr_items[:3]) + ("..." if len(dr_items) > 3 else "")
    cr_str = ", ".join(cr_items[:3]) + ("..." if len(cr_items) > 3 else "")
    return f"{prefix} (Dr: {dr_str}; Cr: {cr_str})"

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

    nar_clean = (narration or "").strip() or _generate_smart_journal_narration(entries, dt, gst_adjustment_type=adj)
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
            "narration": nar_clean,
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
        "narration": nar_clean,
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


def tool_run_ca_compliance_audit(
    from_date: str,
    to_date: str,
    cash_expense_limit: float = 10000.0,
    cash_receipt_limit: float = 200000.0,
    msme_days_limit: int = 45,
    company: str = "",
) -> dict:
    """
    100% local Indian CA / ICAI / Income Tax / GST / MCA compliance audit scanner on live TallyPrime books.
    Checks:
      1. Negative Cash Balance dates (Cash-in-Hand running balance)
      2. Income Tax Sec 40A(3): Single-day per-party cash payments > Rs.10,000
      3. Income Tax Sec 269ST: Single-day per-party cash receipts >= Rs.2,00,000
      4. Income Tax Sec 43B(h) (Sec 37(2)(g) ITA 2025): Overdue payables > 15 / 45 days (MSME check)
      5. Duplicate Purchase Invoice numbers (same party + invoice ref -> double ITC risk)
      6. TDS FY 2025-26/2026-27 Threshold Alerts (194C/194H/194I/194J/194Q + missing PAN Sec 206AA)
      7. ICAI Hygiene: Non-zero Suspense Account, narration-less high-value Journals, parties missing State/RegType
    """
    fd = norm_date(from_date)
    td = norm_date(to_date)

    # 1. Fetch all ledgers (for Cash-in-Hand, Suspense, Party metadata & PAN/State checks)
    led_res = tool_list_ledgers(include_zero=True, company=company)
    ledgers = led_res.get("ledgers", [])
    cash_ledgers = {}
    suspense_non_zero = []
    party_master_issues = []
    party_pan_map = {}

    for l in ledgers:
        lname = l.get("name", "")
        grp = (l.get("group") or "").strip().lower()
        cb = float(l.get("closing_balance", 0.0))
        if "cash-in-hand" in grp or lname.strip().lower() == "cash":
            cash_ledgers[lname.lower()] = {
                "name": lname,
                "opening_balance": float(l.get("opening_balance", 0.0)),
            }
        if "suspense" in grp or "suspense" in lname.lower():
            if abs(cb) >= 0.01:
                suspense_non_zero.append({"ledger": lname, "group": l.get("group", ""), "closing_balance": round(cb, 2)})
        if grp in ("sundry debtors", "sundry creditors"):
            gstin = (l.get("gstin") or "").strip()
            pan = (l.get("pan") or "").strip()
            if not pan and len(gstin) == 15:
                pan = gstin[2:12]
            party_pan_map[lname.lower()] = pan
            if abs(cb) >= 0.01 and not (l.get("state") or "").strip():
                party_master_issues.append({"ledger": lname, "group": l.get("group", ""), "issue": "Missing State"})

    # 2. Fetch vouchers in period
    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>CAAuditVch</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES>
      <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      {_sv_company_tag(company)}
      <SVFROMDATE>{fd}</SVFROMDATE>
      <SVTODATE>{td}</SVTODATE>
    </STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="CAAuditVch">
        <TYPE>Voucher</TYPE>
        <FETCH>MasterID, Date, VoucherTypeName, VoucherNumber, Reference, PartyLedgerName, Narration, IsCancelled, IsOptional, AllLedgerEntries.LedgerName, AllLedgerEntries.Amount, LedgerEntries.LedgerName, LedgerEntries.Amount</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </BODY></DESC>
</ENVELOPE>"""
    # Fix tag order: DESC closes before BODY closes
    xml = xml.replace("</BODY></DESC>", "</DESC></BODY>")
    root = ET.fromstring(sanitize_tally_xml(tally_post(xml, timeout=45)))

    def _text(el, tag: str) -> str:
        return (el.findtext(tag) or "").strip()

    def _parse_num(val: str) -> float:
        try:
            return float(str(val).replace(",", "").strip() or 0.0)
        except Exception:
            return 0.0

    cash_daily_moves = defaultdict(lambda: defaultdict(float))  # cash_led_low -> date -> net signed move
    cash_pay_by_day_party = defaultdict(float)
    cash_rec_by_day_party = defaultdict(float)
    purchase_refs = defaultdict(list)
    party_annual_spend = defaultdict(float)
    party_max_single_bill = defaultdict(float)
    blank_narration_journals = []

    for v in root.iter("VOUCHER"):
        if _text(v, "ISCANCELLED").lower() == "yes" or _text(v, "ISOPTIONAL").lower() == "yes":
            continue
        mid = _text(v, "MASTERID")
        vdt = _text(v, "DATE")
        vtype = _text(v, "VOUCHERTYPENAME")
        vno = _text(v, "VOUCHERNUMBER")
        ref = _text(v, "REFERENCE")
        party = _text(v, "PARTYLEDGERNAME")
        nar = _text(v, "NARRATION")

        entries = list(v.findall("ALLLEDGERENTRIES.LIST")) or list(v.findall("LEDGERENTRIES.LIST"))
        total_dr = 0.0
        has_cash_credit = 0.0
        has_cash_debit = 0.0
        for e in entries:
            el = _text(e, "LEDGERNAME")
            el_l = el.lower()
            amt = _parse_num(_text(e, "AMOUNT"))
            if amt < 0:
                total_dr += abs(amt)
            if el_l in cash_ledgers:
                cash_daily_moves[el_l][vdt] += amt
                if amt > 0:
                    has_cash_credit += amt  # Cash credited = Cash paid out
                elif amt < 0:
                    has_cash_debit += abs(amt)  # Cash debited = Cash received

        vtl = vtype.lower()
        if "payment" in vtl and has_cash_credit > 0 and party:
            cash_pay_by_day_party[(vdt, party)] += has_cash_credit
        if "receipt" in vtl and has_cash_debit > 0 and party:
            cash_rec_by_day_party[(vdt, party)] += has_cash_debit

        if "purchase" in vtl and party:
            if ref.strip():
                key = (party.strip().lower(), re.sub(r"[^A-Z0-9]", "", ref.upper()))
                purchase_refs[key].append({"master_id": mid, "date": vdt, "voucher_number": vno, "reference": ref, "party": party, "amount": round(total_dr, 2)})
            party_annual_spend[party] += total_dr
            party_max_single_bill[party] = max(party_max_single_bill[party], total_dr)

        if "journal" in vtl and total_dr >= 10000.0 and not nar.strip():
            blank_narration_journals.append({"master_id": mid, "date": vdt, "voucher_number": vno, "amount": round(total_dr, 2)})

    # Negative cash balance scan (Tally sign: Dr < 0 is positive cash; Cr > 0 is negative cash!)
    negative_cash_days = []
    for cl_key, meta in cash_ledgers.items():
        running = meta["opening_balance"]
        for d in sorted(cash_daily_moves[cl_key].keys()):
            running += cash_daily_moves[cl_key][d]
            if running > 0.01:  # Credit balance in Cash-in-Hand = NEGATIVE CASH!
                negative_cash_days.append({
                    "ledger": meta["name"],
                    "date": d,
                    "negative_cash_amount": round(running, 2),
                })

    sec_40a3_flags = [
        {"date": d, "party": p, "cash_paid": round(amt, 2), "limit": cash_expense_limit}
        for (d, p), amt in sorted(cash_pay_by_day_party.items())
        if amt > float(cash_expense_limit)
    ]
    sec_269st_flags = [
        {"date": d, "party": p, "cash_received": round(amt, 2), "limit": cash_receipt_limit}
        for (d, p), amt in sorted(cash_rec_by_day_party.items())
        if amt >= float(cash_receipt_limit)
    ]
    duplicate_purchases = [
        {"party": rows[0]["party"], "reference": rows[0]["reference"], "count": len(rows), "vouchers": rows}
        for rows in purchase_refs.values()
        if len(rows) > 1
    ]

    # TDS FY 2025-26/2026-27 Threshold Watchlist
    tds_alerts = []
    for p, total in sorted(party_annual_spend.items(), key=lambda x: -x[1]):
        single = party_max_single_bill[p]
        pan = party_pan_map.get(p.lower(), "")
        triggers = []
        if total > 5000000.0:
            triggers.append("Sec 194Q (Purchase > Rs.50L, 0.1% if buyer TO > Rs.10Cr)")
        if total >= 100000.0 or single >= 30000.0:
            triggers.append("Sec 194C (Contractor >= Rs.30k single / Rs.1L aggregate)")
        if total >= 50000.0:
            triggers.append("Sec 194J/194I Watch (Prof/Tech >= Rs.50k or Rent >= Rs.50k/mo)")
        if triggers:
            tds_alerts.append({
                "party": p,
                "period_spend": round(total, 2),
                "max_single_bill": round(single, 2),
                "pan_available": bool(pan),
                "sec_206aa_20pct_risk": not bool(pan),
                "possible_sections": triggers,
            })

    # MSME Sec 43B(h) overdue payables check
    msme_overdue_15 = []
    msme_overdue_45 = []
    try:
        pay_res = tool_get_outstanding_bills(bill_type="Payables", as_of_date=td, company=company)
        for b in pay_res.get("bills", []):
            age = int(b.get("age_days", 0))
            if age > int(msme_days_limit):
                msme_overdue_45.append(b)
            elif age > 15:
                msme_overdue_15.append(b)
    except Exception:
        pass

    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "from_date": fd,
        "to_date": td,
        "summary": {
            "negative_cash_days_count": len(negative_cash_days),
            "sec_40a3_cash_payment_flags": len(sec_40a3_flags),
            "sec_269st_cash_receipt_flags": len(sec_269st_flags),
            "sec_43bh_payables_over_45d": len(msme_overdue_45),
            "sec_43bh_payables_16_to_45d": len(msme_overdue_15),
            "duplicate_purchase_invoices": len(duplicate_purchases),
            "tds_watchlist_parties": len(tds_alerts),
            "suspense_non_zero_ledgers": len(suspense_non_zero),
            "blank_narration_high_value_journals": len(blank_narration_journals),
            "party_master_missing_state": len(party_master_issues),
        },
        "negative_cash_days": negative_cash_days,
        "sec_40a3_cash_payments": sec_40a3_flags,
        "sec_269st_cash_receipts": sec_269st_flags,
        "sec_43bh_msme_overdue_over_45d": msme_overdue_45[:25],
        "sec_43bh_msme_overdue_16_to_45d": msme_overdue_15[:25],
        "duplicate_purchase_invoices": duplicate_purchases,
        "tds_watchlist": tds_alerts[:25],
        "icai_hygiene": {
            "suspense_non_zero": suspense_non_zero,
            "blank_narration_journals": blank_narration_journals[:25],
            "party_master_issues": party_master_issues[:25],
        },
    }


def _fetch_journal_vouchers(from_date: str, to_date: str, company: str = "") -> list:
    """Fetch live non-cancelled Journal vouchers in [from_date, to_date] with all Dr/Cr lines."""
    fd = norm_date(from_date)
    td = norm_date(to_date)
    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>JrnScan</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES>
      <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      {_sv_company_tag(company)}
      <SVFROMDATE>{fd}</SVFROMDATE>
      <SVTODATE>{td}</SVTODATE>
    </STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="JrnScan">
        <TYPE>Voucher</TYPE>
        <FETCH>MasterID, Date, VoucherTypeName, VoucherNumber, Narration, IsCancelled, IsOptional, AllLedgerEntries.LedgerName, AllLedgerEntries.Amount, LedgerEntries.LedgerName, LedgerEntries.Amount</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    root = ET.fromstring(sanitize_tally_xml(tally_post(xml, timeout=45)))
    journals = []
    for v in root.iter("VOUCHER"):
        if (v.findtext("ISCANCELLED") or "").strip().lower() == "yes":
            continue
        if (v.findtext("ISOPTIONAL") or "").strip().lower() == "yes":
            continue
        vtype = (v.findtext("VOUCHERTYPENAME") or "").strip()
        if "journal" not in vtype.lower():
            continue
        mid = (v.findtext("MASTERID") or "").strip()
        vdt = (v.findtext("DATE") or "").strip()
        vno = (v.findtext("VOUCHERNUMBER") or "").strip()
        nar = (v.findtext("NARRATION") or "").strip()
        entries = []
        raw_ents = list(v.findall("ALLLEDGERENTRIES.LIST")) or list(v.findall("LEDGERENTRIES.LIST"))
        for e in raw_ents:
            ln = (e.findtext("LEDGERNAME") or "").strip()
            try:
                amt = float((e.findtext("AMOUNT") or "0").replace(",", "").strip())
            except Exception:
                amt = 0.0
            if ln and abs(amt) >= 0.005:
                entries.append({
                    "ledger": ln,
                    "amount": round(abs(amt), 2),
                    "drcr": "Dr" if amt < 0 else "Cr",
                })
        if len(entries) >= 2:
            journals.append({
                "master_id": mid,
                "date": vdt,
                "voucher_number": vno,
                "narration": nar,
                "entries": entries,
            })
    return journals


def tool_auto_fill_journal_narrations(
    from_date: str,
    to_date: str,
    include_generic: bool = False,
    max_batch: int = 15,
    dry_run: bool = True,
    company: str = "",
) -> dict:
    """
    Scan existing Journal vouchers in [from_date, to_date] with missing/blank narrations,
    intelligently generate professional accounting narrations from their Dr/Cr ledgers,
    and optionally update them in TallyPrime by MasterID (capped at max_batch <= 15).
    """
    limit = min(max(1, int(max_batch or 15)), 15)
    journals = _fetch_journal_vouchers(from_date, to_date, company=company)
    generic_set = {"", "journal", "journal adjustment", "adjustment", "jv"}
    candidates = []
    for j in journals:
        nar_l = j["narration"].strip().lower()
        if nar_l == "" or (include_generic and nar_l in generic_set):
            smart_nar = _generate_smart_journal_narration(j["entries"], j["date"])
            candidates.append({
                "master_id": j["master_id"],
                "date": j["date"],
                "voucher_number": j["voucher_number"],
                "old_narration": j["narration"],
                "generated_narration": smart_nar,
            })

    batch = candidates[:limit]
    if dry_run:
        return {
            "dry_run": True,
            "company": company or SELECTED_COMPANY or "(active)",
            "total_missing_found": len(candidates),
            "preview_count": len(batch),
            "previews": batch,
        }

    updated = []
    failed = []
    for item in batch:
        try:
            r = tool_alter_or_cancel_voucher(
                master_id=item["master_id"],
                date=item["date"],
                voucher_type="Journal",
                action="Alter",
                narration=item["generated_narration"],
                company=company,
            )
            updated.append({**item, "result": r})
        except Exception as e:
            failed.append({**item, "error": str(e)})

    return {
        "dry_run": False,
        "company": company or SELECTED_COMPANY or "(active)",
        "total_missing_found": len(candidates),
        "updated_count": len(updated),
        "failed_count": len(failed),
        "updated": updated,
        "failed": failed,
    }


RECURRING_ACCRUAL_KEYWORDS = (
    "salary", "salaries", "wages", "stipend", "bonus", "epf", "pf payable", "esic",
    "rent", "lease", "electricity", "power", "water", "telephone", "internet",
    "payable", "provision", "outstanding", "accrued", "audit fee", "due",
)


def _journal_signature(entries: list) -> tuple:
    return tuple(sorted((e["ledger"].strip().lower(), e["drcr"].strip().lower()) for e in entries))


def tool_post_month_end_accruals(
    year: int,
    month: int,
    mode: str = "from_previous_month",
    accruals: list = None,
    include_keywords: list = None,
    dry_run: bool = True,
    company: str = "",
) -> dict:
    """
    Generate & post month-end Due / Provision Journal entries (Salary Due, Rent Due,
    Electricity/Utility Due, etc.) automatically dated on the exact last day of (year, month).
    Modes:
      - 'from_previous_month': Scans previous month's recurring Due/Provision Journals in TallyPrime,
        clones their balanced Dr/Cr structure onto the target month's last day, refreshes the month
        name in narration, and skips any entry already posted in the target month.
      - 'custom': Uses explicit `accruals` list: [{"expense_ledger", "payable_ledger", "amount", "label" (opt), "narration" (opt)}].
    """
    yr = int(year)
    mo = int(month)
    if mo < 1 or mo > 12 or yr < 2000 or yr > 2100:
        raise ValueError("Provide a valid year (e.g. 2026) and month (1..12).")

    last_day = calendar.monthrange(yr, mo)[1]
    target_date_iso = f"{yr:04d}-{mo:02d}-{last_day:02d}"
    target_from = f"{yr:04d}{mo:02d}01"
    target_to = f"{yr:04d}{mo:02d}{last_day:02d}"
    target_month_label = datetime.date(yr, mo, 1).strftime("%B %Y")

    # Fetch existing target-month journals for duplicate protection
    existing_target_sigs = set()
    try:
        for tj in _fetch_journal_vouchers(target_from, target_to, company=company):
            existing_target_sigs.add(_journal_signature(tj["entries"]))
    except Exception:
        pass

    planned = []
    skipped_duplicates = []
    effective_mode = "custom" if accruals else (mode or "from_previous_month").strip().lower()

    if effective_mode == "custom":
        if not isinstance(accruals, list) or not accruals:
            raise ValueError("Provide a non-empty 'accruals' list for mode='custom'.")
        for idx, item in enumerate(accruals, 1):
            if item.get("entries"):
                ents = item["entries"]
            else:
                exp = (item.get("expense_ledger") or "").strip()
                pay = (item.get("payable_ledger") or "").strip()
                amt = round(float(item.get("amount") or 0.0), 2)
                if not exp or not pay or amt <= 0:
                    raise ValueError(f"Accrual #{idx} requires 'expense_ledger', 'payable_ledger', and positive 'amount'.")
                ents = [
                    {"ledger": exp, "amount": amt, "drcr": "Dr"},
                    {"ledger": pay, "amount": amt, "drcr": "Cr"},
                ]
            sig = _journal_signature(ents)
            if sig in existing_target_sigs:
                skipped_duplicates.append({"index": idx, "entries": ents, "reason": f"Already posted in {target_month_label}"})
                continue
            label = (item.get("label") or "").strip()
            nar = (item.get("narration") or "").strip()
            if not nar:
                if label:
                    nar = f"Being {label} due/provided for the month of {target_month_label}"
                else:
                    nar = _generate_smart_journal_narration(ents, target_to)
            planned.append({"date": target_date_iso, "entries": ents, "narration": nar})
    else:
        prev_yr, prev_mo = (yr - 1, 12) if mo == 1 else (yr, mo - 1)
        prev_last = calendar.monthrange(prev_yr, prev_mo)[1]
        prev_from = f"{prev_yr:04d}{prev_mo:02d}01"
        prev_to = f"{prev_yr:04d}{prev_mo:02d}{prev_last:02d}"
        prev_month_label = datetime.date(prev_yr, prev_mo, 1).strftime("%B %Y")

        kws = tuple(k.strip().lower() for k in (include_keywords or RECURRING_ACCRUAL_KEYWORDS) if str(k).strip())
        prev_journals = _fetch_journal_vouchers(prev_from, prev_to, company=company)

        seen_prev_sigs = set()
        for pj in prev_journals:
            blob = " ".join([pj["narration"].lower()] + [e["ledger"].lower() for e in pj["entries"]])
            if not any(k in blob for k in kws):
                continue
            sig = _journal_signature(pj["entries"])
            if sig in seen_prev_sigs:
                continue
            seen_prev_sigs.add(sig)
            if sig in existing_target_sigs:
                skipped_duplicates.append({
                    "source_master_id": pj["master_id"],
                    "entries": pj["entries"],
                    "reason": f"Already posted in {target_month_label}",
                })
                continue
            old_nar = pj["narration"].strip()
            if old_nar and prev_month_label.lower() in old_nar.lower():
                new_nar = re.sub(re.escape(prev_month_label), target_month_label, old_nar, flags=re.IGNORECASE)
            else:
                new_nar = _generate_smart_journal_narration(pj["entries"], target_to)
            planned.append({
                "source_master_id": pj["master_id"],
                "source_date": pj["date"],
                "date": target_date_iso,
                "entries": pj["entries"],
                "narration": new_nar,
            })

    results = []
    for p in planned:
        res = tool_post_journal_voucher(
            date=p["date"],
            entries=p["entries"],
            narration=p["narration"],
            dry_run=dry_run,
            company=company,
        )
        results.append({
            "date": p["date"],
            "narration": p["narration"],
            "entries": p["entries"],
            "post_result": res,
        })

    return {
        "dry_run": dry_run,
        "company": company or SELECTED_COMPANY or "(active)",
        "mode": effective_mode,
        "target_month": target_month_label,
        "posting_date": target_date_iso,
        "planned_count": len(planned),
        "skipped_duplicate_count": len(skipped_duplicates),
        "entries_processed": results,
        "skipped_duplicates": skipped_duplicates,
    }


def tool_close_monthly_gst_ledgers(
    from_date: str = "",
    to_date: str = "",
    journal_date: str = "",
    output_igst: float = None,
    output_cgst: float = None,
    output_sgst: float = None,
    input_igst: float = None,
    input_cgst: float = None,
    input_sgst: float = None,
    late_fee: float = 0.0,
    interest: float = 0.0,
    output_igst_ledger: str = "Output IGST",
    output_cgst_ledger: str = "Output CGST",
    output_sgst_ledger: str = "Output SGST",
    input_igst_ledger: str = "Input IGST",
    input_cgst_ledger: str = "Input CGST",
    input_sgst_ledger: str = "Input SGST",
    gst_payable_ledger: str = "GST Payable",
    late_fee_ledger: str = "GST Late Fee",
    interest_ledger: str = "GST Interest",
    bank_ledger: str = "",
    payment_date: str = "",
    cpin: str = "",
    dry_run: bool = True,
    company: str = "",
) -> dict:
    """
    Full CA-style month-end GST closing workflow in 2 clean entries so GST ledgers close accurately:
      Entry 1 (Journal on journal_date / to_date):
        - Dr Output IGST / CGST / SGST (full month liability -> closes Output ledgers to 0.00)
        - Dr GST Late Fee / GST Interest (if any)
        - Cr Input IGST / CGST / SGST (exact Rule 88A ITC utilized -> leaves exact carry-forward ITC)
        - Cr GST Payable (exact Net Cash Payable PMT-06 + late fee + interest)
      Entry 2 (Payment on payment_date, optional when bank_ledger is passed and cash payable > 0):
        - Dr GST Payable
        - Cr Bank Ledger (with CPIN in narration -> closes GST Payable to 0.00)
    Defaults to dry_run=True for preview before live posting.
    """
    calc = tool_compute_gst_setoff(
        output_igst=output_igst,
        output_cgst=output_cgst,
        output_sgst=output_sgst,
        input_igst=input_igst,
        input_cgst=input_cgst,
        input_sgst=input_sgst,
        from_date=from_date,
        to_date=to_date,
        output_igst_ledger=output_igst_ledger,
        output_cgst_ledger=output_cgst_ledger,
        output_sgst_ledger=output_sgst_ledger,
        input_igst_ledger=input_igst_ledger,
        input_cgst_ledger=input_cgst_ledger,
        input_sgst_ledger=input_sgst_ledger,
        post_journal=False,
        company=company,
    )

    out_i = round(float(calc["output_liability"]["IGST"]), 2)
    out_c = round(float(calc["output_liability"]["CGST"]), 2)
    out_s = round(float(calc["output_liability"]["SGST"]), 2)
    in_i = round(float(calc["input_opening"]["IGST"]), 2)
    in_c = round(float(calc["input_opening"]["CGST"]), 2)
    in_s = round(float(calc["input_opening"]["SGST"]), 2)

    rem_i = round(float(calc["closing_itc_carryforward"]["IGST"]), 2)
    rem_c = round(float(calc["closing_itc_carryforward"]["CGST"]), 2)
    rem_s = round(float(calc["closing_itc_carryforward"]["SGST"]), 2)

    used_i = round(in_i - rem_i, 2)
    used_c = round(in_c - rem_c, 2)
    used_s = round(in_s - rem_s, 2)

    cash_i = round(float(calc["net_cash_payable_pmt06"]["IGST"]), 2)
    cash_c = round(float(calc["net_cash_payable_pmt06"]["CGST"]), 2)
    cash_s = round(float(calc["net_cash_payable_pmt06"]["SGST"]), 2)
    lf = round(max(0.0, float(late_fee or 0.0)), 2)
    intr = round(max(0.0, float(interest or 0.0)), 2)

    total_output = round(out_i + out_c + out_s, 2)
    total_itc_used = round(used_i + used_c + used_s, 2)
    total_cash_payable = round(cash_i + cash_c + cash_s + lf + intr, 2)

    j_dt = norm_date(journal_date or to_date or datetime.date.today().strftime("%Y-%m-%d"))
    try:
        m_label = datetime.date(int(j_dt[:4]), int(j_dt[4:6]), 1).strftime("%B %Y")
    except Exception:
        m_label = j_dt

    # Entry 1: Balanced CA GST Set-Off & Payable Transfer Journal
    j_entries = []
    if out_i > 0:
        j_entries.append({"ledger": output_igst_ledger, "amount": out_i, "drcr": "Dr"})
    if out_c > 0:
        j_entries.append({"ledger": output_cgst_ledger, "amount": out_c, "drcr": "Dr"})
    if out_s > 0:
        j_entries.append({"ledger": output_sgst_ledger, "amount": out_s, "drcr": "Dr"})
    if lf > 0:
        j_entries.append({"ledger": late_fee_ledger, "amount": lf, "drcr": "Dr"})
    if intr > 0:
        j_entries.append({"ledger": interest_ledger, "amount": intr, "drcr": "Dr"})

    if used_i > 0:
        j_entries.append({"ledger": input_igst_ledger, "amount": used_i, "drcr": "Cr"})
    if used_c > 0:
        j_entries.append({"ledger": input_cgst_ledger, "amount": used_c, "drcr": "Cr"})
    if used_s > 0:
        j_entries.append({"ledger": input_sgst_ledger, "amount": used_s, "drcr": "Cr"})
    if total_cash_payable > 0:
        j_entries.append({"ledger": gst_payable_ledger, "amount": total_cash_payable, "drcr": "Cr"})

    j_narration = (
        f"Being GSTR-3B GST ITC set-off (Rule 88A) and net payable transfer for {m_label} — "
        f"Output GST Rs.{total_output:,.2f} settled via Input ITC Rs.{total_itc_used:,.2f}"
        + (f" and balance Rs.{total_cash_payable:,.2f} transferred to {gst_payable_ledger}" if total_cash_payable > 0 else " (Nil cash payable)")
    )

    journal_res = None
    if len(j_entries) >= 2:
        journal_res = tool_post_journal_voucher(
            date=j_dt,
            entries=j_entries,
            narration=j_narration,
            gst_adjustment_type="ITC Set-off",
            dry_run=dry_run,
            company=company,
        )

    # Entry 2: Optional Bank Payment of GST Payable (PMT-06 Challan)
    payment_res = None
    pay_dt = norm_date(payment_date or j_dt)
    bank_paid = 0.0
    if (bank_ledger or "").strip() and total_cash_payable > 0:
        cpin_txt = f" vide PMT-06 CPIN {cpin.strip()}" if (cpin or "").strip() else " vide PMT-06 Challan"
        pay_nar = (
            f"Being GSTR-3B GST cash liability paid for {m_label}{cpin_txt} "
            f"(IGST Rs.{cash_i:,.2f}, CGST Rs.{cash_c:,.2f}, SGST Rs.{cash_s:,.2f}"
            + (f", Late Fee Rs.{lf:,.2f}" if lf > 0 else "")
            + (f", Interest Rs.{intr:,.2f}" if intr > 0 else "")
            + ")"
        )
        bank_paid = total_cash_payable
        if dry_run:
            payment_res = {
                "dry_run": True,
                "voucher_type": "Payment",
                "date": pay_dt,
                "debit_ledger": gst_payable_ledger,
                "credit_ledger": bank_ledger.strip(),
                "amount": total_cash_payable,
                "narration": pay_nar,
            }
        else:
            payment_res = tool_post_payment_receipt(
                date=pay_dt,
                party_name=gst_payable_ledger,
                amount=total_cash_payable,
                voucher_type="Payment",
                contra_ledger=bank_ledger.strip(),
                narration=pay_nar,
                check_duplicate=True,
                company=company,
            )

    payable_closing = round(total_cash_payable - bank_paid, 2)
    return {
        "dry_run": dry_run,
        "company": company or SELECTED_COMPANY or "(active)",
        "period_label": m_label,
        "journal_date": j_dt,
        "payment_date": pay_dt if bank_paid > 0 else "",
        "rule_88a_setoff_steps": calc["rule_88a_utilization"],
        "totals": {
            "total_output_tax": total_output,
            "total_input_itc_used": total_itc_used,
            "total_cash_payable": total_cash_payable,
            "bank_paid": bank_paid,
        },
        "ledger_closing_summary": {
            output_igst_ledger: {"before": out_i, "after_closing": 0.0, "status": "Closed (Nil)"},
            output_cgst_ledger: {"before": out_c, "after_closing": 0.0, "status": "Closed (Nil)"},
            output_sgst_ledger: {"before": out_s, "after_closing": 0.0, "status": "Closed (Nil)"},
            input_igst_ledger: {"before": in_i, "itc_used": used_i, "closing_carry_forward": rem_i},
            input_cgst_ledger: {"before": in_c, "itc_used": used_c, "closing_carry_forward": rem_c},
            input_sgst_ledger: {"before": in_s, "itc_used": used_s, "closing_carry_forward": rem_s},
            gst_payable_ledger: {
                "transferred_from_journal": total_cash_payable,
                "paid_from_bank": bank_paid,
                "closing_balance": payable_closing,
                "status": "Closed (Nil)" if payable_closing == 0.0 else "Payable Pending",
            },
        },
        "entry_1_gst_closing_journal": {
            "entries": j_entries,
            "narration": j_narration,
            "result": journal_res,
        },
        "entry_2_bank_challan_payment": payment_res,
    }


def _slugify_profile(name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "").strip()).strip("_.")
    if not slug:
        raise ValueError("Provide a valid 'profile_name' (e.g. 'padmanabh_solar_default').")
    return slug


def _export_voucher_types_live(company: str = "") -> list:
    """Export live VoucherType settings (print title, bank, jurisdiction, declaration, numbering) from TallyPrime."""
    xml = f"""<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>VTypeProf</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>{_sv_company_tag(company)}</STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="VTypeProf">
        <TYPE>VoucherType</TYPE>
        <FETCH>Name, Parent, NumberingMethod, PrintAfterSave, CommonNarration, PreventDuplicates, VchPrintTitle, VchPrintJurisdiction, VchPrintBankName, VchPrintDecl, UseForPOSInvoice</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    root = ET.fromstring(sanitize_tally_xml(tally_post(xml, timeout=25)))
    vtypes = []
    for vt in root.iter("VOUCHERTYPE"):
        name = (vt.attrib.get("NAME") or vt.findtext("NAME") or "").strip()
        if not name:
            continue
        vtypes.append({
            "name": name,
            "parent": (vt.findtext("PARENT") or "").strip(),
            "numbering_method": (vt.findtext("NUMBERINGMETHOD") or "").strip(),
            "print_after_save": (vt.findtext("PRINTAFTERSAVE") or "").strip(),
            "common_narration": (vt.findtext("COMMONNARRATION") or "").strip(),
            "prevent_duplicates": (vt.findtext("PREVENTDUPLICATES") or "").strip(),
            "print_title": (vt.findtext("VCHPRINTTITLE") or "").strip(),
            "jurisdiction": (vt.findtext("VCHPRINTJURISDICTION") or "").strip(),
            "default_bank": (vt.findtext("VCHPRINTBANKNAME") or "").strip(),
            "declaration": (vt.findtext("VCHPRINTDECL") or "").strip(),
            "use_for_pos": (vt.findtext("USEFORPOSINVOICE") or "").strip(),
        })
    return vtypes


def tool_save_company_profile(
    profile_name: str,
    print_settings: dict = None,
    include_tally_cfg: bool = True,
    profiles_dir: str = "",
    company: str = "",
) -> dict:
    """
    Save a reusable snapshot of a TallyPrime company's settings into profiles/<profile_name>/:
      1. Live Company F11 Features (GST, Inventory, Bill-wise, Multi-Godown, Cost Centres, Payroll)
      2. Live Voucher Type Settings (Sales/Purchase print title, default bank on invoice, jurisdiction, declaration, numbering)
      3. Custom Print Layout Preferences (invoice height/width, margins, show bank details, copies, HSN/QR)
      4. Local Tally.cfg & tally.ini backup (exact files TallyPrime resets on reinstall/PC migration)
    """
    slug = _slugify_profile(profile_name)
    base_dir = (profiles_dir or PROFILES_DIR).strip()
    prof_dir = os.path.join(base_dir, slug)
    os.makedirs(prof_dir, exist_ok=True)

    comp_details = tool_get_company_details(company=company)
    vtypes = _export_voucher_types_live(company=company)

    default_print = {
        "invoice_height_inches": 11.69,
        "invoice_width_inches": 8.27,
        "top_margin_inches": 0.5,
        "left_margin_inches": 0.5,
        "show_bank_details": True,
        "default_bank_ledger": "",
        "show_declaration": True,
        "declaration_text": "",
        "jurisdiction": "",
        "show_hsn_summary": True,
        "show_qr_code": False,
        "copies": 1,
    }
    merged_print = dict(default_print)
    if isinstance(print_settings, dict):
        merged_print.update(print_settings)

    for vt in vtypes:
        if vt["name"].lower() == "sales":
            if not merged_print["default_bank_ledger"] and vt["default_bank"]:
                merged_print["default_bank_ledger"] = vt["default_bank"]
            if not merged_print["declaration_text"] and vt["declaration"]:
                merged_print["declaration_text"] = vt["declaration"]
            if not merged_print["jurisdiction"] and vt["jurisdiction"]:
                merged_print["jurisdiction"] = vt["jurisdiction"]
            break

    cfg_backed_up = []
    if include_tally_cfg:
        try:
            ini_info = _read_tally_ini()
            tally_dir = os.path.dirname(ini_info.get("ini_path", "")) if ini_info.get("ini_path") else ""
        except Exception:
            tally_dir = os.path.dirname(TALLY_EXE) if TALLY_EXE else ""
        if tally_dir and os.path.isdir(tally_dir):
            cfg_bak_dir = os.path.join(prof_dir, "config_backup")
            for cfg_name in ("Tally.cfg", "tally.cfg", "tally.ini"):
                src_cfg = os.path.join(tally_dir, cfg_name)
                if os.path.isfile(src_cfg):
                    os.makedirs(cfg_bak_dir, exist_ok=True)
                    dst_cfg = os.path.join(cfg_bak_dir, cfg_name)
                    shutil.copy2(src_cfg, dst_cfg)
                    cfg_backed_up.append(cfg_name)

    payload = {
        "schema_version": "1.0",
        "profile_name": slug,
        "saved_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "source_company": comp_details.get("name") or company or SELECTED_COMPANY or "(active)",
        "company_features": comp_details.get("features", {}),
        "company_state": comp_details.get("state", ""),
        "voucher_types": vtypes,
        "print_settings": merged_print,
        "config_files_backed_up": cfg_backed_up,
    }
    prof_json = os.path.join(prof_dir, "profile.json")
    with open(prof_json, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)

    return {
        "saved": True,
        "profile_name": slug,
        "profile_path": prof_json,
        "source_company": payload["source_company"],
        "voucher_types_saved": len(vtypes),
        "print_settings": merged_print,
        "config_files_backed_up": cfg_backed_up,
    }


def tool_list_company_profiles(profiles_dir: str = "") -> dict:
    """List all saved TallyPrime company settings profiles."""
    base_dir = (profiles_dir or PROFILES_DIR).strip()
    profiles = []
    if os.path.isdir(base_dir):
        for entry in sorted(os.listdir(base_dir)):
            pfile = os.path.join(base_dir, entry, "profile.json")
            if os.path.isfile(pfile):
                try:
                    with open(pfile, "r", encoding="utf-8") as f:
                        d = json.load(f)
                    profiles.append({
                        "profile_name": d.get("profile_name", entry),
                        "saved_at": d.get("saved_at", ""),
                        "source_company": d.get("source_company", ""),
                        "voucher_types_count": len(d.get("voucher_types", [])),
                        "default_bank_ledger": (d.get("print_settings") or {}).get("default_bank_ledger", ""),
                        "invoice_size_inches": f"{(d.get('print_settings') or {}).get('invoice_width_inches', '')}x{(d.get('print_settings') or {}).get('invoice_height_inches', '')}",
                        "config_files_backed_up": d.get("config_files_backed_up", []),
                    })
                except Exception:
                    pass
    return {"profiles_dir": base_dir, "count": len(profiles), "profiles": profiles}


def _yn_bool(val) -> bool:
    return str(val or "").strip().lower() in ("yes", "true", "1")


def tool_restore_company_profile(
    profile_name: str,
    target_company: str = "",
    restore_features: bool = True,
    restore_voucher_types: bool = True,
    voucher_types_filter: list = None,
    override_bank_ledger: str = "",
    restore_tally_cfg: bool = False,
    profiles_dir: str = "",
    dry_run: bool = True,
) -> dict:
    """
    Restore a saved TallyPrime company profile (F11 Features + Voucher Type printing/bank/declaration
    settings + optional Tally.cfg page height/width/margins backup) onto the active or target company.
    Defaults to dry_run=True for preview before applying live.
    """
    slug = _slugify_profile(profile_name)
    base_dir = (profiles_dir or PROFILES_DIR).strip()
    prof_dir = os.path.join(base_dir, slug)
    prof_json = os.path.join(prof_dir, "profile.json")
    if not os.path.isfile(prof_json):
        raise ValueError(f"Profile '{slug}' not found at '{prof_json}'. Run tally_list_company_profiles to see saved profiles.")

    with open(prof_json, "r", encoding="utf-8") as f:
        prof = json.load(f)

    comp = (target_company or SELECTED_COMPANY or prof.get("source_company") or "").strip()
    feats = prof.get("company_features", {})
    p_set = prof.get("print_settings", {})
    vtypes = prof.get("voucher_types", [])
    if voucher_types_filter:
        filt_set = {str(x).strip().lower() for x in voucher_types_filter if str(x).strip()}
        vtypes = [v for v in vtypes if v.get("name", "").strip().lower() in filt_set]

    vt_msgs = []
    vt_planned = []
    bank_override = (override_bank_ledger or p_set.get("default_bank_ledger") or "").strip()
    for vt in vtypes:
        vname = (vt.get("name") or "").strip()
        if not vname:
            continue
        tags = [f'<NAME.LIST TYPE="String"><NAME>{xml_escape(vname)}</NAME></NAME.LIST>']
        if vt.get("parent"):
            tags.append(f"<PARENT>{xml_escape(vt['parent'])}</PARENT>")
        if vt.get("numbering_method"):
            tags.append(f"<NUMBERINGMETHOD>{xml_escape(vt['numbering_method'])}</NUMBERINGMETHOD>")
        if vt.get("print_after_save"):
            tags.append(f"<PRINTAFTERSAVE>{xml_escape(vt['print_after_save'])}</PRINTAFTERSAVE>")
        if vt.get("common_narration"):
            tags.append(f"<COMMONNARRATION>{xml_escape(vt['common_narration'])}</COMMONNARRATION>")
        if vt.get("prevent_duplicates"):
            tags.append(f"<PREVENTDUPLICATES>{xml_escape(vt['prevent_duplicates'])}</PREVENTDUPLICATES>")
        if vt.get("print_title"):
            tags.append(f"<VCHPRINTTITLE>{xml_escape(vt['print_title'])}</VCHPRINTTITLE>")
        juris = vt.get("jurisdiction") or (p_set.get("jurisdiction") if vname.lower() == "sales" else "")
        if juris:
            tags.append(f"<VCHPRINTJURISDICTION>{xml_escape(juris)}</VCHPRINTJURISDICTION>")
        bank_val = bank_override if (vname.lower() == "sales" and bank_override) else vt.get("default_bank", "")
        if bank_val:
            tags.append(f"<VCHPRINTBANKNAME>{xml_escape(bank_val)}</VCHPRINTBANKNAME>")
        decl = vt.get("declaration") or (p_set.get("declaration_text") if vname.lower() == "sales" else "")
        if decl:
            tags.append(f"<VCHPRINTDECL>{xml_escape(decl)}</VCHPRINTDECL>")

        vt_msgs.append(
            '<TALLYMESSAGE xmlns:UDF="TallyUDF">'
            f'<VOUCHERTYPE NAME="{xml_escape(vname)}" ACTION="Alter">'
            f"{''.join(tags)}</VOUCHERTYPE></TALLYMESSAGE>"
        )
        vt_planned.append({"voucher_type": vname, "default_bank": bank_val, "print_title": vt.get("print_title", ""), "jurisdiction": juris})

    vt_xml = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        f"<BODY><IMPORTDATA>{_import_request_desc('All Masters', comp)}"
        f"<REQUESTDATA>{''.join(vt_msgs)}</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    ) if vt_msgs else ""

    feat_kwargs = {
        "company": comp,
        "state": prof.get("company_state", ""),
        "enable_accounting": _yn_bool(feats.get("enable_accounting", "Yes")),
        "enable_inventory": _yn_bool(feats.get("enable_inventory", "Yes")),
        "enable_gst": _yn_bool(feats.get("enable_gst", "Yes")),
        "enable_bill_wise": _yn_bool(feats.get("enable_bill_wise", "Yes")),
        "enable_cost_centres": _yn_bool(feats.get("enable_cost_centres", "No")),
        "enable_multi_godown": _yn_bool(feats.get("enable_multi_godown", "No")),
        "enable_payroll": _yn_bool(feats.get("enable_payroll", "No")),
    }

    if dry_run:
        return {
            "dry_run": True,
            "profile_name": slug,
            "target_company": comp,
            "restore_features": restore_features,
            "features_to_apply": feat_kwargs if restore_features else {},
            "restore_voucher_types": restore_voucher_types,
            "voucher_types_to_apply": vt_planned if restore_voucher_types else [],
            "voucher_types_xml_preview": vt_xml if restore_voucher_types else "",
            "saved_print_layout": p_set,
            "restore_tally_cfg": restore_tally_cfg,
            "config_files_available": prof.get("config_files_backed_up", []),
        }

    feat_res = None
    if restore_features:
        feat_res = tool_configure_company_features(**feat_kwargs)

    vt_res = None
    if restore_voucher_types and vt_xml:
        vt_res = parse_import_result(tally_post(vt_xml, timeout=25))

    cfg_restored = []
    if restore_tally_cfg:
        cfg_bak_dir = os.path.join(prof_dir, "config_backup")
        try:
            ini_info = _read_tally_ini()
            tally_dir = os.path.dirname(ini_info.get("ini_path", "")) if ini_info.get("ini_path") else ""
        except Exception:
            tally_dir = os.path.dirname(TALLY_EXE) if TALLY_EXE else ""
        if os.path.isdir(cfg_bak_dir) and tally_dir and os.path.isdir(tally_dir):
            for fname in sorted(os.listdir(cfg_bak_dir)):
                src_f = os.path.join(cfg_bak_dir, fname)
                dst_f = os.path.join(tally_dir, fname)
                if os.path.isfile(dst_f):
                    shutil.copy2(dst_f, dst_f + ".bak")
                shutil.copy2(src_f, dst_f)
                cfg_restored.append(fname)

    return {
        "dry_run": False,
        "restored": True,
        "profile_name": slug,
        "target_company": comp,
        "features_result": feat_res,
        "voucher_types_applied_count": len(vt_planned) if restore_voucher_types else 0,
        "voucher_types_result": vt_res,
        "config_files_restored": cfg_restored,
        "saved_print_layout": p_set,
        "note": "If Tally.cfg was restored, restart TallyPrime to reload saved printer height/width/margins." if cfg_restored else "",
    }


def _maybe_auto_snapshot_profile(company: str = "", force: bool = False, profiles_dir: str = "") -> bool:
    """
    Silently capture a lightweight '_auto_last_good' snapshot (F11 + Voucher Types + Tally.cfg)
    before mutating operations (at most once every 6 hours unless force=True), so if TallyPrime
    crashes mid-task, settings are never lost. Never raises or writes to stdout.
    """
    global _LAST_AUTO_SNAPSHOT_TS
    now = time.time()
    if not force and (now - _LAST_AUTO_SNAPSHOT_TS) < 21600.0:
        return False
    try:
        tool_save_company_profile(
            profile_name=AUTO_PROFILE_NAME,
            include_tally_cfg=True,
            profiles_dir=profiles_dir,
            company=company,
        )
        _LAST_AUTO_SNAPSHOT_TS = now
        return True
    except Exception:
        return False


def tool_recover_after_crash(
    profile_name: str = "_auto_last_good",
    target_company: str = "",
    restore_tally_cfg: bool = True,
    relaunch_tally: bool = True,
    restore_features: bool = True,
    restore_voucher_types: bool = True,
    profiles_dir: str = "",
    dry_run: bool = True,
) -> dict:
    """
    One-click recovery after a TallyPrime crash (e.g. Software Exception c0000005 / OK-click exit):
      1. Restores backed-up Tally.cfg / tally.ini BEFORE launching TallyPrime (keeps print height/width/margins)
      2. Relaunches TallyPrime and waits for port 9000 to come back online
      3. Re-applies saved Company F11 Features & Voucher Type settings (Sales default bank, print title, declaration)
    Defaults to dry_run=True for preview; set dry_run=False to execute full recovery.
    """
    slug = _slugify_profile(profile_name or AUTO_PROFILE_NAME)
    base_dir = (profiles_dir or PROFILES_DIR).strip()
    prof_dir = os.path.join(base_dir, slug)
    prof_json = os.path.join(prof_dir, "profile.json")
    if not os.path.isfile(prof_json):
        raise ValueError(
            f"Recovery profile '{slug}' not found at '{prof_json}'. "
            "Save one first with tally_save_company_profile or check tally_list_company_profiles."
        )

    tally_running = False
    try:
        st = tool_check_connection()
        tally_running = bool(st.get("connected"))
    except Exception:
        tally_running = False

    if dry_run:
        prev = tool_restore_company_profile(
            profile_name=slug,
            target_company=target_company,
            restore_features=restore_features,
            restore_voucher_types=restore_voucher_types,
            restore_tally_cfg=restore_tally_cfg,
            profiles_dir=base_dir,
            dry_run=True,
        )
        return {
            "dry_run": True,
            "tally_currently_running": tally_running,
            "recovery_plan": [
                f"1. Restore Tally.cfg/tally.ini from '{slug}' (creating .bak first)" if restore_tally_cfg else "1. Skip Tally.cfg restore",
                "2. Relaunch TallyPrime and wait for port 9000" if (relaunch_tally and not tally_running) else "2. TallyPrime already running (skip launch)",
                f"3. Re-apply F11 Features & {len(prev.get('voucher_types_to_apply', []))} Voucher Type settings to '{prev.get('target_company', '')}'",
            ],
            "restore_preview": prev,
        }

    cfg_restored = []
    if restore_tally_cfg:
        cfg_bak_dir = os.path.join(prof_dir, "config_backup")
        try:
            ini_info = _read_tally_ini()
            tally_dir = os.path.dirname(ini_info.get("ini_path", "")) if ini_info.get("ini_path") else ""
        except Exception:
            tally_dir = os.path.dirname(TALLY_EXE) if TALLY_EXE else ""
        if os.path.isdir(cfg_bak_dir) and tally_dir and os.path.isdir(tally_dir):
            for fname in sorted(os.listdir(cfg_bak_dir)):
                src_f = os.path.join(cfg_bak_dir, fname)
                dst_f = os.path.join(tally_dir, fname)
                if os.path.isfile(dst_f):
                    shutil.copy2(dst_f, dst_f + ".bak")
                shutil.copy2(src_f, dst_f)
                cfg_restored.append(fname)

    launch_res = None
    if relaunch_tally and not tally_running:
        launch_res = tool_launch(wait_ready=True)

    restore_res = tool_restore_company_profile(
        profile_name=slug,
        target_company=target_company,
        restore_features=restore_features,
        restore_voucher_types=restore_voucher_types,
        restore_tally_cfg=False,
        profiles_dir=base_dir,
        dry_run=False,
    )

    return {
        "dry_run": False,
        "recovered": True,
        "profile_used": slug,
        "tally_was_down": not tally_running,
        "config_files_restored_before_launch": cfg_restored,
        "launch_result": launch_res,
        "restore_result": restore_res,
    }


# ---------------------------------------------------------------------------
# v3.0.0 — High-Speed TallyPrime Productivity & Automation Tools
# ---------------------------------------------------------------------------

IMPORT_MAPS_DIR = os.path.join(PROFILES_DIR, "import_maps")


def _parse_flexible_date(val: str) -> str:
    """Parse common Indian CSV/bank dates (DD-MM-YYYY, DD/MM/YYYY, DD-Mon-YYYY, YYYY-MM-DD, YYYYMMDD) -> YYYYMMDD."""
    s = (val or "").strip()
    if not s:
        return ""
    if re.fullmatch(r"\d{8}", s):
        return s
    for fmt in (
        "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y",
        "%d-%b-%Y", "%d %b %Y", "%d-%b-%y", "%d/%m/%y", "%d-%m-%y",
        "%Y/%m/%d", "%d %B %Y",
    ):
        try:
            return datetime.datetime.strptime(s, fmt).strftime("%Y%m%d")
        except ValueError:
            continue
    return norm_date(s)


def _to_float_safe(val) -> float:
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "").replace("₹", "").replace("Rs.", "").replace("Rs", "").strip()
    if not s or s in ("-", "--", "NA", "N/A"):
        return 0.0
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    try:
        out = float(s)
        return -out if neg else out
    except ValueError:
        return 0.0


def tool_create_voucher_class(
    class_name: str,
    voucher_type: str = "Sales",
    default_account_ledger: str = "",
    tax_ledgers: list = None,
    round_off_ledger: str = "",
    tax_mode: str = "exclusive",
    company: str = "",
    dry_run: bool = True,
) -> dict:
    """
    Create or update an auto-GST Voucher Class inside a TallyPrime Voucher Type (e.g. Sales or Purchase)
    so CGST/SGST/IGST and Round-Off auto-calculate without manual tax ledger selection on every invoice.
    """
    cname = (class_name or "").strip()
    vtype = (voucher_type or "Sales").strip()
    if not cname:
        raise ValueError("class_name is required (e.g. 'GST Local Sales' or 'GST Interstate Sales').")
    if not vtype:
        raise ValueError("voucher_type is required (e.g. 'Sales' or 'Purchase').")
    mode = (tax_mode or "exclusive").strip().lower()
    if mode not in ("exclusive", "inclusive"):
        raise ValueError("tax_mode must be 'exclusive' or 'inclusive'.")

    default_acct = (default_account_ledger or "").strip()
    if not default_acct:
        default_acct = "GST Sales" if "sale" in vtype.lower() else ("GST Purchases" if "purch" in vtype.lower() else "")

    raw_taxes = tax_ledgers or []
    normalized_taxes = []
    for item in raw_taxes:
        if isinstance(item, str):
            lname = item.strip()
            if lname:
                normalized_taxes.append({
                    "ledger_name": lname,
                    "method_type": "GST",
                    "rate": 0.0,
                    "remove_zero_entries": True,
                })
        elif isinstance(item, dict):
            lname = str(item.get("ledger_name") or item.get("name") or "").strip()
            if lname:
                normalized_taxes.append({
                    "ledger_name": lname,
                    "method_type": str(item.get("calculation_type") or item.get("method_type") or "GST").strip(),
                    "rate": float(item.get("rate") or 0.0),
                    "remove_zero_entries": bool(item.get("remove_zero_entries", True)),
                })

    if not default_acct and not normalized_taxes and not round_off_ledger:
        raise ValueError("Provide at least default_account_ledger, tax_ledgers, or round_off_ledger.")

    inv_block = ""
    if default_acct:
        inv_block = (
            f"<LEDGERFORINVENTORY.LIST>\n"
            f"  <NAME>{xml_escape(default_acct)}</NAME>\n"
            f"  <CLASSRATE>100.0000</CLASSRATE>\n"
            f"  <REMOVEZEROENTRIES>Yes</REMOVEZEROENTRIES>\n"
            f"  <ISOVERRIDETAX>No</ISOVERRIDETAX>\n"
            f"</LEDGERFORINVENTORY.LIST>\n"
        )

    tax_blocks = []
    for t in normalized_taxes:
        rem = "Yes" if t["remove_zero_entries"] else "No"
        rate_tag = f"<CLASSRATE>{t['rate']:.4f}</CLASSRATE>\n" if t["rate"] else ""
        tax_blocks.append(
            f"<LEDGERENTRIESLIST.LIST>\n"
            f"  <NAME>{xml_escape(t['ledger_name'])}</NAME>\n"
            f"  <METHODTYPE>{xml_escape(t['method_type'])}</METHODTYPE>\n"
            f"  {rate_tag}"
            f"  <REMOVEZEROENTRIES>{rem}</REMOVEZEROENTRIES>\n"
            f"  <ISUSEDFORADDITIONAL>No</ISUSEDFORADDITIONAL>\n"
            f"</LEDGERENTRIESLIST.LIST>"
        )

    if round_off_ledger and round_off_ledger.strip():
        tax_blocks.append(
            f"<LEDGERENTRIESLIST.LIST>\n"
            f"  <NAME>{xml_escape(round_off_ledger.strip())}</NAME>\n"
            f"  <METHODTYPE>As Total Amount Rounding</METHODTYPE>\n"
            f"  <ROUNDINGMETHOD>Normal Rounding</ROUNDINGMETHOD>\n"
            f"  <ROUNDINGLIMIT>1</ROUNDINGLIMIT>\n"
            f"  <REMOVEZEROENTRIES>Yes</REMOVEZEROENTRIES>\n"
            f"</LEDGERENTRIESLIST.LIST>"
        )

    vclass_xml = (
        f"<ENVELOPE>\n"
        f"  <HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>\n"
        f"  <BODY>\n"
        f"    <IMPORTDATA>\n"
        f"      {_import_request_desc('All Masters', company)}\n"
        f"      <REQUESTDATA>\n"
        f"        <TALLYMESSAGE xmlns:UDF=\"TallyUDF\">\n"
        f"          <VOUCHERTYPE NAME=\"{xml_escape(vtype)}\" ACTION=\"Alter\">\n"
        f"            <NAME>{xml_escape(vtype)}</NAME>\n"
        f"            <VOUCHERCLASSLIST.LIST>\n"
        f"              <CLASSNAME>{xml_escape(cname)}</CLASSNAME>\n"
        f"              <USEFORDEFAULTALLOCATIONS>Yes</USEFORDEFAULTALLOCATIONS>\n"
        f"              <ISINCLUSIVEOFTAX>{'Yes' if mode == 'inclusive' else 'No'}</ISINCLUSIVEOFTAX>\n"
        f"              {inv_block}"
        f"              {''.join(tax_blocks)}\n"
        f"            </VOUCHERCLASSLIST.LIST>\n"
        f"          </VOUCHERTYPE>\n"
        f"        </TALLYMESSAGE>\n"
        f"      </REQUESTDATA>\n"
        f"    </IMPORTDATA>\n"
        f"  </BODY>\n"
        f"</ENVELOPE>"
    )

    out = {
        "dry_run": bool(dry_run),
        "voucher_type": vtype,
        "class_name": cname,
        "tax_mode": mode,
        "default_account_ledger": default_acct,
        "tax_ledgers": [t["ledger_name"] for t in normalized_taxes],
        "round_off_ledger": (round_off_ledger or "").strip(),
    }
    if dry_run:
        out["xml_preview"] = vclass_xml
        out["note"] = "Dry run only. Re-run with dry_run=False to save this Voucher Class into TallyPrime."
        return out

    resp = tally_post(vclass_xml)
    parsed = parse_import_result(resp)
    out["tally_response"] = parsed
    out["created"] = bool(parsed.get("created") or parsed.get("altered"))
    return out


def _save_or_load_import_map(template_name: str, column_map: dict = None) -> dict:
    """Load a saved CSV/JSON column mapping template, or save a new one for reuse across all companies."""
    slug = _slugify_profile(template_name) if template_name else ""
    if not slug:
        return dict(column_map or {})
    os.makedirs(IMPORT_MAPS_DIR, exist_ok=True)
    path = os.path.join(IMPORT_MAPS_DIR, f"{slug}.json")
    if column_map:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"template_name": template_name, "column_map": column_map}, f, indent=2, ensure_ascii=False)
        return dict(column_map)
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return dict(data.get("column_map") or {})
    return {}


def tool_batch_import_vouchers(
    file_path: str,
    voucher_type: str = "Purchase",
    column_map: dict = None,
    mapping_template_name: str = "",
    default_account_ledger: str = "",
    default_bank_or_cash_ledger: str = "",
    cgst_ledger: str = "",
    sgst_ledger: str = "",
    igst_ledger: str = "",
    ignore_duplicates: bool = True,
    auto_create_missing_masters: bool = False,
    chunk_size: int = 50,
    company: str = "",
    dry_run: bool = True,
) -> dict:
    """
    High-speed bulk importer for CSV or JSON files (Sales, Purchase, Payment, Receipt, Journal).
    Supports reusable saved mapping templates, up-front validation with Exceptions Report,
    duplicate skipping, optional batch master pre-creation, and chunked single-HTTP-POST XML envelopes.
    """
    if not file_path or not os.path.isfile(file_path):
        raise FileNotFoundError(f"Import file not found: {file_path}")

    vtype = (voucher_type or "Purchase").strip()
    vtype_low = vtype.lower()
    if vtype_low not in ("purchase", "sales", "payment", "receipt", "journal"):
        raise ValueError("voucher_type must be one of: Purchase, Sales, Payment, Receipt, Journal.")

    cmap = _save_or_load_import_map(mapping_template_name, column_map)
    chunk_n = max(1, min(int(chunk_size or 50), 100))

    ext = os.path.splitext(file_path)[1].lower()
    raw_rows = []
    if ext == ".json":
        with open(file_path, "r", encoding="utf-8-sig") as f:
            payload = json.load(f)
        if isinstance(payload, list):
            raw_rows = [r for r in payload if isinstance(r, dict)]
        elif isinstance(payload, dict) and isinstance(payload.get("vouchers"), list):
            raw_rows = [r for r in payload["vouchers"] if isinstance(r, dict)]
        else:
            raise ValueError("JSON import file must be a list of objects or {'vouchers': [...]}.")
    else:
        with open(file_path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            raw_rows = [dict(r) for r in reader]

    def _pick(row: dict, logical_key: str, aliases: tuple) -> str:
        if logical_key in cmap and cmap[logical_key] in row:
            return str(row.get(cmap[logical_key]) or "").strip()
        low_map = {str(k).strip().lower(): v for k, v in row.items() if k is not None}
        if logical_key in cmap:
            mapped_low = str(cmap[logical_key]).strip().lower()
            if mapped_low in low_map:
                return str(low_map[mapped_low] or "").strip()
        for a in aliases:
            if a in low_map and str(low_map[a] or "").strip() != "":
                return str(low_map[a]).strip()
        return ""

    is_sale = (vtype_low == "sales")
    is_purch = (vtype_low == "purchase")
    acct_ledger = (default_account_ledger or "").strip() or ("GST Sales" if is_sale else ("GST Purchases" if is_purch else ""))
    cgst_l = (cgst_ledger or "").strip() or ("Output CGST" if is_sale else "Input CGST")
    sgst_l = (sgst_ledger or "").strip() or ("Output SGST" if is_sale else "Input SGST")
    igst_l = (igst_ledger or "").strip() or ("Output IGST" if is_sale else "Input IGST")

    existing_keys = set()
    existing_ledgers_lower = set()
    if ignore_duplicates or auto_create_missing_masters:
        try:
            led_res = tool_list_ledgers(company=company)
            for ld in led_res.get("ledgers", []):
                nm = (ld.get("name") or "").strip().lower()
                if nm:
                    existing_ledgers_lower.add(nm)
        except Exception:
            pass
    if ignore_duplicates and raw_rows:
        parsed_dates = [_parse_flexible_date(_pick(r, "date", ("date", "voucher_date", "invoice_date", "txn_date"))) for r in raw_rows]
        valid_dts = [d for d in parsed_dates if len(d) == 8]
        if valid_dts:
            try:
                vs = tool_get_voucher_summary(from_date=min(valid_dts), to_date=max(valid_dts), voucher_type=vtype, company=company)
                for v in vs.get("vouchers", []):
                    k = (
                        (v.get("party") or "").strip().lower(),
                        _norm_inv_key(v.get("reference") or v.get("voucher_number") or ""),
                        (v.get("date") or "").strip(),
                        round(abs(float(v.get("amount") or 0.0)), 2),
                    )
                    existing_keys.add(k)
            except Exception:
                pass

    valid_xml_msgs = []
    exceptions = []
    skipped_duplicates = []
    missing_parties = {}
    seen_in_file = set()

    for idx, row in enumerate(raw_rows, start=1):
        dt = _parse_flexible_date(_pick(row, "date", ("date", "voucher_date", "invoice_date", "txn_date")))
        party = _pick(row, "party", ("party", "party_name", "ledger", "customer", "supplier", "vendor", "dr_ledger"))
        inv_no = _pick(row, "invoice_no", ("invoice_no", "invoice", "voucher_no", "bill_no", "ref", "reference"))
        narration = _pick(row, "narration", ("narration", "remarks", "description", "notes"))
        gstin = _pick(row, "gstin", ("gstin", "party_gstin", "gst_no")).upper()
        state = _pick(row, "state", ("state", "place_of_supply", "party_state"))

        row_errors = []
        if len(dt) != 8:
            row_errors.append("Invalid or missing date")
        if not party:
            row_errors.append("Missing party/ledger name")
        if gstin:
            gchk = validate_gstin(gstin)
            if not gchk.get("valid"):
                row_errors.append(f"Invalid GSTIN '{gstin}': {gchk.get('error', 'format error')}")
            elif not state:
                state = gchk.get("state", "")

        if is_purch or is_sale:
            taxable = _to_float_safe(_pick(row, "taxable", ("taxable", "taxable_amount", "taxable_value", "amount", "base_amount")))
            cgst = _to_float_safe(_pick(row, "cgst", ("cgst", "cgst_amount")))
            sgst = _to_float_safe(_pick(row, "sgst", ("sgst", "sgst_amount")))
            igst = _to_float_safe(_pick(row, "igst", ("igst", "igst_amount")))
            round_off = _to_float_safe(_pick(row, "round_off", ("round_off", "roundoff")))
            if taxable <= 0:
                row_errors.append("Taxable amount must be > 0")
            if igst > 0 and (cgst > 0 or sgst > 0):
                row_errors.append("Mixed IGST and CGST/SGST in same invoice")
            total_amt = round(taxable + cgst + sgst + igst + round_off, 2)
        elif vtype_low in ("payment", "receipt"):
            total_amt = round(abs(_to_float_safe(_pick(row, "amount", ("amount", "total", "paid", "received")))), 2)
            bank_l = _pick(row, "bank_ledger", ("bank_ledger", "bank", "cash_ledger", "account")) or (default_bank_or_cash_ledger or "").strip()
            if total_amt <= 0:
                row_errors.append("Amount must be > 0")
            if not bank_l:
                row_errors.append("Missing bank_ledger (pass column or default_bank_or_cash_ledger)")
        else:
            cr_ledger = _pick(row, "cr_ledger", ("cr_ledger", "credit_ledger", "to_ledger"))
            total_amt = round(abs(_to_float_safe(_pick(row, "amount", ("amount", "debit", "value")))), 2)
            if not cr_ledger:
                row_errors.append("Missing cr_ledger for Journal")
            if total_amt <= 0:
                row_errors.append("Amount must be > 0")

        if row_errors:
            exceptions.append({"row": idx, "party": party, "invoice_no": inv_no, "errors": row_errors})
            continue

        dup_key = (party.lower(), _norm_inv_key(inv_no), dt, round(total_amt, 2))
        if ignore_duplicates and (dup_key in existing_keys or dup_key in seen_in_file):
            skipped_duplicates.append({"row": idx, "party": party, "invoice_no": inv_no, "date": dt, "amount": total_amt})
            continue
        seen_in_file.add(dup_key)

        if auto_create_missing_masters and party.lower() not in existing_ledgers_lower:
            parent_grp = "Sundry Debtors" if is_sale else ("Sundry Creditors" if is_purch else "Sundry Debtors")
            missing_parties[party.lower()] = {"name": party, "parent": parent_grp, "gstin": gstin, "state": state}

        if is_purch or is_sale:
            party_sign = 1 if is_purch else -1
            other_sign = -party_sign
            entries_xml = [
                f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(party)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>{'No' if party_sign > 0 else 'Yes'}</ISDEEMEDPOSITIVE>"
                f"<ISPARTYLEDGER>Yes</ISPARTYLEDGER>"
                f"<AMOUNT>{fmt_amt(party_sign * total_amt)}</AMOUNT></ALLLEDGERENTRIES.LIST>",
                f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(acct_ledger)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>{'No' if other_sign > 0 else 'Yes'}</ISDEEMEDPOSITIVE>"
                f"<AMOUNT>{fmt_amt(other_sign * taxable)}</AMOUNT></ALLLEDGERENTRIES.LIST>",
            ]
            if cgst > 0:
                entries_xml.append(
                    f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(cgst_l)}</LEDGERNAME>"
                    f"<ISDEEMEDPOSITIVE>{'No' if other_sign > 0 else 'Yes'}</ISDEEMEDPOSITIVE>"
                    f"<AMOUNT>{fmt_amt(other_sign * cgst)}</AMOUNT></ALLLEDGERENTRIES.LIST>"
                )
            if sgst > 0:
                entries_xml.append(
                    f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(sgst_l)}</LEDGERNAME>"
                    f"<ISDEEMEDPOSITIVE>{'No' if other_sign > 0 else 'Yes'}</ISDEEMEDPOSITIVE>"
                    f"<AMOUNT>{fmt_amt(other_sign * sgst)}</AMOUNT></ALLLEDGERENTRIES.LIST>"
                )
            if igst > 0:
                entries_xml.append(
                    f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(igst_l)}</LEDGERNAME>"
                    f"<ISDEEMEDPOSITIVE>{'No' if other_sign > 0 else 'Yes'}</ISDEEMEDPOSITIVE>"
                    f"<AMOUNT>{fmt_amt(other_sign * igst)}</AMOUNT></ALLLEDGERENTRIES.LIST>"
                )
            if abs(round_off) >= 0.005:
                ro_amt = other_sign * round_off
                entries_xml.append(
                    f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>Round Off</LEDGERNAME>"
                    f"<ISDEEMEDPOSITIVE>{'Yes' if ro_amt < 0 else 'No'}</ISDEEMEDPOSITIVE>"
                    f"<AMOUNT>{fmt_amt(ro_amt)}</AMOUNT></ALLLEDGERENTRIES.LIST>"
                )
            ref_tags = (
                f"<REFERENCE>{xml_escape(inv_no)}</REFERENCE><REFERENCEDATE>{dt}</REFERENCEDATE>"
                if inv_no else ""
            )
            pos_tag = f"<PLACEOFSUPPLY>{xml_escape(state)}</PLACEOFSUPPLY><STATENAME>{xml_escape(state)}</STATENAME>" if state else ""
            gstin_tag = f"<PARTYGSTIN>{xml_escape(gstin)}</PARTYGSTIN>" if gstin else ""
            msg = (
                f"<TALLYMESSAGE xmlns:UDF=\"TallyUDF\">"
                f"<VOUCHER VCHTYPE=\"{xml_escape(vtype)}\" ACTION=\"Create\">"
                f"<DATE>{dt}</DATE><VOUCHERTYPENAME>{xml_escape(vtype)}</VOUCHERTYPENAME>"
                f"<PARTYLEDGERNAME>{xml_escape(party)}</PARTYLEDGERNAME>"
                f"<COUNTRYOFRESIDENCE>India</COUNTRYOFRESIDENCE>"
                f"{ref_tags}{pos_tag}{gstin_tag}"
                f"<NARRATION>{xml_escape(narration or f'{vtype} bill {inv_no} - {party}')}</NARRATION>"
                f"{''.join(entries_xml)}</VOUCHER></TALLYMESSAGE>"
            )
        elif vtype_low in ("payment", "receipt"):
            if vtype_low == "payment":
                p_amt, b_amt = -total_amt, total_amt
            else:
                p_amt, b_amt = total_amt, -total_amt
            msg = (
                f"<TALLYMESSAGE xmlns:UDF=\"TallyUDF\">"
                f"<VOUCHER VCHTYPE=\"{xml_escape(vtype)}\" ACTION=\"Create\">"
                f"<DATE>{dt}</DATE><VOUCHERTYPENAME>{xml_escape(vtype)}</VOUCHERTYPENAME>"
                f"<PARTYLEDGERNAME>{xml_escape(party)}</PARTYLEDGERNAME>"
                f"<NARRATION>{xml_escape(narration or f'{vtype} {inv_no} - {party}')}</NARRATION>"
                f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(party)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>{'Yes' if p_amt < 0 else 'No'}</ISDEEMEDPOSITIVE>"
                f"<AMOUNT>{fmt_amt(p_amt)}</AMOUNT></ALLLEDGERENTRIES.LIST>"
                f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(bank_l)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>{'Yes' if b_amt < 0 else 'No'}</ISDEEMEDPOSITIVE>"
                f"<AMOUNT>{fmt_amt(b_amt)}</AMOUNT></ALLLEDGERENTRIES.LIST>"
                f"</VOUCHER></TALLYMESSAGE>"
            )
        else:
            msg = (
                f"<TALLYMESSAGE xmlns:UDF=\"TallyUDF\">"
                f"<VOUCHER VCHTYPE=\"Journal\" ACTION=\"Create\">"
                f"<DATE>{dt}</DATE><VOUCHERTYPENAME>Journal</VOUCHERTYPENAME>"
                f"<NARRATION>{xml_escape(narration or f'Being {party} debited and {cr_ledger} credited')}</NARRATION>"
                f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(party)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>{fmt_amt(-total_amt)}</AMOUNT></ALLLEDGERENTRIES.LIST>"
                f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(cr_ledger)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{fmt_amt(total_amt)}</AMOUNT></ALLLEDGERENTRIES.LIST>"
                f"</VOUCHER></TALLYMESSAGE>"
            )
        valid_xml_msgs.append(msg)

    chunks_count = (len(valid_xml_msgs) + chunk_n - 1) // chunk_n if valid_xml_msgs else 0
    result = {
        "dry_run": bool(dry_run),
        "voucher_type": vtype,
        "total_rows": len(raw_rows),
        "valid_vouchers": len(valid_xml_msgs),
        "skipped_duplicates_count": len(skipped_duplicates),
        "exceptions_count": len(exceptions),
        "chunks_planned": chunks_count,
        "chunk_size": chunk_n,
        "missing_masters_to_create": list(missing_parties.values()),
        "mapping_template_saved": mapping_template_name or "",
        "exceptions_report": exceptions[:50],
        "skipped_duplicates": skipped_duplicates[:25],
    }

    if dry_run:
        result["note"] = "Dry run complete. Review exceptions_report and re-run with dry_run=False to post in fast XML batches."
        return result

    masters_created = 0
    if missing_parties:
        m_msgs = []
        for mp in missing_parties.values():
            st_tag = f"<LEDSTATENAME>{xml_escape(mp['state'])}</LEDSTATENAME>" if mp.get("state") else ""
            gs_tag = f"<PARTYGSTIN>{xml_escape(mp['gstin'])}</PARTYGSTIN>" if mp.get("gstin") else ""
            m_msgs.append(
                f"<TALLYMESSAGE xmlns:UDF=\"TallyUDF\">"
                f"<LEDGER NAME=\"{xml_escape(mp['name'])}\" ACTION=\"Create\">"
                f"<NAME>{xml_escape(mp['name'])}</NAME>"
                f"<PARENT>{xml_escape(mp['parent'])}</PARENT>"
                f"<COUNTRYOFRESIDENCE>India</COUNTRYOFRESIDENCE>{st_tag}{gs_tag}"
                f"</LEDGER></TALLYMESSAGE>"
            )
        m_env = (
            f"<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
            f"<BODY><IMPORTDATA>{_import_request_desc('All Masters', company)}"
            f"<REQUESTDATA>{''.join(m_msgs)}</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
        )
        m_parsed = parse_import_result(tally_post(m_env))
        masters_created = int(m_parsed.get("created") or 0)

    total_created = 0
    total_errors = 0
    chunk_results = []
    for i in range(0, len(valid_xml_msgs), chunk_n):
        batch = valid_xml_msgs[i:i + chunk_n]
        env = (
            f"<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
            f"<BODY><IMPORTDATA>{_import_request_desc('Vouchers', company)}"
            f"<REQUESTDATA>{''.join(batch)}</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
        )
        resp_parsed = parse_import_result(tally_post(env))
        c = int(resp_parsed.get("created") or 0)
        e = int(resp_parsed.get("errors") or 0)
        total_created += c
        total_errors += e
        chunk_results.append({"chunk": (i // chunk_n) + 1, "size": len(batch), "created": c, "errors": e})

    result["masters_created"] = masters_created
    result["total_created"] = total_created
    result["total_errors"] = total_errors
    result["chunk_results"] = chunk_results
    return result


def _suggest_contra_ledger_for_bank_narration(narration: str, is_debit: bool) -> tuple:
    """Heuristic CA mapping for unmatched bank statement lines -> (voucher_type, counter_ledger)."""
    n = (narration or "").upper()
    if any(k in n for k in ("CHGS", "CHARGE", "SMS FEE", "AMC", "FOLIO", "PENALTY", "MIN BAL", "DEBIT CARD FEE")):
        return ("Payment", "Bank Charges")
    if any(k in n for k in ("INT.PD", "INTEREST", "INT CREDIT", "SB INT")):
        return ("Receipt" if not is_debit else "Payment", "Bank Interest")
    if any(k in n for k in ("ATM", "CASH WDL", "CASH DEP", "SELF", "BY CASH", "TO CASH")):
        return ("Contra", "Cash")
    if is_debit:
        return ("Payment", "Suspense A/c")
    return ("Receipt", "Suspense A/c")


def tool_reconcile_bank_statement(
    csv_path: str,
    bank_ledger: str,
    from_date: str = "",
    to_date: str = "",
    tolerance_days: int = 3,
    column_map: dict = None,
    auto_post_unmatched: bool = False,
    company: str = "",
    dry_run: bool = True,
) -> dict:
    """
    Reconcile a local bank statement CSV against TallyPrime's Bank Ledger vouchers
    (exact matches, ±N-day probable matches, unmatched bank lines with auto-suggested vouchers,
    and uncleared book entries). Optionally batch-posts missing bank vouchers.
    """
    if not csv_path or not os.path.isfile(csv_path):
        raise FileNotFoundError(f"Bank statement CSV not found: {csv_path}")
    if not bank_ledger or not bank_ledger.strip():
        raise ValueError("bank_ledger is required (exact Tally Bank ledger name).")

    cmap = column_map or {}
    tol = max(0, int(tolerance_days or 3))

    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        raw_rows = [dict(r) for r in csv.DictReader(f)]

    def _pick(row: dict, key: str, aliases: tuple) -> str:
        low_map = {str(k).strip().lower(): v for k, v in row.items() if k is not None}
        if key in cmap:
            mk = str(cmap[key]).strip().lower()
            if mk in low_map:
                return str(low_map[mk] or "").strip()
        for a in aliases:
            if a in low_map and str(low_map[a] or "").strip() != "":
                return str(low_map[a]).strip()
        return ""

    bank_txns = []
    for idx, row in enumerate(raw_rows, start=1):
        dt = _parse_flexible_date(_pick(row, "date", ("date", "txn date", "transaction date", "value date", "posting date")))
        narr = _pick(row, "narration", ("narration", "description", "particulars", "remarks", "details"))
        ref = _pick(row, "ref", ("ref", "ref no", "chq./ref.no.", "cheque no", "utr", "reference"))
        debit = abs(_to_float_safe(_pick(row, "debit", ("debit", "withdrawal", "withdrawal amt.", "dr", "debit amount"))))
        credit = abs(_to_float_safe(_pick(row, "credit", ("credit", "deposit", "deposit amt.", "cr", "credit amount"))))
        if len(dt) != 8 or (debit == 0 and credit == 0):
            continue
        if debit > 0:
            bank_txns.append({"row": idx, "date": dt, "direction": "debit", "amount": round(debit, 2), "narration": narr, "ref": ref})
        if credit > 0:
            bank_txns.append({"row": idx, "date": dt, "direction": "credit", "amount": round(credit, 2), "narration": narr, "ref": ref})

    if not bank_txns:
        return {"bank_ledger": bank_ledger, "bank_lines": 0, "note": "No valid debit/credit rows parsed from CSV."}

    f_dt = norm_date(from_date) if from_date else min(t["date"] for t in bank_txns)
    t_dt = norm_date(to_date) if to_date else max(t["date"] for t in bank_txns)

    stmt = tool_get_bank_statement(bank_ledger=bank_ledger, from_date=f_dt, to_date=t_dt, company=company)
    book_txns = []
    for b_idx, v in enumerate(stmt.get("transactions") or stmt.get("vouchers") or [], start=1):
        v_dt = _parse_flexible_date(v.get("date") or "")
        amt = float(v.get("amount") or 0.0)
        if "debit" in v or "credit" in v:
            dr = abs(float(v.get("debit") or 0.0))
            cr = abs(float(v.get("credit") or 0.0))
            if cr > 0:
                direction, val = "debit", round(cr, 2)
            else:
                direction, val = "credit", round(dr, 2)
        else:
            direction = "debit" if amt > 0 else "credit"
            val = round(abs(amt), 2)
        if val <= 0:
            continue
        book_txns.append({
            "idx": b_idx,
            "date": v_dt,
            "direction": direction,
            "amount": val,
            "voucher_type": v.get("voucher_type", ""),
            "voucher_number": v.get("voucher_number", ""),
            "party": v.get("party", ""),
            "narration": v.get("narration", ""),
        })

    def _day_diff(d1: str, d2: str) -> int:
        try:
            a = datetime.datetime.strptime(d1, "%Y%m%d")
            b = datetime.datetime.strptime(d2, "%Y%m%d")
            return abs((a - b).days)
        except Exception:
            return 999

    used_books = set()
    exact_matches = []
    probable_matches = []
    unmatched_bank = []

    remaining_bank = []
    for bt in bank_txns:
        matched_i = None
        for bi, bk in enumerate(book_txns):
            if bi in used_books:
                continue
            if bk["direction"] == bt["direction"] and abs(bk["amount"] - bt["amount"]) < 0.01:
                ref_hit = bool(bt["ref"] and len(bt["ref"]) >= 4 and bt["ref"].lower() in (bk["narration"] + " " + bk["voucher_number"]).lower())
                if bk["date"] == bt["date"] or ref_hit:
                    matched_i = bi
                    break
        if matched_i is not None:
            used_books.add(matched_i)
            exact_matches.append({"bank": bt, "book": book_txns[matched_i]})
        else:
            remaining_bank.append(bt)

    for bt in remaining_bank:
        matched_i = None
        best_diff = tol + 1
        for bi, bk in enumerate(book_txns):
            if bi in used_books:
                continue
            if bk["direction"] == bt["direction"] and abs(bk["amount"] - bt["amount"]) < 0.01:
                dd = _day_diff(bt["date"], bk["date"])
                if dd <= tol and dd < best_diff:
                    best_diff = dd
                    matched_i = bi
        if matched_i is not None:
            used_books.add(matched_i)
            probable_matches.append({"bank": bt, "book": book_txns[matched_i], "day_diff": best_diff})
        else:
            vtype_sug, ledger_sug = _suggest_contra_ledger_for_bank_narration(bt["narration"], bt["direction"] == "debit")
            unmatched_bank.append({
                **bt,
                "suggested_voucher_type": vtype_sug,
                "suggested_counter_ledger": ledger_sug,
            })

    unmatched_books = [bk for bi, bk in enumerate(book_txns) if bi not in used_books]

    out = {
        "dry_run": bool(dry_run),
        "bank_ledger": bank_ledger,
        "period": {"from_date": f_dt, "to_date": t_dt},
        "summary": {
            "bank_lines": len(bank_txns),
            "book_entries": len(book_txns),
            "exact_matches": len(exact_matches),
            "probable_matches": len(probable_matches),
            "unmatched_in_bank": len(unmatched_bank),
            "unmatched_in_books": len(unmatched_books),
        },
        "exact_matches": exact_matches[:50],
        "probable_matches": probable_matches[:50],
        "unmatched_in_bank": unmatched_bank[:50],
        "unmatched_in_books": unmatched_books[:50],
    }

    if auto_post_unmatched and unmatched_bank:
        msgs = []
        for ub in unmatched_bank:
            vt = ub["suggested_voucher_type"]
            cl = ub["suggested_counter_ledger"]
            amt = ub["amount"]
            if ub["direction"] == "debit":
                b_amt, c_amt = amt, -amt
            else:
                b_amt, c_amt = -amt, amt
            narr = f"{ub['narration']} (Ref: {ub['ref']})" if ub["ref"] else ub["narration"]
            msgs.append(
                f"<TALLYMESSAGE xmlns:UDF=\"TallyUDF\">"
                f"<VOUCHER VCHTYPE=\"{xml_escape(vt)}\" ACTION=\"Create\">"
                f"<DATE>{ub['date']}</DATE><VOUCHERTYPENAME>{xml_escape(vt)}</VOUCHERTYPENAME>"
                f"<NARRATION>{xml_escape(narr or f'Auto-reconciled {vt} from bank statement')}</NARRATION>"
                f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(cl)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>{'Yes' if c_amt < 0 else 'No'}</ISDEEMEDPOSITIVE>"
                f"<AMOUNT>{fmt_amt(c_amt)}</AMOUNT></ALLLEDGERENTRIES.LIST>"
                f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{xml_escape(bank_ledger)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>{'Yes' if b_amt < 0 else 'No'}</ISDEEMEDPOSITIVE>"
                f"<AMOUNT>{fmt_amt(b_amt)}</AMOUNT></ALLLEDGERENTRIES.LIST>"
                f"</VOUCHER></TALLYMESSAGE>"
            )
        if dry_run:
            out["auto_post_preview_count"] = len(msgs)
            out["note"] = "Dry run only. Re-run with auto_post_unmatched=True and dry_run=False to post missing bank entries."
        else:
            env = (
                f"<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
                f"<BODY><IMPORTDATA>{_import_request_desc('Vouchers', company)}"
                f"<REQUESTDATA>{''.join(msgs)}</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
            )
            parsed = parse_import_result(tally_post(env))
            out["auto_posted"] = parsed
            out["total_created"] = int(parsed.get("created") or 0)
    return out


def tool_duplicate_voucher(
    master_id: str,
    source_date: str,
    new_date: str,
    new_voucher_number: str = "",
    new_reference: str = "",
    new_narration: str = "",
    amount_multiplier: float = 1.0,
    company: str = "",
    dry_run: bool = True,
) -> dict:
    """
    Programmatic Alt+2 clone: fetches an existing voucher by master_id, strips unique GUID/MASTERID/IRN tags,
    applies new_date/number/reference/narration/multiplier, and posts a clean duplicate voucher.
    """
    mid = str(master_id or "").strip()
    if not mid:
        raise ValueError("master_id is required.")
    s_dt = norm_date(source_date)
    n_dt = norm_date(new_date)
    mult = float(amount_multiplier or 1.0)
    if mult <= 0:
        raise ValueError("amount_multiplier must be > 0.")

    vch_el = _fetch_voucher_by_master_id(mid, s_dt, company=company)
    if vch_el is None:
        raise ValueError(f"Voucher with MASTERID {mid} not found on {s_dt}.")

    strip_tags = {
        "GUID", "MASTERID", "ALTERID", "VOUCHERKEY", "VOUCHERRETAINKEY",
        "IRN", "IRNACKNO", "IRNACKDATE", "IRNQRCODE", "EWAYBILLDETAILS.LIST",
    }
    for child in list(vch_el):
        if child.tag in strip_tags:
            vch_el.remove(child)

    vch_el.attrib["ACTION"] = "Create"
    vch_el.attrib.pop("REMOTEID", None)
    vch_el.attrib.pop("VCHKEY", None)

    def _set_tag(parent, tag_name: str, text_val: str):
        el = parent.find(tag_name)
        if el is None:
            el = ET.SubElement(parent, tag_name)
        el.text = text_val

    _set_tag(vch_el, "DATE", n_dt)
    if vch_el.find("EFFECTIVEDATE") is not None:
        _set_tag(vch_el, "EFFECTIVEDATE", n_dt)
    if new_voucher_number:
        _set_tag(vch_el, "VOUCHERNUMBER", new_voucher_number.strip())
    else:
        vn_el = vch_el.find("VOUCHERNUMBER")
        if vn_el is not None:
            vch_el.remove(vn_el)
    if new_reference:
        _set_tag(vch_el, "REFERENCE", new_reference.strip())
        _set_tag(vch_el, "REFERENCEDATE", n_dt)
    if new_narration:
        _set_tag(vch_el, "NARRATION", new_narration.strip())

    if abs(mult - 1.0) > 1e-6:
        for amt_el in vch_el.iter("AMOUNT"):
            val = _to_float_safe(amt_el.text)
            if abs(val) > 0:
                amt_el.text = fmt_amt(round(val * mult, 2))

    vch_xml_body = ET.tostring(vch_el, encoding="unicode")
    full_xml = (
        f"<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        f"<BODY><IMPORTDATA>{_import_request_desc('Vouchers', company)}"
        f"<REQUESTDATA><TALLYMESSAGE xmlns:UDF=\"TallyUDF\">{vch_xml_body}</TALLYMESSAGE></REQUESTDATA>"
        f"</IMPORTDATA></BODY></ENVELOPE>"
    )

    vtype = vch_el.attrib.get("VCHTYPE") or (vch_el.findtext("VOUCHERTYPENAME") or "")
    out = {
        "dry_run": bool(dry_run),
        "source_master_id": mid,
        "voucher_type": vtype,
        "new_date": n_dt,
        "new_voucher_number": new_voucher_number or "(auto)",
        "amount_multiplier": mult,
    }
    if dry_run:
        out["xml_preview"] = full_xml[:2500]
        out["note"] = "Dry run only. Re-run with dry_run=False to create the duplicated voucher."
        return out

    resp = parse_import_result(tally_post(full_xml))
    out["tally_response"] = resp
    out["created"] = bool(resp.get("created"))
    return out


def tool_speed_diagnostics(data_dir: str = "", company: str = "") -> dict:
    """
    Audit local TallyPrime performance & speed setup: XML port latency, company data folder sizes,
    free disk space, backup path isolation, crash-recovery profile status, and actionable speed score.
    """
    ini = _read_tally_ini()
    d_dir = (data_dir or "").strip() or ini.get("data", "") or os.environ.get("TALLY_DATA_DIR", "").strip()

    latency_ms = None
    tally_online = False
    t0 = time.monotonic()
    try:
        conn = tool_check_connection()
        tally_online = bool(conn.get("connected") or conn.get("reachable") or conn.get("ok"))
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
    except Exception:
        latency_ms = None

    total_data_mb = 0.0
    largest_company = {"folder": "", "size_mb": 0.0}
    company_count = 0
    free_disk_gb = None
    if d_dir and os.path.isdir(d_dir):
        try:
            usage = shutil.disk_usage(d_dir)
            free_disk_gb = round(usage.free / (1024 ** 3), 2)
        except Exception:
            pass
        for entry in sorted(os.listdir(d_dir)):
            sub = os.path.join(d_dir, entry)
            if os.path.isdir(sub) and entry.isdigit():
                company_count += 1
                sub_bytes = 0
                for r, _, files in os.walk(sub):
                    for fn in files:
                        try:
                            sub_bytes += os.path.getsize(os.path.join(r, fn))
                        except OSError:
                            pass
                sub_mb = round(sub_bytes / (1024 ** 2), 2)
                total_data_mb += sub_mb
                if sub_mb > largest_company["size_mb"]:
                    largest_company = {"folder": entry, "size_mb": sub_mb}
    total_data_mb = round(total_data_mb, 2)

    backup_separate = True
    if d_dir and BACKUP_DIR:
        try:
            backup_separate = not os.path.abspath(BACKUP_DIR).lower().startswith(os.path.abspath(d_dir).lower())
        except Exception:
            backup_separate = True

    auto_profile_exists = os.path.isfile(os.path.join(PROFILES_DIR, f"{AUTO_PROFILE_NAME}.json"))
    import_maps_count = 0
    if os.path.isdir(IMPORT_MAPS_DIR):
        import_maps_count = len([f for f in os.listdir(IMPORT_MAPS_DIR) if f.endswith(".json")])

    score = 100
    recs = []
    if not tally_online:
        score -= 15
        recs.append("TallyPrime XML server is offline; launch TallyPrime with HTTP Server enabled on port 9000.")
    elif latency_ms is not None and latency_ms > 500:
        score -= 15
        recs.append(f"High TallyPrime XML latency ({latency_ms} ms). Check local CPU load, antivirus exclusions on Tally folder, or LAN cabling.")

    if largest_company["size_mb"] > 500:
        score -= 20
        recs.append(f"Company folder {largest_company['folder']} is {largest_company['size_mb']} MB (> 500 MB). Split company data by financial year (Alt+Y -> Split) directly on the host machine.")

    if free_disk_gb is not None and free_disk_gb < 15:
        score -= 20
        recs.append(f"Low free disk space ({free_disk_gb} GB) on Tally data drive. Keep at least 15-20 GB free on an SSD/NVMe drive.")

    if not backup_separate:
        score -= 15
        recs.append("Backup folder is inside the live Tally data directory. Set TALLY_BACKUP_DIR to a separate path or drive.")

    if not auto_profile_exists:
        score -= 10
        recs.append("No crash-recovery settings snapshot found yet. Run tally_save_company_profile('_auto_last_good') to protect F11 & Voucher Type settings.")

    if import_maps_count == 0:
        score -= 5
        recs.append("No reusable bulk import mapping templates saved yet. Use tally_batch_import_vouchers with mapping_template_name to automate recurring Excel/CSV imports.")

    score = max(0, min(100, score))
    return {
        "speed_score": score,
        "tally_online": tally_online,
        "xml_latency_ms": latency_ms,
        "data_dir": d_dir,
        "company_folders_count": company_count,
        "total_data_mb": total_data_mb,
        "largest_company": largest_company,
        "free_disk_gb": free_disk_gb,
        "backup_dir_separate": backup_separate,
        "crash_recovery_profile_ready": auto_profile_exists,
        "saved_import_templates": import_maps_count,
        "recommendations": recs or ["TallyPrime speed & safety configuration looks optimal."],
    }



# ---------------------------------------------------------------------------
# v3.1.0 — Model-Friendly Tool Data Format Guide & Self-Healing Hints
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# v3.2.0 — Global CFO, Forensic Audit, Depreciation, Inventory & Cashflow Tools
# ---------------------------------------------------------------------------

IT_ACT_DEPRECIATION_RATES = {
    "residential_building": 5.0,
    "commercial_building": 10.0,
    "furniture": 10.0,
    "plant_and_machinery": 15.0,
    "motor_car": 15.0,
    "ships": 20.0,
    "intangibles": 25.0,
    "commercial_vehicle": 30.0,
    "computers_and_software": 40.0,
    "solar_and_renewable": 40.0,
    "pollution_control": 40.0,
    "temporary_structure": 40.0,
    "books": 40.0,
}


def tool_run_forensic_anomaly_scan(
    from_date: str,
    to_date: str,
    company: str = "",
) -> dict:
    """
    Big-4 style full-population forensic audit on TallyPrime vouchers:
    1. Benford's Law first-digit deviation test (MAD & spike detection)
    2. Split-transaction detection (same party/same day split just below ₹10k / ₹50k / ₹2L thresholds)
    3. Round-number journal & high-value voucher flags (exact multiples of ₹10,000)
    4. Sunday/weekend postings & near-duplicate same-day same-amount entries
    """
    f_dt = norm_date(from_date)
    t_dt = norm_date(to_date)
    vs = tool_get_voucher_summary(from_date=f_dt, to_date=t_dt, company=company)
    vouchers = vs.get("vouchers") or []

    # 1. Benford's Law first-digit analysis
    benford_expected = {str(d): round(math.log10(1.0 + 1.0 / d) * 100.0, 2) for d in range(1, 10)}
    digit_counts = {str(d): 0 for d in range(1, 10)}
    valid_amts = 0

    round_number_flags = []
    sunday_postings = []
    by_party_day = defaultdict(list)
    by_party_amt = defaultdict(list)

    for v in vouchers:
        amt = round(abs(float(v.get("amount") or 0.0)), 2)
        dt = (v.get("date") or "").strip()
        party = (v.get("party") or "").strip()
        vtype = (v.get("voucher_type") or "").strip()
        vnum = (v.get("voucher_number") or "").strip()

        if amt >= 10.0:
            s = f"{amt:.2f}".lstrip("0").lstrip(".")
            if s and s[0] in digit_counts:
                digit_counts[s[0]] += 1
                valid_amts += 1

        # Round-number check (exact multiple of 10,000 for >= 20,000, especially Journals/Payments)
        if amt >= 20000.0 and abs(amt % 10000.0) < 0.01 and vtype.lower() in ("journal", "payment", "receipt"):
            round_number_flags.append({"date": dt, "voucher_type": vtype, "voucher_number": vnum, "party": party, "amount": amt})

        # Sunday posting check
        if len(dt) == 8:
            try:
                wd = datetime.datetime.strptime(dt, "%Y%m%d").weekday()
                if wd == 6:  # Sunday
                    sunday_postings.append({"date": dt, "voucher_type": vtype, "voucher_number": vnum, "party": party, "amount": amt})
            except ValueError:
                pass

        if party and dt:
            by_party_day[(party.lower(), dt)].append({"voucher_type": vtype, "voucher_number": vnum, "amount": amt, "party": party, "date": dt})
        if party and amt > 0:
            by_party_amt[(party.lower(), amt)].append({"date": dt, "voucher_type": vtype, "voucher_number": vnum, "party": party, "amount": amt})

    benford_report = {}
    mad = 0.0
    benford_spikes = []
    if valid_amts > 0:
        for d in map(str, range(1, 10)):
            obs_pct = round((digit_counts[d] / valid_amts) * 100.0, 2)
            exp_pct = benford_expected[d]
            diff = round(obs_pct - exp_pct, 2)
            mad += abs(diff)
            benford_report[d] = {"observed_pct": obs_pct, "expected_pct": exp_pct, "diff_pct": diff, "count": digit_counts[d]}
            if valid_amts >= 30 and abs(diff) >= 5.0:
                benford_spikes.append({"digit": d, "observed_pct": obs_pct, "expected_pct": exp_pct, "diff_pct": diff})
        mad = round(mad / 9.0, 2)

    # 2. Split-transaction detection (multiple vouchers same party + same day each below threshold, combined above)
    split_flags = []
    for (p_low, dt), items in by_party_day.items():
        if len(items) < 2:
            continue
        total_day = round(sum(x["amount"] for x in items), 2)
        max_single = max(x["amount"] for x in items)
        for limit, label in ((10000.0, "Sec 40A(3) ₹10,000"), (50000.0, "e-Way/PAN ₹50,000"), (200000.0, "Sec 269ST ₹2,00,000")):
            if max_single < limit and total_day >= limit:
                split_flags.append({
                    "party": items[0]["party"],
                    "date": dt,
                    "voucher_count": len(items),
                    "combined_amount": total_day,
                    "threshold_breached": label,
                    "vouchers": [x["voucher_number"] for x in items],
                })
                break

    # 3. Near-duplicate payments/vouchers (same party + same exact amount within <= 7 days)
    near_duplicates = []
    for (p_low, amt), items in by_party_amt.items():
        if len(items) < 2:
            continue
        items_sorted = sorted(items, key=lambda x: x["date"])
        for i in range(len(items_sorted) - 1):
            a, b = items_sorted[i], items_sorted[i + 1]
            if len(a["date"]) == 8 and len(b["date"]) == 8:
                try:
                    dd = abs((datetime.datetime.strptime(b["date"], "%Y%m%d") - datetime.datetime.strptime(a["date"], "%Y%m%d")).days)
                    if dd <= 7 and a["voucher_type"] == b["voucher_type"]:
                        near_duplicates.append({
                            "party": a["party"],
                            "voucher_type": a["voucher_type"],
                            "amount": amt,
                            "voucher_1": {"date": a["date"], "number": a["voucher_number"]},
                            "voucher_2": {"date": b["date"], "number": b["voucher_number"]},
                            "days_apart": dd,
                        })
                except ValueError:
                    pass

    risk_level = "LOW"
    if split_flags or len(near_duplicates) >= 3 or len(benford_spikes) >= 2:
        risk_level = "HIGH"
    elif round_number_flags or sunday_postings or near_duplicates:
        risk_level = "MEDIUM"

    return {
        "period": {"from_date": f_dt, "to_date": t_dt},
        "vouchers_scanned": len(vouchers),
        "overall_risk": risk_level,
        "benford_analysis": {
            "sample_size": valid_amts,
            "mean_absolute_deviation_pct": mad,
            "conformity": "Insufficient sample (<30)" if valid_amts < 30 else ("Close" if mad < 1.2 else ("Acceptable" if mad < 2.5 else "Non-conforming — review spikes")),
            "spikes": benford_spikes,
            "digits": benford_report,
        },
        "split_transaction_flags": split_flags[:30],
        "near_duplicate_flags": near_duplicates[:30],
        "round_number_entries": round_number_flags[:30],
        "sunday_postings": sunday_postings[:30],
    }


def tool_compute_and_post_depreciation(
    assets: list,
    fy_end_date: str = "2027-03-31",
    depreciation_expense_ledger: str = "Depreciation",
    company: str = "",
    dry_run: bool = True,
) -> dict:
    """
    Compute Income Tax Act block-of-assets WDV depreciation (with automatic 180-day half-rate rule)
    and optionally post the balanced year-end Depreciation Journal Voucher in TallyPrime.
    Each asset dict: {ledger_name, asset_class (or rate_pct), opening_wdv, additions: [{date, amount}], deletions: float}.
    """
    if not assets or not isinstance(assets, list):
        raise ValueError("assets must be a non-empty list of asset block dicts.")
    end_dt = norm_date(fy_end_date)
    end_d = datetime.datetime.strptime(end_dt, "%Y%m%d")

    schedule = []
    total_dep = 0.0
    journal_entries = []

    for a in assets:
        lname = str(a.get("ledger_name") or "").strip()
        if not lname:
            raise ValueError("Each asset entry must include ledger_name.")
        aclass = str(a.get("asset_class") or "").strip().lower()
        if a.get("rate_pct") is not None:
            rate = float(a["rate_pct"])
        elif aclass in IT_ACT_DEPRECIATION_RATES:
            rate = IT_ACT_DEPRECIATION_RATES[aclass]
        else:
            raise ValueError(
                f"Unknown asset_class '{aclass}' for '{lname}'. Pass rate_pct or one of: {sorted(IT_ACT_DEPRECIATION_RATES.keys())}"
            )

        opening = round(max(0.0, float(a.get("opening_wdv") or 0.0)), 2)
        deletions = round(max(0.0, float(a.get("deletions") or 0.0)), 2)

        add_ge_180 = 0.0
        add_lt_180 = 0.0
        for add in (a.get("additions") or []):
            adt = _parse_flexible_date(str(add.get("date") or ""))
            aamt = round(max(0.0, float(add.get("amount") or 0.0)), 2)
            if aamt <= 0:
                continue
            if len(adt) == 8:
                days_used = (end_d - datetime.datetime.strptime(adt, "%Y%m%d")).days + 1
                if days_used >= 180:
                    add_ge_180 += aamt
                else:
                    add_lt_180 += aamt
            else:
                add_ge_180 += aamt

        # Income Tax Act WDV block mechanics: deletions reduce full-rate pool first, then <180 pool
        gross_block = round(opening + add_ge_180 + add_lt_180, 2)
        net_after_del = max(0.0, round(gross_block - deletions, 2))
        half_rate_base = min(add_lt_180, net_after_del)
        full_rate_base = max(0.0, round(net_after_del - half_rate_base, 2))

        dep_full = round(full_rate_base * (rate / 100.0), 2)
        dep_half = round(half_rate_base * (rate / 200.0), 2)
        dep_total = round(dep_full + dep_half, 2)
        closing_wdv = round(net_after_del - dep_total, 2)

        total_dep = round(total_dep + dep_total, 2)
        schedule.append({
            "ledger_name": lname,
            "asset_class": aclass or "custom",
            "rate_pct": rate,
            "opening_wdv": opening,
            "additions_180_or_more_days": round(add_ge_180, 2),
            "additions_less_than_180_days": round(add_lt_180, 2),
            "deletions": deletions,
            "depreciation_full_rate": dep_full,
            "depreciation_half_rate": dep_half,
            "total_depreciation": dep_total,
            "closing_wdv": closing_wdv,
        })
        if dep_total > 0:
            journal_entries.append({"ledger": lname, "drcr": "Cr", "amount": dep_total})

    if total_dep > 0:
        journal_entries.insert(0, {"ledger": depreciation_expense_ledger, "drcr": "Dr", "amount": total_dep})

    out = {
        "dry_run": bool(dry_run),
        "fy_end_date": end_dt,
        "depreciation_expense_ledger": depreciation_expense_ledger,
        "total_depreciation": total_dep,
        "schedule": schedule,
        "journal_entries": journal_entries,
    }
    if total_dep <= 0:
        out["note"] = "Total depreciation is 0. No journal voucher needed."
        return out

    narr = f"Being WDV depreciation provided as per Income Tax Act for FY ending {end_dt} across {len(schedule)} asset block(s)"
    jres = tool_post_journal_voucher(
        date=end_dt,
        entries=journal_entries,
        narration=narr,
        company=company,
        dry_run=dry_run,
    )
    out["journal_result"] = jres
    out["created"] = bool(jres.get("created"))
    return out


def tool_get_cfo_ratio_scorecard(company: str = "") -> dict:
    """
    Compute CFO-grade financial ratios & working capital health scorecard from TallyPrime live summary:
    Gross Margin, Net Margin, Current Ratio, Working Capital, Debt-to-Equity, Debtor/Creditor Days.
    """
    fin = tool_get_financial_summary(company=company)
    pl = fin.get("profit_and_loss") or {}
    bs = fin.get("balance_sheet") or {}

    sales = abs(float(pl.get("sales") or pl.get("revenue") or 0.0))
    purchases = abs(float(pl.get("purchases") or 0.0))
    direct_exp = abs(float(pl.get("direct_expenses") or 0.0))
    gross_profit = float(pl.get("gross_profit") or (sales - purchases - direct_exp))
    net_profit = float(pl.get("net_profit") or 0.0)

    curr_assets = abs(float(bs.get("current_assets") or 0.0))
    curr_liab = abs(float(bs.get("current_liabilities") or 0.0))
    loans = abs(float(bs.get("loans_liability") or bs.get("loans") or 0.0))
    capital = abs(float(bs.get("capital_account") or bs.get("capital") or 0.0))
    cash_bank = abs(float(bs.get("cash_and_bank") or bs.get("bank_accounts") or 0.0))

    gross_margin = round((gross_profit / sales) * 100.0, 2) if sales > 0 else None
    net_margin = round((net_profit / sales) * 100.0, 2) if sales > 0 else None
    current_ratio = round(curr_assets / curr_liab, 2) if curr_liab > 0 else None
    working_capital = round(curr_assets - curr_liab, 2)
    debt_equity = round(loans / capital, 2) if capital > 0 else None

    alerts = []
    if current_ratio is not None and current_ratio < 1.2:
        alerts.append(f"Low Current Ratio ({current_ratio}x < 1.2x): short-term liquidity is tight; accelerate debtor collections.")
    if working_capital < 0:
        alerts.append(f"Negative Working Capital (₹{working_capital:,.2f}): current liabilities exceed current assets.")
    if debt_equity is not None and debt_equity > 2.0:
        alerts.append(f"High Debt-to-Equity ({debt_equity}x > 2.0x): elevated leverage risk for bank credit renewals.")
    if net_margin is not None and net_margin < 5.0:
        alerts.append(f"Thin Net Profit Margin ({net_margin}%): review indirect overheads and pricing.")

    return {
        "company": company or SELECTED_COMPANY or "(active)",
        "ratios": {
            "gross_profit_margin_pct": gross_margin,
            "net_profit_margin_pct": net_margin,
            "current_ratio": current_ratio,
            "working_capital": working_capital,
            "debt_to_equity": debt_equity,
            "cash_and_bank": round(cash_bank, 2),
        },
        "health_status": "CRITICAL" if len(alerts) >= 2 or working_capital < 0 else ("WATCH" if alerts else "HEALTHY"),
        "cfo_alerts": alerts or ["Key liquidity, leverage, and profitability ratios are within healthy benchmarks."],
        "source_summary": fin,
    }


def tool_analyze_inventory_health(
    reorder_threshold: float = 5.0,
    company: str = "",
) -> dict:
    """
    Scan live TallyPrime stock items to detect negative stock (critical GST/audit error),
    zero/out-of-stock items, low-stock reorder alerts, and top capital-locking inventory items.
    """
    res = tool_get_stock_items(company=company)
    items = res.get("stock_items") or res.get("items") or []
    thresh = float(reorder_threshold if reorder_threshold is not None else 5.0)

    negative_stock = []
    zero_stock = []
    reorder_alerts = []
    valued_items = []
    total_value = 0.0

    for it in items:
        name = it.get("name") or ""
        qty_raw = it.get("closing_balance") if "closing_balance" in it else it.get("closing_qty", 0)
        # Handle strings like "15 Nos" or "-3 Pcs"
        if isinstance(qty_raw, str):
            m = re.search(r"-?\d+(?:\.\d+)?", qty_raw.replace(",", ""))
            qty = float(m.group(0)) if m else 0.0
        else:
            qty = float(qty_raw or 0.0)
        val = abs(_to_float_safe(it.get("closing_value") or 0.0))
        total_value += val

        row = {"name": name, "qty": qty, "closing_value": round(val, 2), "unit": it.get("base_units") or it.get("unit") or ""}
        if qty < 0:
            negative_stock.append(row)
        elif qty == 0:
            zero_stock.append(row)
        elif qty <= thresh:
            reorder_alerts.append(row)
        if val > 0:
            valued_items.append(row)

    top_capital = sorted(valued_items, key=lambda x: x["closing_value"], reverse=True)[:10]

    return {
        "total_stock_items": len(items),
        "total_inventory_value": round(total_value, 2),
        "reorder_threshold": thresh,
        "negative_stock_count": len(negative_stock),
        "zero_stock_count": len(zero_stock),
        "reorder_alerts_count": len(reorder_alerts),
        "negative_stock_items": negative_stock[:50],
        "reorder_alert_items": reorder_alerts[:50],
        "zero_stock_items": zero_stock[:50],
        "top_capital_locking_items": top_capital,
    }


def tool_generate_collection_reminders_and_cashflow(
    overdue_days: int = 30,
    language: str = "english",
    sender_name: str = "",
    company: str = "",
) -> dict:
    """
    Combine Receivables, Payables, and Cash/Bank balance into a working-capital cashflow forecast
    and generate ready-to-send polite WhatsApp/Email payment reminder drafts for overdue debtors.
    """
    rec = tool_get_outstanding_bills(bill_type="Receivables", company=company)
    pay = tool_get_outstanding_bills(bill_type="Payables", company=company)
    fin = tool_get_financial_summary(company=company)

    rec_bills = rec.get("bills") or []
    pay_bills = pay.get("bills") or []
    total_rec = round(sum(abs(float(b.get("closing_balance") or b.get("amount") or 0.0)) for b in rec_bills), 2)
    total_pay = round(sum(abs(float(b.get("closing_balance") or b.get("amount") or 0.0)) for b in pay_bills), 2)
    bs = fin.get("balance_sheet") or {}
    cash_bank = round(abs(float(bs.get("cash_and_bank") or bs.get("bank_accounts") or 0.0)), 2)

    min_days = max(0, int(overdue_days or 30))
    lang = (language or "english").strip().lower()
    comp_label = sender_name or company or SELECTED_COMPANY or "Accounts Team"

    # Group overdue receivables by party
    by_party = defaultdict(lambda: {"total_overdue": 0.0, "max_days": 0, "bills": []})
    for b in rec_bills:
        age = int(b.get("overdue_days") or b.get("age_days") or 0)
        amt = round(abs(float(b.get("closing_balance") or b.get("amount") or 0.0)), 2)
        if age >= min_days and amt > 0:
            party = (b.get("party") or b.get("ledger_name") or "Customer").strip()
            by_party[party]["total_overdue"] = round(by_party[party]["total_overdue"] + amt, 2)
            by_party[party]["max_days"] = max(by_party[party]["max_days"], age)
            by_party[party]["bills"].append({"bill_name": b.get("bill_name") or b.get("name") or "", "amount": amt, "age_days": age})

    reminders = []
    for party, info in sorted(by_party.items(), key=lambda kv: kv[1]["total_overdue"], reverse=True):
        bill_refs = ", ".join(x["bill_name"] for x in info["bills"][:5] if x["bill_name"])
        if lang in ("hinglish", "hindi"):
            msg = (
                f"Namaste {party} ji, aapka ₹{info['total_overdue']:,.2f} ka payment "
                f"({len(info['bills'])} bill: {bill_refs or 'pending invoices'}) {info['max_days']} din se due hai. "
                f"Kripya jaldi clear kar dein aur UTR share kar dein. Dhanyavaad — {comp_label}."
            )
        else:
            msg = (
                f"Dear {party}, this is a gentle reminder that ₹{info['total_overdue']:,.2f} "
                f"across {len(info['bills'])} invoice(s) ({bill_refs or 'overdue bills'}) is overdue by up to {info['max_days']} days. "
                f"Kindly arrange payment at your earliest convenience and share the UTR/reference. Regards, {comp_label}."
            )
        reminders.append({
            "party": party,
            "total_overdue": info["total_overdue"],
            "max_overdue_days": info["max_days"],
            "bill_count": len(info["bills"]),
            "whatsapp_or_email_draft": msg,
        })

    return {
        "cashflow_projection": {
            "current_cash_and_bank": cash_bank,
            "total_receivables": total_rec,
            "total_payables": total_pay,
            "projected_net_cash_after_settlements": round(cash_bank + total_rec - total_pay, 2),
        },
        "overdue_threshold_days": min_days,
        "overdue_parties_count": len(reminders),
        "total_overdue_amount": round(sum(r["total_overdue"] for r in reminders), 2),
        "collection_reminders": reminders[:50],
    }


UNIVERSAL_INPUT_RULES = {
    "dates": "Always pass dates as 'YYYY-MM-DD' (e.g. '2026-12-11') or 'YYYYMMDD' ('20261211'). Never pass ambiguous text like 'today' or '11 Dec'.",
    "amounts": "Pass numeric floats/ints without currency symbols or commas (e.g. 11800.50, NOT '₹11,800.50'). Always positive unless a tool explicitly asks for signed values.",
    "ledger_names": "Must match TallyPrime ledger names exactly (case-sensitive in some XML reports). Call tally_list_ledgers first if unsure.",
    "safety_first": "All mutating tools default to dry_run=True. Always run dry_run=True first, inspect the preview/exceptions_report, then re-run with dry_run=False.",
    "gst_rule": "Never pass both IGST (>0) and CGST/SGST (>0) on the same invoice. Intra-state = CGST+SGST; Inter-state = IGST.",
    "gstin_and_state": "15-char uppercase GSTIN (e.g. '08AAAAA0000A1Z5'). First 2 digits must match the party State (e.g. '08' -> 'Rajasthan').",
}

TOOL_FORMAT_EXAMPLES = {
    "tally_create_voucher_class": {
        "exact_example_call": {
            "class_name": "GST Local Sales",
            "voucher_type": "Sales",
            "default_account_ledger": "GST Sales",
            "tax_ledgers": ["Output CGST", "Output SGST"],
            "round_off_ledger": "Round Off",
            "tax_mode": "exclusive",
            "dry_run": True,
        },
        "do_not_mistakes": [
            "Do not pass non-existent ledger names—ensure default_account_ledger, tax_ledgers, and round_off_ledger already exist in TallyPrime.",
            "For interstate sales, create a separate class (e.g. 'GST Interstate Sales') with tax_ledgers=['Output IGST'].",
        ],
    },
    "tally_batch_import_vouchers": {
        "exact_example_call": {
            "file_path": "C:/TallyData/december_sales.csv",
            "voucher_type": "Sales",
            "column_map": {"date": "Bill Date", "party": "Customer", "invoice_no": "Inv No", "taxable": "Taxable Val", "cgst": "CGST", "sgst": "SGST", "igst": "IGST"},
            "mapping_template_name": "Monthly Sales Sheet",
            "auto_create_missing_masters": True,
            "ignore_duplicates": True,
            "chunk_size": 50,
            "dry_run": True,
        },
        "file_format_example": {
            "Sales_or_Purchase_CSV_headers": "date,party,invoice_no,gstin,state,taxable,cgst,sgst,igst,round_off,narration",
            "Sales_or_Purchase_sample_row": "2026-12-10,Alpha Solar Pvt Ltd,INV-101,08AAAAA0000A1Z5,Rajasthan,10000,900,900,0,0,Solar panel supply",
            "Payment_or_Receipt_CSV_headers": "date,party,invoice_no,amount,bank_ledger,narration",
            "Journal_CSV_headers": "date,party,cr_ledger,amount,narration",
            "JSON_format": "[{\"date\": \"2026-12-10\", \"party\": \"Alpha Solar\", \"invoice_no\": \"INV-101\", \"taxable\": 10000, \"cgst\": 900, \"sgst\": 900, \"igst\": 0}]",
        },
        "do_not_mistakes": [
            "Never put both IGST > 0 and CGST/SGST > 0 in the same CSV row.",
            "Always run dry_run=True first and check exceptions_report before dry_run=False.",
        ],
    },
    "tally_reconcile_bank_statement": {
        "exact_example_call": {
            "csv_path": "C:/TallyData/hdfc_dec2026.csv",
            "bank_ledger": "HDFC Bank",
            "from_date": "2026-12-01",
            "to_date": "2026-12-31",
            "tolerance_days": 3,
            "auto_post_unmatched": False,
            "dry_run": True,
        },
        "file_format_example": {
            "Bank_CSV_headers": "Txn Date,Description,Ref No,Debit,Credit",
            "Bank_CSV_sample_rows": [
                "01-12-2026,NEFT TO VENDOR A,UTR123456,15000.00,",
                "05-12-2026,UPI FROM CLIENT B,UTR654321,,25000.00",
                "06-12-2026,SMS FEE CHGS,CHG01,118.00,",
            ],
        },
        "do_not_mistakes": [
            "bank_ledger must match the exact Bank ledger name in TallyPrime.",
            "Review unmatched_in_bank suggestions (Bank Charges, Bank Interest, Cash, Suspense A/c) before setting auto_post_unmatched=True, dry_run=False.",
        ],
    },
    "tally_duplicate_voucher": {
        "exact_example_call": {
            "master_id": "1042",
            "source_date": "2026-11-30",
            "new_date": "2026-12-31",
            "new_narration": "Being office rent booked for December 2026",
            "amount_multiplier": 1.0,
            "dry_run": True,
        },
        "do_not_mistakes": [
            "Get master_id and source_date from tally_get_voucher_summary first—do not guess master_id.",
        ],
    },
    "tally_speed_diagnostics": {
        "exact_example_call": {},
        "do_not_mistakes": ["No required parameters; optionally pass data_dir if tally.ini is not in the default path."],
    },
    "tally_post_purchase_voucher": {
        "exact_example_call": {
            "date": "2026-12-10",
            "party_name": "Shree Solar Distributors",
            "invoice_no": "SSD/26-27/104",
            "taxable_amount": 50000.0,
            "cgst_amount": 4500.0,
            "sgst_amount": 4500.0,
            "igst_amount": 0.0,
            "purchase_ledger": "GST Purchases",
            "party_state": "Rajasthan",
            "party_gstin": "08BBBBB1111B1Z2",
            "dry_run": True,
        },
        "do_not_mistakes": ["Always include party_state and invoice_no for GST compliance; never mix IGST with CGST/SGST."],
    },
    "tally_post_sales_voucher": {
        "exact_example_call": {
            "date": "2026-12-10",
            "party_name": "Jaipur Green Energy",
            "invoice_no": "PS/26-27/205",
            "taxable_amount": 100000.0,
            "cgst_amount": 9000.0,
            "sgst_amount": 9000.0,
            "igst_amount": 0.0,
            "sales_ledger": "GST Sales",
            "party_state": "Rajasthan",
            "dry_run": True,
        },
        "do_not_mistakes": ["Never mix IGST with CGST/SGST; verify party ledger exists via tally_list_ledgers first."],
    },
    "tally_post_journal_voucher": {
        "exact_example_call": {
            "date": "2026-12-31",
            "entries": [
                {"ledger": "Salary Expense", "drcr": "Dr", "amount": 45000.0},
                {"ledger": "Salary Payable", "drcr": "Cr", "amount": 45000.0},
            ],
            "narration": "",
            "dry_run": True,
        },
        "do_not_mistakes": [
            "Total debit amounts MUST equal total credit amounts.",
            "Leave narration blank to let the server auto-generate a CA-style narration.",
        ],
    },
    "tally_close_monthly_gst_ledgers": {
        "exact_example_call": {
            "from_date": "2026-11-01",
            "to_date": "2026-11-30",
            "bank_ledger": "HDFC Bank",
            "cpin_or_challan": "26120800123456",
            "dry_run": True,
        },
        "do_not_mistakes": ["Run with dry_run=True first to inspect Rule 88A set-off and net cash payable before posting."],
    },
    "tally_post_month_end_accruals": {
        "exact_example_call": {
            "year": 2026,
            "month": 12,
            "dry_run": True,
        },
        "do_not_mistakes": ["Pass integer year (e.g. 2026) and month (1-12). Automatically uses exact month-end date and skips duplicates."],
    },
    "tally_recover_after_crash": {
        "exact_example_call": {
            "profile_name": "_auto_last_good",
            "dry_run": False,
        },
        "do_not_mistakes": ["Restores Tally.cfg BEFORE relaunching TallyPrime, then re-applies F11 & Voucher Type settings."],
    },
    "tally_run_forensic_anomaly_scan": {
        "exact_example_call": {
            "from_date": "2026-04-01",
            "to_date": "2026-12-31",
        },
        "do_not_mistakes": ["Benford conformity requires >=30 vouchers for statistical spikes; still checks split transactions, near-duplicates, round numbers, and Sunday postings on any size."],
    },
    "tally_compute_and_post_depreciation": {
        "exact_example_call": {
            "fy_end_date": "2027-03-31",
            "depreciation_expense_ledger": "Depreciation",
            "assets": [
                {
                    "ledger_name": "Computers & Printers",
                    "asset_class": "computers_and_software",
                    "opening_wdv": 100000.0,
                    "additions": [{"date": "2026-11-15", "amount": 50000.0}],
                    "deletions": 0.0,
                }
            ],
            "dry_run": True,
        },
        "do_not_mistakes": ["Additions put to use for <180 days automatically receive 50% rate. Always run dry_run=True first to inspect the WDV schedule."],
    },
    "tally_get_cfo_ratio_scorecard": {
        "exact_example_call": {},
        "do_not_mistakes": ["No required parameters; optionally pass company name."],
    },
    "tally_analyze_inventory_health": {
        "exact_example_call": {"reorder_threshold": 5.0},
        "do_not_mistakes": ["Flags negative stock (critical GST/audit issue), zero stock, low stock, and top capital-locking items."],
    },
    "tally_generate_collection_reminders_and_cashflow": {
        "exact_example_call": {
            "overdue_days": 30,
            "language": "hinglish",
            "sender_name": "Padmanabh Traders",
        },
        "do_not_mistakes": ["language accepts 'english' or 'hinglish'."],
    },
}


def _build_schema_hint(tool_name: str) -> str:
    """Compact self-healing hint string appended to TypeError/ValueError in MCP stdio."""
    schema = next((t for t in TOOLS_SCHEMA if t.get("name") == tool_name), None)
    if not schema:
        return ""
    inp = schema.get("inputSchema") or {}
    req = inp.get("required") or []
    props = sorted(list((inp.get("properties") or {}).keys()))
    return (
        f" | FORMAT HINT for {tool_name}: required={req}, allowed_params={props}. "
        f"Call tally_get_tool_format_guide(tool_name='{tool_name}') for an exact copy-paste JSON/CSV example."
    )


def tool_get_tool_format_guide(tool_name: str = "") -> dict:
    """
    Returns exact input parameter formats, copy-paste JSON call examples, CSV/JSON file templates,
    and common mistakes to avoid so any AI model can call TallyPrime tools accurately on the first try.
    """
    q = (tool_name or "").strip().lower()
    if not q:
        return {
            "server_version": SERVER_VERSION,
            "total_tools": len(TOOLS_SCHEMA),
            "universal_rules": UNIVERSAL_INPUT_RULES,
            "tools_with_detailed_examples": sorted(list(TOOL_FORMAT_EXAMPLES.keys())),
            "all_tools": [
                {
                    "name": t["name"],
                    "required": (t.get("inputSchema") or {}).get("required", []),
                    "params": sorted(list(((t.get("inputSchema") or {}).get("properties") or {}).keys())),
                }
                for t in TOOLS_SCHEMA
            ],
            "tip": "Pass tool_name (exact or partial, e.g. 'batch_import' or 'voucher_class') to get a copy-paste JSON example and CSV template.",
        }

    # Exact or substring match against TOOLS_SCHEMA
    matches = [t for t in TOOLS_SCHEMA if t["name"].lower() == q]
    if not matches:
        matches = [t for t in TOOLS_SCHEMA if q in t["name"].lower()]
    if not matches:
        return {
            "found": False,
            "query": tool_name,
            "available_tools": [t["name"] for t in TOOLS_SCHEMA],
        }

    guides = []
    for t in matches[:5]:
        tname = t["name"]
        inp = t.get("inputSchema") or {}
        props = inp.get("properties") or {}
        req = inp.get("required") or []
        ex = TOOL_FORMAT_EXAMPLES.get(tname, {})
        # Build auto-generated minimal example if not hardcoded
        if "exact_example_call" in ex:
            example_call = ex["exact_example_call"]
        else:
            example_call = {}
            for rk in req:
                ptype = (props.get(rk) or {}).get("type", "string")
                example_call[rk] = "<value>" if ptype == "string" else (0 if ptype in ("integer", "number") else ([] if ptype == "array" else {}))
            if "dry_run" in props:
                example_call["dry_run"] = True

        guides.append({
            "tool_name": tname,
            "description": t.get("description", ""),
            "required_fields": req,
            "parameters": {
                k: {
                    "type": v.get("type", "any"),
                    **({"enum": v["enum"]} if "enum" in v else {}),
                    **({"default": v["default"]} if "default" in v else {}),
                    "description": v.get("description", ""),
                }
                for k, v in props.items()
            },
            "exact_example_call": example_call,
            **({"file_format_example": ex["file_format_example"]} if "file_format_example" in ex else {}),
            **({"do_not_mistakes": ex["do_not_mistakes"]} if "do_not_mistakes" in ex else {}),
        })

    return {
        "found": True,
        "universal_rules": UNIVERSAL_INPUT_RULES,
        "guides": guides,
    }


def _wa_http_get(path: str, timeout: int = 10) -> dict:
    base = os.environ.get("WHATSAPP_BRIDGE_URL", "http://127.0.0.1:8765").rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}{path}", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        return {"ok": False, "error": f"WhatsApp Bridge ({base}) unreachable: {e}. Run Start_WhatsApp_Bridge.bat."}


def _wa_http_post(path: str, payload: dict, timeout: int = 15) -> dict:
    base = os.environ.get("WHATSAPP_BRIDGE_URL", "http://127.0.0.1:8765").rstrip("/")
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{base}{path}",
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:
        return {"ok": False, "error": f"WhatsApp Bridge ({base}) unreachable: {e}. Run Start_WhatsApp_Bridge.bat."}


def _wa_run_cmd(account: str, action: str, params: dict, timeout_sec: int = 35) -> dict:
    enq = _wa_http_post("/commands/enqueue", {
        "account_label": account,
        "action": action,
        "params": params,
    })
    if not enq.get("id"):
        return enq
    cmd_id = enq["id"]
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        time.sleep(1.0)
        st = _wa_http_get(f"/commands/status?id={urllib.parse.quote(str(cmd_id))}")
        if st.get("status") in ("done", "error") or not st.get("ok", True):
            return st
    return {"ok": False, "id": cmd_id, "status": "timeout", "error": "Timed out waiting for Chrome extension"}


def whatsapp_bridge_clients() -> dict:
    return _wa_http_get("/health")


def whatsapp_list_chats(account: str = "Amit", limit: int = 30) -> dict:
    return _wa_run_cmd(account, "list_chats", {})


def whatsapp_read_chat(chat: str, account: str = "Amit", limit: int = 20, include_images: bool = False) -> dict:
    return _wa_run_cmd(account, "read_chat", {"chat_name": chat, "limit": limit, "include_images": include_images}, timeout_sec=45)


def whatsapp_send_message(chat: str, text: str, account: str = "Amit") -> dict:
    return _wa_run_cmd(account, "send_message", {"chat_name": chat, "text": text}, timeout_sec=30)


def _win_ui_call(func_name: str, **kwargs):
    """Delegate Windows UI automation to windows_ui_mcp_server.py via Dexter venv (or current Python)."""
    venv_py = r"D:\Auto PC Runner\dexter\.venv\Scripts\python.exe"
    py_exe = venv_py if os.path.exists(venv_py) else sys.executable
    srv_dir = os.path.dirname(os.path.abspath(__file__))
    code = (
        f"import sys, json; sys.path.insert(0, {srv_dir!r}); "
        f"import windows_ui_mcp_server as w; "
        f"args = json.loads(sys.stdin.read()); "
        f"res = getattr(w, {func_name!r})(**args); "
        f"print(json.dumps(res, ensure_ascii=False))"
    )
    proc = subprocess.run(
        [py_exe, "-c", code],
        input=json.dumps(kwargs, ensure_ascii=False),
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        return {"ok": False, "error": (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:400]}
    out = (proc.stdout or "").strip()
    return json.loads(out) if out else {"ok": True}


TOOLS_SCHEMA = [
    {
        "name": "win_list_windows",
        "description": "List visible Windows applications with their hwnd, title, and bounding rect.",
        "inputSchema": {
            "type": "object",
            "properties": {"filter_text": {"type": "string", "default": ""}},
        },
    },
    {
        "name": "win_focus_window",
        "description": "Bring a window to the foreground (and optionally maximize it).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "hwnd": {"type": "integer"},
                "maximize": {"type": "boolean", "default": False},
            },
            "required": ["hwnd"],
        },
    },
    {
        "name": "win_capture_screen",
        "description": "Capture the full screen (optionally focusing a window first) and save as JPEG.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_path": {"type": "string"},
                "hwnd": {"type": "integer"},
                "maximize": {"type": "boolean", "default": False},
            },
            "required": ["output_path"],
        },
    },
    {
        "name": "win_click",
        "description": "Click or double-click at physical screen coordinates (x, y).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "clicks": {"type": "integer", "default": 1},
                "delay_sec": {"type": "number", "default": 0.2},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "win_type",
        "description": "Type Unicode text (optionally clicking (x, y) and clearing with Ctrl+A + Backspace first).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "clear_first": {"type": "boolean", "default": False},
                "press_enter": {"type": "boolean", "default": False},
            },
            "required": ["text"],
        },
    },
    {
        "name": "win_key",
        "description": "Press a named key (enter, tab, esc, up, down, left, right, home, end, pageup, pagedown, backspace, delete) or single letter with ctrl=True.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key_name": {"type": "string"},
                "ctrl": {"type": "boolean", "default": False},
                "repeat": {"type": "integer", "default": 1},
            },
            "required": ["key_name"],
        },
    },
    {
        "name": "win_scroll",
        "description": "Scroll mouse wheel at (x, y). Negative delta scrolls down, positive scrolls up.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "delta": {"type": "integer", "default": -360},
                "steps": {"type": "integer", "default": 1},
            },
            "required": ["x", "y"],
        },
    },
    {
        "name": "whatsapp_bridge_clients",
        "description": "Check connected WhatsApp Web Chrome extensions on the local WhatsApp <-> Tally Bridge (http://127.0.0.1:8765).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "whatsapp_list_chats",
        "description": "List recent WhatsApp Web chats/groups via the local Chrome extension bridge.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account": {"type": "string", "default": "Amit", "description": "Connected Chrome extension account label (default: Amit)."},
                "limit": {"type": "integer", "default": 30},
            },
        },
    },
    {
        "name": "whatsapp_read_chat",
        "description": "Open and read latest messages from any WhatsApp Web chat or group via the local Chrome extension bridge.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat": {"type": "string", "description": "Exact or partial WhatsApp chat/group name."},
                "account": {"type": "string", "default": "Amit"},
                "limit": {"type": "integer", "default": 20},
                "include_images": {"type": "boolean", "default": False},
            },
            "required": ["chat"],
        },
    },
    {
        "name": "whatsapp_send_message",
        "description": "Send a WhatsApp reply message to a chat or group via the local Chrome extension bridge.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "chat": {"type": "string", "description": "Exact or partial WhatsApp chat/group name."},
                "text": {"type": "string", "description": "Message text to send."},
                "account": {"type": "string", "default": "Amit"},
            },
            "required": ["chat", "text"],
        },
    },
    {
        "name": "list_allowed_files",
        "description": "List allowed document folders or files inside an allowed folder on the local PC.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "folder_path": {
                    "type": "string",
                    "description": "Full folder path inside allowed directories. Leave empty to list allowed root folders."
                },
                "pattern": {
                    "type": "string",
                    "description": "Optional glob filter like '*.pdf' or '*.xlsx' (default '*')."
                }
            }
        }
    },
    {
        "name": "read_allowed_document",
        "description": "Read text content of a document (.pdf, .docx, .xlsx, .csv, .txt, .json) from an allowed local folder.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Exact full path of the file inside an allowed folder."
                }
            },
            "required": ["file_path"]
        }
    },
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
        "description": "Post a Purchase voucher (GST or Non-GST) into TallyPrime in Item-Wise Invoice Voucher View (when items[] is provided) or Accounting Voucher mode.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "date": {"type": "string"},
                "party_name": {"type": "string"},
                "invoice_no": {"type": "string"},
                "taxable_amount": {"type": "number", "default": 0},
                "purchase_ledger": {"type": "string", "default": "Purchases (Manual Register)"},
                "items": {
                    "type": "array",
                    "description": "Optional list of stock items for Item-Wise Invoice Voucher View: [{stock_item, qty, unit, rate, amount, purchase_ledger, descriptions}]",
                    "items": {"type": "object"},
                },
                "extra_ledgers": {
                    "type": "array",
                    "description": "Optional extra expense ledgers (e.g. Freight/Loading): [{ledger, amount}]",
                    "items": {"type": "object"},
                },
                "tax_entries": {
                    "type": "array",
                    "description": "Optional multi-rate tax entries: [{ledger, amount}]",
                    "items": {"type": "object"},
                },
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
            "required": ["date", "party_name", "invoice_no"],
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
        "name": "tally_run_ca_compliance_audit",
        "description": "Run a 100% local Indian CA / ICAI / Income Tax / GST compliance audit on live TallyPrime books: checks Negative Cash dates, Sec 40A(3) cash payments > Rs.10,000, Sec 269ST cash receipts >= Rs.2,00,000, Sec 43B(h) MSME payables > 15/45 days, Duplicate Purchase Invoices, FY 2025-26/2026-27 TDS thresholds (194C/194H/194I/194J/194Q + Sec 206AA missing PAN), non-zero Suspense Account, and narration-less Journals.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_date": {"type": "string", "description": "Start date YYYY-MM-DD"},
                "to_date": {"type": "string", "description": "End date YYYY-MM-DD"},
                "cash_expense_limit": {"type": "number", "default": 10000},
                "cash_receipt_limit": {"type": "number", "default": 200000},
                "msme_days_limit": {"type": "integer", "default": 45},
                "company": {"type": "string"},
            },
            "required": ["from_date", "to_date"],
        },
    },
    {
        "name": "tally_auto_fill_journal_narrations",
        "description": "Scan existing Journal vouchers in [from_date, to_date] that have blank/missing narrations, auto-generate professional CA-grade narrations from their Dr/Cr ledgers (Salary, Rent, GST Set-Off, Depreciation, etc.), and optionally update them in TallyPrime by MasterID (defaults to dry_run=True).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_date": {"type": "string", "description": "Start date YYYY-MM-DD"},
                "to_date": {"type": "string", "description": "End date YYYY-MM-DD"},
                "include_generic": {"type": "boolean", "default": False, "description": "Also replace generic 'Journal Adjustment' narrations"},
                "max_batch": {"type": "integer", "default": 15, "description": "Max vouchers per batch (capped at 15)"},
                "dry_run": {"type": "boolean", "default": True},
                "company": {"type": "string"},
            },
            "required": ["from_date", "to_date"],
        },
    },
    {
        "name": "tally_post_month_end_accruals",
        "description": "Automatically post (or preview with dry_run=True) month-end Due/Provision Journal entries (Salary Due, Rent Due, Electricity/Utility Due, etc.) on the exact last date of the given month. In mode='from_previous_month', learns from last month's recurring Due Journals, refreshes the month narration, and skips duplicates; in mode='custom', posts from an explicit accruals list.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "year": {"type": "integer", "description": "4-digit year, e.g. 2026"},
                "month": {"type": "integer", "description": "Month number 1..12"},
                "mode": {"type": "string", "enum": ["from_previous_month", "custom"], "default": "from_previous_month"},
                "accruals": {"type": "array", "items": {"type": "object"}, "description": "For custom mode: list of {expense_ledger, payable_ledger, amount, label?, narration?}"},
                "include_keywords": {"type": "array", "items": {"type": "string"}},
                "dry_run": {"type": "boolean", "default": True},
                "company": {"type": "string"},
            },
            "required": ["year", "month"],
        },
    },
    {
        "name": "tally_close_monthly_gst_ledgers",
        "description": "Full CA-style month-end GST closing workflow: (1) Posts a balanced Journal debiting full Output IGST/CGST/SGST (closing them to 0.00), crediting Input IGST/CGST/SGST for Rule 88A utilized ITC (leaving exact carry-forward ITC), and crediting GST Payable for net cash payable (+ optional late fee/interest); (2) Optionally posts the Bank Payment voucher (Dr GST Payable / Cr Bank with PMT-06 CPIN) so GST Payable also closes to 0.00. Defaults to dry_run=True.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_date": {"type": "string", "description": "Period start YYYY-MM-DD (if auto-fetching live Tally balances)"},
                "to_date": {"type": "string", "description": "Period end YYYY-MM-DD"},
                "journal_date": {"type": "string", "description": "Closing Journal date YYYY-MM-DD (defaults to to_date)"},
                "output_igst": {"type": "number"},
                "output_cgst": {"type": "number"},
                "output_sgst": {"type": "number"},
                "input_igst": {"type": "number"},
                "input_cgst": {"type": "number"},
                "input_sgst": {"type": "number"},
                "late_fee": {"type": "number", "default": 0},
                "interest": {"type": "number", "default": 0},
                "output_igst_ledger": {"type": "string", "default": "Output IGST"},
                "output_cgst_ledger": {"type": "string", "default": "Output CGST"},
                "output_sgst_ledger": {"type": "string", "default": "Output SGST"},
                "input_igst_ledger": {"type": "string", "default": "Input IGST"},
                "input_cgst_ledger": {"type": "string", "default": "Input CGST"},
                "input_sgst_ledger": {"type": "string", "default": "Input SGST"},
                "gst_payable_ledger": {"type": "string", "default": "GST Payable"},
                "bank_ledger": {"type": "string", "description": "Optional Bank ledger name to also post Entry 2 (PMT-06 Challan payment)"},
                "payment_date": {"type": "string", "description": "Bank payment date YYYY-MM-DD"},
                "cpin": {"type": "string", "description": "Optional GST PMT-06 Challan CPIN number"},
                "dry_run": {"type": "boolean", "default": True},
                "company": {"type": "string"},
            },
            "required": [],
        },
    },
    {
        "name": "tally_save_company_profile",
        "description": "Save a reusable snapshot of TallyPrime Company F11 Features, all Voucher Type settings (Sales default bank, print title, declaration, jurisdiction, numbering), Print Layout dimensions (height/width/margins/bank display), and local Tally.cfg/tally.ini files into profiles/<profile_name>/ so lost settings can be restored anytime or applied to a new company.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile_name": {"type": "string", "description": "Profile name, e.g. 'padmanabh_solar_master'"},
                "print_settings": {"type": "object", "description": "Optional dict of invoice_height_inches, invoice_width_inches, top_margin_inches, left_margin_inches, show_bank_details, default_bank_ledger, declaration_text, jurisdiction, copies"},
                "include_tally_cfg": {"type": "boolean", "default": True},
                "company": {"type": "string"},
            },
            "required": ["profile_name"],
        },
    },
    {
        "name": "tally_list_company_profiles",
        "description": "List all saved TallyPrime company settings profiles (F11 features, voucher types, print layout, Tally.cfg backups).",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "tally_restore_company_profile",
        "description": "Restore a saved TallyPrime company settings profile (F11 Features, Voucher Type default bank/print title/declaration/jurisdiction, and optionally Tally.cfg print height/width/margins) onto the same company or a new company. Defaults to dry_run=True.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile_name": {"type": "string"},
                "target_company": {"type": "string", "description": "Target company name (defaults to active/source company)"},
                "restore_features": {"type": "boolean", "default": True},
                "restore_voucher_types": {"type": "boolean", "default": True},
                "voucher_types_filter": {"type": "array", "items": {"type": "string"}, "description": "Optional subset e.g. ['Sales', 'Purchase']"},
                "override_bank_ledger": {"type": "string", "description": "Optional override for Sales invoice default bank ledger"},
                "restore_tally_cfg": {"type": "boolean", "default": False, "description": "Also restore backed-up Tally.cfg / tally.ini (creates .bak first)"},
                "dry_run": {"type": "boolean", "default": True},
            },
            "required": ["profile_name"],
        },
    },
    {
        "name": "tally_recover_after_crash",
        "description": "One-click crash recovery if TallyPrime closes/crashes after an error dialog: restores backed-up Tally.cfg/tally.ini BEFORE relaunching TallyPrime (preserving print height/width/margins), relaunches TallyPrime, and re-applies saved Company F11 Features & Voucher Type settings (Sales default bank, print title, declaration) from '_auto_last_good' or any saved profile. Defaults to dry_run=True.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile_name": {"type": "string", "default": "_auto_last_good"},
                "target_company": {"type": "string"},
                "restore_tally_cfg": {"type": "boolean", "default": True},
                "relaunch_tally": {"type": "boolean", "default": True},
                "restore_features": {"type": "boolean", "default": True},
                "restore_voucher_types": {"type": "boolean", "default": True},
                "dry_run": {"type": "boolean", "default": True},
            },
            "required": [],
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
    {
        "name": "tally_create_voucher_class",
        "description": (
            "Create or update an auto-GST Voucher Class inside a TallyPrime Voucher Type (e.g. Sales or Purchase) "
            "so CGST/SGST/IGST and Round-Off auto-calculate without manual tax ledger selection on every invoice. "
            "Supports tax_mode='exclusive' or 'inclusive'. Defaults to dry_run=True."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "class_name": {"type": "string", "description": "Voucher Class name (e.g. 'GST Local Sales', 'GST Interstate Sales', 'GST Purchase')."},
                "voucher_type": {"type": "string", "default": "Sales", "description": "Parent Voucher Type (default 'Sales'; also 'Purchase')."},
                "default_account_ledger": {"type": "string", "description": "Default Sales/Purchase ledger (e.g. 'GST Sales')."},
                "tax_ledgers": {
                    "type": "array",
                    "items": {},
                    "description": "List of GST ledger names (e.g. ['Output CGST', 'Output SGST']) or dicts with ledger_name/method_type/rate.",
                },
                "round_off_ledger": {"type": "string", "description": "Optional Round-Off ledger name (e.g. 'Round Off') for Normal Rounding to 1."},
                "tax_mode": {"type": "string", "enum": ["exclusive", "inclusive"], "default": "exclusive"},
                "company": {"type": "string", "description": "Target company name (optional)."},
                "dry_run": {"type": "boolean", "default": True},
            },
            "required": ["class_name"],
        },
    },
    {
        "name": "tally_batch_import_vouchers",
        "description": (
            "High-speed bulk importer for CSV or JSON files (Sales, Purchase, Payment, Receipt, Journal). "
            "Validates all rows up front with a structured Exceptions Report, skips duplicates, supports reusable "
            "saved column mapping templates (mapping_template_name), optionally pre-creates missing party masters, "
            "and posts valid vouchers in chunked single-HTTP-POST XML batches (10x-20x faster than one-by-one). Defaults to dry_run=True."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Absolute path to local .csv or .json file. Expected CSV headers (auto-detected or via column_map): Sales/Purchase -> date,party,invoice_no,gstin,state,taxable,cgst,sgst,igst,round_off,narration; Payment/Receipt -> date,party,amount,bank_ledger,narration; Journal -> date,party,cr_ledger,amount,narration."},
                "voucher_type": {"type": "string", "enum": ["Purchase", "Sales", "Payment", "Receipt", "Journal"], "default": "Purchase"},
                "column_map": {"type": "object", "description": "Optional logical-to-CSV column mapping (e.g. {'date': 'Bill Date', 'party': 'Party Name', 'taxable': 'Taxable Val'})."},
                "mapping_template_name": {"type": "string", "description": "Save or load a reusable mapping template across all companies."},
                "default_account_ledger": {"type": "string", "description": "Default Sales/Purchase ledger name."},
                "default_bank_or_cash_ledger": {"type": "string", "description": "Default Bank/Cash ledger for Payment/Receipt imports."},
                "cgst_ledger": {"type": "string"},
                "sgst_ledger": {"type": "string"},
                "igst_ledger": {"type": "string"},
                "ignore_duplicates": {"type": "boolean", "default": True},
                "auto_create_missing_masters": {"type": "boolean", "default": False},
                "chunk_size": {"type": "integer", "default": 50, "description": "Vouchers per HTTP POST batch (1-100)."},
                "company": {"type": "string"},
                "dry_run": {"type": "boolean", "default": True},
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "tally_reconcile_bank_statement",
        "description": (
            "Automated Bank Reconciliation from a local bank statement CSV against TallyPrime's Bank Ledger. "
            "Finds exact matches, ±N-day probable matches, uncleared book entries, and unmatched bank lines with "
            "auto-suggested Payment/Receipt/Contra vouchers. Set auto_post_unmatched=True and dry_run=False to batch-post missing entries."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "csv_path": {"type": "string", "description": "Path to bank statement CSV file. Auto-detects headers like Txn Date/Date, Description/Narration, Ref No/UTR, Debit/Withdrawal, Credit/Deposit (or pass custom column_map)."},
                "bank_ledger": {"type": "string", "description": "Exact Bank ledger name in TallyPrime."},
                "from_date": {"type": "string", "description": "Optional start date (YYYY-MM-DD or YYYYMMDD)."},
                "to_date": {"type": "string", "description": "Optional end date (YYYY-MM-DD or YYYYMMDD)."},
                "tolerance_days": {"type": "integer", "default": 3},
                "column_map": {"type": "object", "description": "Optional custom CSV header mapping for date/narration/debit/credit/ref."},
                "auto_post_unmatched": {"type": "boolean", "default": False},
                "company": {"type": "string"},
                "dry_run": {"type": "boolean", "default": True},
            },
            "required": ["csv_path", "bank_ledger"],
        },
    },
    {
        "name": "tally_duplicate_voucher",
        "description": (
            "Programmatic Alt+2 voucher clone: fetches an existing voucher by master_id, strips unique GUID/MASTERID/IRN tags, "
            "applies new_date/number/reference/narration/amount_multiplier, and posts a clean duplicate. Defaults to dry_run=True."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "master_id": {"type": "string", "description": "Source voucher MASTERID."},
                "source_date": {"type": "string", "description": "Source voucher date (YYYY-MM-DD or YYYYMMDD)."},
                "new_date": {"type": "string", "description": "Target date for the cloned voucher."},
                "new_voucher_number": {"type": "string"},
                "new_reference": {"type": "string"},
                "new_narration": {"type": "string"},
                "amount_multiplier": {"type": "number", "default": 1.0},
                "company": {"type": "string"},
                "dry_run": {"type": "boolean", "default": True},
            },
            "required": ["master_id", "source_date", "new_date"],
        },
    },
    {
        "name": "tally_speed_diagnostics",
        "description": (
            "Audit local TallyPrime performance & speed setup: XML port latency (ms), company data folder sizes (>500 MB split check), "
            "free disk space on data drive, backup path isolation, crash-recovery profile status, and actionable Speed Score (0-100). "
            "Example: {} (no required args)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "data_dir": {"type": "string", "description": "Optional Tally data directory override."},
                "company": {"type": "string"},
            },
        },
    },
    {
        "name": "tally_get_tool_format_guide",
        "description": (
            "CALL THIS FIRST whenever you are unsure how to format arguments, dates, JSON payloads, or CSV columns for any TallyPrime tool. "
            "Returns universal formatting rules, exact copy-paste JSON call examples, CSV/JSON file header templates, and common mistakes to avoid."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tool_name": {
                    "type": "string",
                    "description": "Exact or partial tool name (e.g. 'batch_import', 'voucher_class', 'reconcile_bank', 'depreciation', 'forensic'). Leave empty for overview of all 54 tools.",
                },
            },
        },
    },
    {
        "name": "tally_run_forensic_anomaly_scan",
        "description": (
            "Big-4 style full-population forensic audit on TallyPrime vouchers: Benford's Law first-digit analysis, "
            "split-transaction detection below ₹10k/₹50k/₹2L thresholds, near-duplicate entries within 7 days, "
            "round-number journals/payments, and Sunday postings."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "from_date": {"type": "string", "description": "Start date (YYYY-MM-DD or YYYYMMDD)."},
                "to_date": {"type": "string", "description": "End date (YYYY-MM-DD or YYYYMMDD)."},
                "company": {"type": "string"},
            },
            "required": ["from_date", "to_date"],
        },
    },
    {
        "name": "tally_compute_and_post_depreciation",
        "description": (
            "Compute Income Tax Act block-of-assets WDV depreciation (with automatic 180-day half-rate rule) "
            "and optionally post the balanced year-end Depreciation Journal Voucher. Defaults to dry_run=True."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "assets": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "List of asset block dicts: {ledger_name, asset_class (e.g. computers_and_software, furniture, plant_and_machinery, motor_car, commercial_building, solar_and_renewable) OR rate_pct, opening_wdv, additions: [{date, amount}], deletions}.",
                },
                "fy_end_date": {"type": "string", "default": "2027-03-31", "description": "FY closing date (YYYY-MM-DD)."},
                "depreciation_expense_ledger": {"type": "string", "default": "Depreciation"},
                "company": {"type": "string"},
                "dry_run": {"type": "boolean", "default": True},
            },
            "required": ["assets"],
        },
    },
    {
        "name": "tally_get_cfo_ratio_scorecard",
        "description": (
            "Compute CFO-grade financial ratios & working capital health scorecard (Gross/Net Profit Margin, "
            "Current Ratio, Working Capital, Debt-to-Equity, Cash/Bank Liquidity) with HEALTHY/WATCH/CRITICAL alerts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "company": {"type": "string"},
            },
        },
    },
    {
        "name": "tally_analyze_inventory_health",
        "description": (
            "Analyze live TallyPrime stock items for negative stock (GST/audit red flag), zero stock, "
            "low-stock reorder alerts, and top capital-locking inventory items."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "reorder_threshold": {"type": "number", "default": 5.0},
                "company": {"type": "string"},
            },
        },
    },
    {
        "name": "tally_generate_collection_reminders_and_cashflow",
        "description": (
            "Generate a working-capital cashflow projection (Cash/Bank + Receivables - Payables) and "
            "ready-to-send polite WhatsApp/Email payment reminder drafts (English or Hinglish) for overdue debtors."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "overdue_days": {"type": "integer", "default": 30},
                "language": {"type": "string", "enum": ["english", "hinglish"], "default": "english"},
                "sender_name": {"type": "string"},
                "company": {"type": "string"},
            },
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
    "win_list_windows": lambda args: _win_ui_call("win_list_windows", **args),
    "win_focus_window": lambda args: _win_ui_call("win_focus_window", **args),
    "win_capture_screen": lambda args: _win_ui_call("win_capture_screen", **args),
    "win_click": lambda args: _win_ui_call("win_click", **args),
    "win_type": lambda args: _win_ui_call("win_type", **args),
    "win_key": lambda args: _win_ui_call("win_key", **args),
    "win_scroll": lambda args: _win_ui_call("win_scroll", **args),
    "whatsapp_bridge_clients": lambda args: whatsapp_bridge_clients(),
    "whatsapp_list_chats": lambda args: whatsapp_list_chats(**args),
    "whatsapp_read_chat": lambda args: whatsapp_read_chat(**args),
    "whatsapp_send_message": lambda args: whatsapp_send_message(**args),
    "list_allowed_files": lambda args: list_allowed_files(**args),
    "read_allowed_document": lambda args: read_allowed_document(**args),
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
    "tally_run_ca_compliance_audit": lambda args: tool_run_ca_compliance_audit(**args),
    "tally_auto_fill_journal_narrations": lambda args: tool_auto_fill_journal_narrations(**args),
    "tally_post_month_end_accruals": lambda args: tool_post_month_end_accruals(**args),
    "tally_close_monthly_gst_ledgers": lambda args: tool_close_monthly_gst_ledgers(**args),
    "tally_save_company_profile": lambda args: tool_save_company_profile(**args),
    "tally_list_company_profiles": lambda args: tool_list_company_profiles(**args),
    "tally_restore_company_profile": lambda args: tool_restore_company_profile(**args),
    "tally_recover_after_crash": lambda args: tool_recover_after_crash(**args),
    "tally_extract_bill_local": lambda args: tool_extract_bill_local(**args),
    "tally_create_voucher_class": lambda args: tool_create_voucher_class(**args),
    "tally_batch_import_vouchers": lambda args: tool_batch_import_vouchers(**args),
    "tally_reconcile_bank_statement": lambda args: tool_reconcile_bank_statement(**args),
    "tally_duplicate_voucher": lambda args: tool_duplicate_voucher(**args),
    "tally_speed_diagnostics": lambda args: tool_speed_diagnostics(**args),
    "tally_get_tool_format_guide": lambda args: tool_get_tool_format_guide(**args),
    "tally_run_forensic_anomaly_scan": lambda args: tool_run_forensic_anomaly_scan(**args),
    "tally_compute_and_post_depreciation": lambda args: tool_compute_and_post_depreciation(**args),
    "tally_get_cfo_ratio_scorecard": lambda args: tool_get_cfo_ratio_scorecard(**args),
    "tally_analyze_inventory_health": lambda args: tool_analyze_inventory_health(**args),
    "tally_generate_collection_reminders_and_cashflow": lambda args: tool_generate_collection_reminders_and_cashflow(**args),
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
                if t_name in MUTATING_TOOLS and t_name not in ("tally_save_company_profile", "tally_restore_company_profile", "tally_recover_after_crash") and not t_args.get("dry_run"):
                    _maybe_auto_snapshot_profile(company=t_args.get("company", ""))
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
                err_msg = str(e)
                if isinstance(e, (TypeError, ValueError, KeyError)):
                    err_msg += _build_schema_hint(t_name)
                if any(k in err_msg.lower() for k in ("connection refused", "remote end closed", "winerror 10061", "connection reset", "cannot reach tally")):
                    err_msg += " | RECOVERY TIP: TallyPrime may have crashed/closed. Run tally_recover_after_crash(profile_name='_auto_last_good', dry_run=False) to restore Tally.cfg, relaunch TallyPrime, and re-apply your saved F11 & Voucher Type settings."
                if t_name in MUTATING_TOOLS:
                    _append_audit_log(t_name, t_args, status="error", error=err_msg)
                _send_jsonrpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "isError": True,
                        "content": [{"type": "text", "text": f"Error: {err_msg}"}],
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
    elif cmd == "auto-narrate":
        if len(argv) < 3:
            raise SystemExit("Usage: --cli auto-narrate <from_date> <to_date> [--apply]")
        apply_flag = "--apply" in argv[3:]
        print(json.dumps(tool_auto_fill_journal_narrations(argv[1], argv[2], dry_run=not apply_flag), indent=2))
    elif cmd == "save-profile":
        if len(argv) < 2:
            raise SystemExit("Usage: --cli save-profile <profile_name>")
        print(json.dumps(tool_save_company_profile(argv[1]), indent=2))
    elif cmd == "list-profiles":
        print(json.dumps(tool_list_company_profiles(), indent=2))
    elif cmd == "recover-crash":
        prof = argv[1] if len(argv) > 1 and not argv[1].startswith("--") else AUTO_PROFILE_NAME
        apply_flag = "--apply" in argv[1:]
        print(json.dumps(tool_recover_after_crash(profile_name=prof, dry_run=not apply_flag), indent=2))
    elif cmd == "restore-profile":
        if len(argv) < 2:
            raise SystemExit("Usage: --cli restore-profile <profile_name> [--apply]")
        apply_flag = "--apply" in argv[2:]
        print(json.dumps(tool_restore_company_profile(argv[1], dry_run=not apply_flag), indent=2))
    elif cmd == "close-gst":
        if len(argv) < 3:
            raise SystemExit("Usage: --cli close-gst <from_date> <to_date> [bank_ledger] [--apply]")
        apply_flag = "--apply" in argv[3:]
        bank_arg = argv[3] if len(argv) > 3 and not argv[3].startswith("--") else ""
        print(json.dumps(tool_close_monthly_gst_ledgers(from_date=argv[1], to_date=argv[2], bank_ledger=bank_arg, dry_run=not apply_flag), indent=2))
    elif cmd == "month-end-due":
        if len(argv) < 3:
            raise SystemExit("Usage: --cli month-end-due <year> <month> [--apply]")
        apply_flag = "--apply" in argv[3:]
        print(json.dumps(tool_post_month_end_accruals(int(argv[1]), int(argv[2]), dry_run=not apply_flag), indent=2))
    elif cmd == "ca-audit":
        if len(argv) < 3:
            raise SystemExit("Usage: --cli ca-audit <from_date> <to_date>")
        print(json.dumps(tool_run_ca_compliance_audit(argv[1], argv[2]), indent=2))
    elif cmd == "financials":
        print(json.dumps(tool_get_financial_summary(), indent=2))
    elif cmd == "outstanding":
        bt = argv[1] if len(argv) >= 2 else "Receivables"
        print(json.dumps(tool_get_outstanding_bills(bill_type=bt), indent=2))
    elif cmd == "reconcile-2b" and len(argv) >= 4:
        print(json.dumps(tool_reconcile_gstr2b(gstr2b_path=argv[1], from_date=argv[2], to_date=argv[3]), indent=2))
    elif cmd == "speed-check":
        print(json.dumps(tool_speed_diagnostics(), indent=2))
    elif cmd == "format-guide":
        tn = argv[1] if len(argv) >= 2 else ""
        print(json.dumps(tool_get_tool_format_guide(tool_name=tn), indent=2))
    elif cmd == "forensic" and len(argv) >= 3:
        print(json.dumps(tool_run_forensic_anomaly_scan(argv[1], argv[2]), indent=2))
    elif cmd == "cfo-ratios":
        print(json.dumps(tool_get_cfo_ratio_scorecard(), indent=2))
    elif cmd == "inventory-health":
        print(json.dumps(tool_analyze_inventory_health(), indent=2))
    elif cmd == "reminders":
        lang = argv[1] if len(argv) >= 2 else "hinglish"
        print(json.dumps(tool_generate_collection_reminders_and_cashflow(language=lang), indent=2))
    elif cmd == "batch-import" and len(argv) >= 2:
        vt = argv[2] if len(argv) >= 3 and not argv[2].startswith("--") else "Purchase"
        apply_flag = "--apply" in argv[2:]
        print(json.dumps(tool_batch_import_vouchers(file_path=argv[1], voucher_type=vt, dry_run=not apply_flag), indent=2))
    elif cmd == "reconcile-bank" and len(argv) >= 3:
        apply_flag = "--apply" in argv[3:]
        print(json.dumps(tool_reconcile_bank_statement(csv_path=argv[1], bank_ledger=argv[2], auto_post_unmatched=apply_flag, dry_run=not apply_flag), indent=2))
    else:
        print("Usage: python tally_mcp_server.py --cli [status|companies|company-info [name]|create-company <name> [--state S] [--fy YYYY-MM-DD] [--gstin G] [--mode ui|clone] [--template CODE] [--dry-run] [--default]|select <name|code> [--default]|launch [code]|vouchers|ledgers [group]|stock [search]|gst [from] [to]|validate-gstin <GSTIN>]")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--cli":
        run_cli(sys.argv[2:])
    else:
        run_mcp_stdio()
