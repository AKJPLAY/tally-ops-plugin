#!/usr/bin/env python3
"""
Local TallyPrime MCP Server & CLI Bridge (Zero External Dependencies) — v2.0.0
Talks directly to TallyPrime XML HTTP Server (default http://127.0.0.1:9000).
All Tally operations, GSTIN validation, duplicate checks, 70:30 solar sales
invoices, safe Master-ID alter/cancel, bank reconciliation, GST audits, and
CSV/JSON imports run 100% locally with zero cloud/Google API calls.
"""

from collections import defaultdict
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

SERVER_VERSION = "2.0.0"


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


def tool_list_data_companies() -> dict:
    ini = _read_tally_ini()
    disk_folders = []
    data_dir = ini["data_dir"]
    if os.path.isdir(data_dir):
        for entry in sorted(os.listdir(data_dir)):
            full = os.path.join(data_dir, entry)
            if os.path.isdir(full) and entry.isdigit():
                disk_folders.append(entry)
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
    pincode: str = "",
    mobile: str = "",
    email: str = "",
    opening_balance: float = None,
    opening_drcr: str = "Cr",
    bill_wise: bool = True,
    gst_applicable: str = "",
    gst_reg_type: str = "",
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
        "<COUNTRYOFRESIDENCE>India</COUNTRYOFRESIDENCE>",
    ]
    if bill_wise:
        parts.append("<ISBILLWISEON>Yes</ISBILLWISEON>")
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
) -> str:
    dt = norm_date(date)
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
    <PARTYLEDGERNAME>{party_esc}</PARTYLEDGERNAME>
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
    st_esc = xml_escape((state or "Rajasthan").strip())
    pin_esc = xml_escape(str(pincode or "").strip())
    reg_esc = xml_escape((gst_reg_type or "Unregistered/Consumer").strip())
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
      <COUNTRYOFRESIDENCE>India</COUNTRYOFRESIDENCE>
      <PARTYPINDETAILS>{pin_esc}</PARTYPINDETAILS>
      <PLACEOFSUPPLY>{st_esc}</PLACEOFSUPPLY>
      <CONSIGNEESTATENAME>{st_esc}</CONSIGNEESTATENAME>
      <CONSIGNEECOUNTRYNAME>India</CONSIGNEECOUNTRYNAME>
      <CONSIGNEEPINCODE>{pin_esc}</CONSIGNEEPINCODE>
      <GSTREGISTRATIONTYPE>{reg_esc}</GSTREGISTRATIONTYPE>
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
        "description": "List all Tally company folders on disk (from tally.ini), default startup company, and currently loaded companies in TallyPrime.",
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
                _send_jsonrpc({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(result, indent=2, ensure_ascii=False)}],
                    },
                })
            except Exception as e:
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
    else:
        print("Usage: python tally_mcp_server.py --cli [status|companies|select <name|code> [--default]|launch [code]|vouchers|ledgers [group]|stock [search]|gst [from] [to]|validate-gstin <GSTIN>]")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--cli":
        run_cli(sys.argv[2:])
    else:
        run_mcp_stdio()
