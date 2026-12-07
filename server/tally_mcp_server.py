#!/usr/bin/env python3
"""
Local TallyPrime MCP Server & CLI Bridge (Zero External Dependencies)
Talks directly to TallyPrime XML HTTP Server (default http://127.0.0.1:9000).
All Tally operations, GSTIN validation, duplicate checks, and CSV/JSON imports
run 100% locally with zero cloud/Google API calls.
"""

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
DEFAULT_TIMEOUT = int(os.environ.get("TALLY_TIMEOUT", "20"))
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
            # TallyPrime responds in UTF-8 or UTF-16; decode safely
            if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                text = raw.decode("utf-16", errors="replace")
            else:
                text = raw.decode("utf-8", errors="replace")
            # Strip invalid XML control chars like &#4; if raw byte 0x04 appears
            text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
            return text
    except urllib.error.URLError as e:
        raise RuntimeError(f"TallyPrime not reachable at {TALLY_URL}: {e}")
    except TimeoutError:
        raise RuntimeError(
            f"TallyPrime request timed out after {timeout}s. "
            "Ensure TallyPrime is on Gateway of Tally (no modal dialog open)."
        )


def parse_xml_safe(xml_text: str) -> ET.Element:
    # Remove numeric entity &#4; which is invalid in XML 1.0 parsers
    cleaned = re.sub(r"&#0*4;", "", xml_text)
    return ET.fromstring(cleaned)


def parse_import_result(xml_text: str) -> dict:
    try:
        root = parse_xml_safe(xml_text)
    except ET.ParseError:
        return {"raw": xml_text}
    res = {}
    for tag in ("CREATED", "ALTERED", "DELETED", "COMBINED", "IGNORED", "ERRORS", "EXCEPTIONS", "LINEERROR"):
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
# Tally Tool Implementations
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


def _sv_company_tag() -> str:
    """Return <SVCURRENTCOMPANY> tag only when SELECTED_COMPANY is explicitly set."""
    if SELECTED_COMPANY:
        return f"<SVCURRENTCOMPANY>{xml_escape(SELECTED_COMPANY)}</SVCURRENTCOMPANY>"
    return ""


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

    # Resolve missing name or number from live loaded companies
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

    # Check if already running & connected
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

    # Launch detached in current desktop session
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
        "tally_url": TALLY_URL,
        "active_company": active,
        "loaded_companies": companies,
    }


def tool_list_ledgers(group: str = "", search: str = "", include_zero: bool = True) -> dict:
    xml = """<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>LedList</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="LedList">
        <TYPE>Ledger</TYPE>
        <FETCH>Name, Parent, OpeningBalance, ClosingBalance, IncomeTaxNumber, LedgerMobile, Email, LedGSTRegDetails.GSTIN</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    resp = tally_post(xml, timeout=25)
    root = parse_xml_safe(resp)
    group_l = group.strip().lower()
    search_l = search.strip().lower()
    ledgers = []
    for el in root.findall(".//LEDGER"):
        name = el.attrib.get("NAME") or (el.findtext("NAME") or "").strip()
        parent = (el.findtext("PARENT") or "").strip()
        if group_l and group_l not in parent.lower():
            continue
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
    return {"count": len(ledgers), "ledgers": ledgers}


def tool_get_voucher_summary() -> dict:
    xml = """<ENVELOPE>
  <HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>VchSum</ID></HEADER>
  <BODY><DESC>
    <STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES>
    <TDL><TDLMESSAGE>
      <COLLECTION NAME="VchSum">
        <TYPE>Voucher</TYPE>
        <FETCH>VoucherTypeName, Date, Reference, PartyLedgerName</FETCH>
      </COLLECTION>
    </TDLMESSAGE></TDL>
  </DESC></BODY>
</ENVELOPE>"""
    resp = tally_post(xml, timeout=25)
    root = parse_xml_safe(resp)
    by_type = {}
    total = 0
    for v in root.findall(".//COLLECTION/VOUCHER"):
        vt = (v.findtext("VOUCHERTYPENAME") or "Unknown").strip()
        by_type[vt] = by_type.get(vt, 0) + 1
        total += 1
    return {"total_vouchers": total, "by_type": by_type}


def tool_create_or_update_ledger(
    name: str,
    group: str = "Sundry Creditors",
    action: str = "Create",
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

    name_esc = xml_escape(name.strip())
    grp_esc = xml_escape(group.strip())
    act = "Alter" if action.strip().lower() == "alter" else "Create"

    parts = [
        f'<NAME.LIST TYPE="String"><NAME>{name_esc}</NAME></NAME.LIST>',
        f"<PARENT>{grp_esc}</PARENT>",
        "<COUNTRYOFRESIDENCE>India</COUNTRYOFRESIDENCE>",
    ]
    if bill_wise and group.strip() in ("Sundry Creditors", "Sundry Debtors"):
        parts.append("<ISBILLWISEON>Yes</ISBILLWISEON>")
    if gst_applicable.lower() == "not applicable":
        parts.append("<GSTAPPLICABLE>&#4; Not Applicable</GSTAPPLICABLE>")
    if pan:
        parts.append(f"<INCOMETAXNUMBER>{xml_escape(pan.strip().upper())}</INCOMETAXNUMBER>")
    if mobile:
        parts.append(f"<LEDGERMOBILE>{xml_escape(mobile.strip())}</LEDGERMOBILE>")
    if email:
        parts.append(f"<EMAIL>{xml_escape(email.strip())}</EMAIL>")

    if opening_balance is not None:
        signed = -abs(float(opening_balance)) if opening_drcr.strip().lower() == "dr" else abs(float(opening_balance))
        parts.append(f"<OPENINGBALANCE>{fmt_amt(signed)}</OPENINGBALANCE>")

    if address_lines or state or pincode:
        addr_xml = "".join(f"<ADDRESS>{xml_escape(str(line).strip())}</ADDRESS>" for line in (address_lines or []) if str(line).strip())
        mailing = [
            "<LEDMAILINGDETAILS.LIST>",
            "<APPLICABLEFROM>20260401</APPLICABLEFROM>",
            f"<MAILINGNAME>{name_esc}</MAILINGNAME>",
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

    if gstin_clean:
        st_esc = xml_escape(state.strip()) if state else "Rajasthan"
        parts.append(
            "<LEDGSTREGDETAILS.LIST>"
            "<APPLICABLEFROM>20260401</APPLICABLEFROM>"
            "<GSTREGISTRATIONTYPE>Regular</GSTREGISTRATIONTYPE>"
            f"<STATE>{st_esc}</STATE>"
            f"<PLACEOFSUPPLY>{st_esc}</PLACEOFSUPPLY>"
            f"<GSTIN>{gstin_clean}</GSTIN>"
            "</LEDGSTREGDETAILS.LIST>"
        )

    xml = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        "<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>All Masters</REPORTNAME></REQUESTDESC>"
        "<REQUESTDATA><TALLYMESSAGE xmlns:UDF=\"TallyUDF\">"
        f'<LEDGER NAME="{name_esc}" ACTION="{act}">'
        + "".join(parts)
        + "</LEDGER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )
    resp = tally_post(xml, timeout=15)
    return {"ledger": name, "action": act, "result": parse_import_result(resp)}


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
        # Positive round_off increases party Cr -> Dr Round Off (negative); negative round_off -> Cr Round Off (positive)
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


def tool_post_purchase_voucher(**kwargs) -> dict:
    v_xml = _build_purchase_voucher_xml(**kwargs)
    env = (
        "<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>"
        "<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME></REQUESTDESC>"
        f"<REQUESTDATA>{v_xml}</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
    )
    resp = tally_post(env, timeout=15)
    return {"party": kwargs.get("party_name"), "invoice_no": kwargs.get("invoice_no"), "result": parse_import_result(resp)}


def tool_post_payment_receipt(
    date: str,
    party_name: str,
    amount: float,
    voucher_type: str = "Payment",
    contra_ledger: str = "Bank Account",
    narration: str = "",
    bill_ref: str = "",
) -> dict:
    dt = norm_date(date)
    vt = voucher_type.strip().capitalize()
    if vt not in ("Payment", "Receipt", "Journal"):
        raise ValueError("voucher_type must be Payment, Receipt, or Journal")

    amt = abs(float(amount))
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
    <REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME></REQUESTDESC>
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
    return {"voucher_type": vt, "party": party_name, "amount": amt, "result": parse_import_result(resp)}


def tool_import_csv_purchases(csv_path: str, batch_size: int = 20, dry_run: bool = False) -> dict:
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
            "<BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME></REQUESTDESC>"
            f"<REQUESTDATA>{''.join(chunk)}</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"
        )
        res = parse_import_result(tally_post(env, timeout=25))
        total_created += int(res.get("created", 0) or 0)
        total_errors += int(res.get("errors", 0) or 0)
        batch_results.append(res)
    return {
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
                "company_name": {"type": "string", "description": "Exact company name (e.g. JALA ENGINEERING WORKS)"},
                "company_number": {"type": "string", "description": "Numeric company folder code (e.g. 100001)"},
                "set_as_default_startup": {"type": "boolean", "default": False, "description": "Update Load= in tally.ini so TallyPrime auto-opens this company on startup"},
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
                "company_number": {"type": "string", "description": "Optional numeric company code (e.g. 100001) to auto-load on startup"},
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
        "description": "List ledgers in the active TallyPrime company with Opening/Closing balances and GSTINs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "group": {"type": "string", "description": "Optional group filter (e.g. Sundry Creditors)"},
                "search": {"type": "string", "description": "Optional substring filter on ledger name"},
                "include_zero": {"type": "boolean", "description": "Include zero-balance ledgers (default true)"},
            },
            "required": [],
        },
    },
    {
        "name": "tally_get_voucher_summary",
        "description": "Get total voucher count grouped by voucher type in the active TallyPrime company.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "tally_create_or_update_ledger",
        "description": "Safely create or alter a TallyPrime ledger with GSTIN checksum validation and crash-proof XML.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "group": {"type": "string", "default": "Sundry Creditors"},
                "action": {"type": "string", "enum": ["Create", "Alter"], "default": "Create"},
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
                "date": {"type": "string", "description": "YYYY-MM-DD or DD-MM-YYYY"},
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
            },
            "required": ["date", "party_name", "invoice_no", "taxable_amount"],
        },
    },
    {
        "name": "tally_post_payment_receipt",
        "description": "Post a Payment, Receipt, or Journal voucher into TallyPrime.",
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
            },
            "required": ["date", "party_name", "amount"],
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
    "tally_get_voucher_summary": lambda args: tool_get_voucher_summary(),
    "tally_create_or_update_ledger": lambda args: tool_create_or_update_ledger(**args),
    "tally_post_purchase_voucher": lambda args: tool_post_purchase_voucher(**args),
    "tally_post_payment_receipt": lambda args: tool_post_payment_receipt(**args),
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
                    "serverInfo": {"name": "tally-local", "version": "1.0.0"},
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
    else:
        print("Usage: python tally_mcp_server.py --cli [status|companies|select <name|code> [--default]|launch [code]|vouchers|ledgers [group]|validate-gstin <GSTIN>]")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--cli":
        run_cli(sys.argv[2:])
    else:
        run_mcp_stdio()
