# TallyPrime Local Operations — Always-On Safety Rules & Anti-Error Guardrails

## 1. Tool-First & Local-First Rules
- Always prefer `tally-local` MCP tools (`tally_check_connection`, `tally_list_data_companies`, `tally_select_company`, `tally_launch`, `tally_get_company_details`, `tally_create_company`, `tally_configure_company_features`, `tally_validate_gstin`, `tally_list_ledgers`, `tally_get_stock_items`, `tally_get_voucher_summary`, `tally_get_bank_statement`, `tally_get_gst_summary`, `tally_create_or_update_ledger`, `tally_post_purchase_voucher`, `tally_post_sales_voucher`, `tally_post_payment_receipt`, `tally_alter_or_cancel_voucher`, `tally_import_csv_purchases`, `tally_extract_bill_local`) for all TallyPrime operations instead of ad-hoc PowerShell XML scripts.
- Keep cloud AI / Vision API usage strictly to reading unstructured photos or handwritten pages; run all GSTIN checksums, CSV/JSON imports, and Tally HTTP calls 100% locally.
- Take cold Tally data backups only before bulk alterations/deletions or month-end/GST filing — not after routine daily bank entries.
- Always import bulk masters in batches of at most 10 and bulk vouchers in batches of at most 20–25, testing 1–2 items first before bulk posting.
- Never commit `local.env` to Git; keep per-PC Tally paths and default company names strictly in `local.env`.

## 2. Strict Code & Repo Guardrails (DO NOT Do X → Otherwise Error Y)
- **DO NOT edit `server/tally_mcp_server.py` without running `py -3 -m py_compile server/tally_mcp_server.py` and `py -3 -m unittest discover -s tests -v` immediately afterward** → otherwise unescaped quotes/backslashes or regressions cause `SyntaxError` / `unterminated string literal` and crash the MCP server on startup.
- **DO NOT add a tool to `TOOLS_SCHEMA` without registering the exact same name in `TOOL_HANDLERS` (or vice versa)** → otherwise MCP clients hit `Unknown tool: <name>` JSON-RPC errors at runtime.
- **DO NOT import third-party `pip` packages (e.g., `requests`, `pyautogui`, `lxml`, `pandas`) inside `server/tally_mcp_server.py`** → otherwise causes `ModuleNotFoundError` on PCs running standard zero-dependency Python 3 (`py -3`).
- **DO NOT print debug or status text to `sys.stdout` during MCP stdio mode** → otherwise corrupts the JSON-RPC 2.0 stream and disconnects Antigravity from `tally-local` (write any debug logs to `sys.stderr` only).
- **DO NOT open files with bare `open(...)` without a `with open(...)` context manager** → otherwise triggers `ResourceWarning: unclosed file` and Windows file-lock errors (`PermissionError: [WinError 32]`) on `tally.ini` or `Company.900`/`.1800`.

## 3. Strict TallyPrime XML & Company Guardrails (DO NOT Do X → Otherwise Error Y)
- **DO NOT send `<COMPANY ACTION="Create">` over HTTP port 9000** → TallyPrime's XML Import API cannot initialize new company folders and fails/ignores the request; always use `tally_create_company` (`mode="ui"`, `mode="clone"`, or `mode="import_zip"`).
- **DO NOT run `tally_create_company(mode="ui")` while TallyPrime has a modal dialog, popup, or voucher screen open** → otherwise `Alt+K → C` keystrokes land in the wrong screen and port 9000 verification times out; always ensure TallyPrime is on Gateway of Tally (and preview with `dry_run=True` first on a new PC).
- **DO NOT pass unescaped `+ ^ % ~ ( ) { } [ ]` or unescaped single quotes into Windows `SendKeys` / PowerShell scripts** → otherwise `SendKeys` treats them as modifier keys or throws a PowerShell syntax error (always route through `_escape_sendkeys()` and `_ps_single_quote()`).
- **DO NOT clone a Tally company folder whose `TranMgr.*` is > 8 KB (`is_likely_blank_template == False`)** → otherwise duplicates an existing company's transactions and GUID into the new folder; only clone verified blank templates (or explicitly set `allow_non_empty_template=True`).
- **DO NOT overwrite an existing numeric company folder (`10001`, `100064`, etc.)** → otherwise permanently destroys live accounting books; always allocate the next unused folder number via `_next_company_folder_number()`.
- **DO NOT set `books_from` earlier than `financial_year_from`, or skip Modulo-36 GSTIN validation (`tally_validate_gstin`)** → otherwise TallyPrime rejects the company/ledger or saves an invalid GSTIN.
- **DO NOT put raw `&`, `<`, `>`, or control characters (`&#4;`) into Tally XML payloads** → otherwise Tally returns `XML request is not well-formed` or Python throws `xml.etree.ElementTree.ParseError` (always use `xml_escape()` and `sanitize_tally_xml()`).
- **DO NOT omit `<NAME.LIST>` or `<PARENT>` when altering a TallyPrime ledger (`ACTION="Alter"`)** → otherwise triggers TallyPrime crash `Software Exception c0000005`.
- **DO NOT alter or delete a voucher without `DATE="{YYYYMMDD}" TAGNAME="Master ID" TAGVALUE="{mid}"` and full `<FETCH>*, ALLINVENTORYENTRIES.*</FETCH>` preservation** → otherwise TallyPrime creates a duplicate voucher or wipes `<BASICUSERDESCRIPTION.LIST>` item descriptions.
- **DO NOT set `<ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>` on `ROUND OFF` in Sales Invoice View (even for negative amounts)** → otherwise flips the sign of the round-off entry and mismatches the invoice total.
- **DO NOT map inventory vouchers to `Not Applicable` units or skip live `BASEUNITS` + `MissingQty == 0` read-back** → otherwise TallyPrime drops stock quantities (**exception:** on `Solar Items With Installation &Commissioning` in 70:30 solar composite invoices, NEVER put quantity or rate; post ONLY `<AMOUNT>`).
- **DO NOT alter any invoice that already has an E-Way Bill or IRN generated** → otherwise breaks GST portal compliance and e-invoicing audit trails.
