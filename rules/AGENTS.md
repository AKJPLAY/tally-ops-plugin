# TallyPrime Local Operations — Always-On Safety Rules & Anti-Error Guardrails

## 1. Tool-First & Local-First Rules
- Always prefer `tally-local` MCP tools (35 tools, including `tally_create_or_update_gst_classification`, `tally_create_or_update_stock_group`, `tally_create_or_update_stock_item`, `tally_create_or_update_ledger`, `tally_backup_company`, `tally_reconcile_gstr2b`, `tally_audit_gstr1_vs_3b`, `tally_batch_fix_uncertain_vouchers`, `tally_compute_gst_setoff`, `tally_get_outstanding_bills`, `tally_get_ledger_statement`, `tally_get_financial_summary`) instead of ad-hoc PowerShell XML scripts.
- Follow `skills/tally-professional-accounting/SKILL.md` for all master creation, GST hierarchy, and voucher entry.
- Keep cloud AI / Vision API usage strictly to reading unstructured photos or handwritten pages; run all GSTIN checksums, CSV/JSON imports, GSTR-2B reconciliation, Rule 88A ITC math, and Tally HTTP calls 100% locally.
- Take cold Tally data backups via `tally_backup_company` before bulk alterations/deletions or month-end/GST filing.
- Always import bulk masters in batches of at most 10, batch-fix Uncertain vouchers in batches of at most 10 (`tally_batch_fix_uncertain_vouchers`), and bulk-import vouchers in batches of at most 20–25.
- Never commit `local.env`, `logs/`, or `backups/` to Git.

## 2. Strict Professional Accounting & GST Hierarchy Guardrails (DO NOT Do X → Otherwise Error Y)
- **DO NOT hardcode GST rates & HSN inside dozens of individual Stock Items that share the same HSN/rate** → otherwise future GST rate changes require editing every item manually and cause mismatched tax bills; create a reusable **GST Classification** (`tally_create_or_update_gst_classification`) and link **Stock Groups** (`tally_create_or_update_stock_group`) or **Stock Items** (`gst_source="gst_classification"` or `"stock_group"`).
- **DO NOT create Units without official GST UQC (`REPORTINGUQCNAME`, e.g. `NOS-NUMBERS`) or Stock Items with `BASEUNITS="Not Applicable"`** → otherwise GSTR-1 Table 12 HSN Summary rejects UQC and Sales invoices suffer `MissingQty`.
- **DO NOT save a Party Ledger or Voucher whose `state` conflicts with the first 2 digits of `gstin`, or leave `country` / `place_of_supply` / `gst_reg_type` blank** → otherwise TallyPrime drops the voucher into **Uncertain Transactions** and excludes it from GSTR-1/3B.
- **DO NOT post both IGST and CGST/SGST on the same Purchase or Sales voucher** → illegal under Indian GST law; always use CGST+SGST for intra-state and IGST for inter-state.
- **DO NOT omit `invoice_date` (`REFERENCEDATE`) on Purchase vouchers** → otherwise GSTR-2B auto-matching fails on supplier invoice date.
- **DO NOT turn off `bill_wise` (`ISBILLWISEON`) on Sundry Debtors / Sundry Creditors** → otherwise `tally_get_outstanding_bills` ageing breaks.

## 3. Strict Code, Repo & TallyPrime XML Guardrails (DO NOT Do X → Otherwise Error Y)
- **DO NOT edit `server/tally_mcp_server.py` or `server/local_bill_ocr.py` without running `py -3 -m py_compile server/tally_mcp_server.py server/local_bill_ocr.py` and `py -3 -W error::ResourceWarning -m unittest discover -s tests -v` immediately afterward** → otherwise syntax/warning regressions crash the MCP server.
- **DO NOT add a tool to `TOOLS_SCHEMA` without registering the exact same name in `TOOL_HANDLERS` (or vice versa)** → otherwise MCP hits `Unknown tool`.
- **DO NOT import third-party `pip` packages inside `server/tally_mcp_server.py` or print to `sys.stdout` in MCP mode** → otherwise causes `ModuleNotFoundError` or corrupts JSON-RPC stdio.
- **DO NOT open files without `with open(...)`** → otherwise triggers `ResourceWarning` / Windows file lock (`WinError 32`).
- **DO NOT send `<COMPANY ACTION="Create">` over port 9000, clone non-blank folders (`TranMgr.* > 8 KB`), or overwrite existing numeric company folders** → always use `tally_create_company`.
- **DO NOT omit `<NAME.LIST>` or `<PARENT>` when altering a ledger (`ACTION="Alter"`)** → crashes TallyPrime (`c0000005`).
- **DO NOT post unbalanced Journal Vouchers (`Dr != Cr`), cross-utilize CGST against SGST (Rule 88A), set `ISDEEMEDPOSITIVE=Yes` on Sales `ROUND OFF`, or alter invoices with an existing IRN / E-Way Bill** → issue a Credit/Debit Note (`tally_post_credit_debit_note`) instead.
