---
name: tally-local-ops
description: >-
  Run local TallyPrime operations via the zero-dependency tally-local MCP server
  bundled in the tally-ops plugin, adapting per PC via local.env and minimizing
  cloud AI usage strictly to OCR for unstructured photos or handwritten pages.
---

# Local Tally Operations Runbook (`tally-ops` Plugin)

## Core Principle: Local First, Cloud AI Only When Needed
- **Use `tally-local` MCP tools** for ALL Tally operations:
  - Connection & Company Control: `tally_check_connection`, `tally_list_data_companies`, `tally_select_company`, `tally_launch`, `tally_get_company_details`, `tally_create_company`, `tally_configure_company_features`
  - Masters & GST: `tally_validate_gstin`, `tally_list_ledgers`, `tally_get_stock_items`, `tally_create_or_update_ledger`
  - Vouchers & Bulk Import: `tally_get_voucher_summary`, `tally_get_bank_statement`, `tally_get_gst_summary`, `tally_post_purchase_voucher`, `tally_post_sales_voucher`, `tally_post_payment_receipt`, `tally_alter_or_cancel_voucher`, `tally_import_csv_purchases`
  - Local Bill OCR: `tally_extract_bill_local`
- **Per-PC Configuration:** The server automatically reads `local.env` from the plugin root (`~/.gemini/config/plugins/tally-ops/local.env`) for `TALLY_URL`, `TALLY_EXE`, `TALLY_INI`, `TALLY_TIMEOUT`, and `TALLY_COMPANY`.
- **Structured files (CSV / JSON / GSTR-2B):** Process 100% locally via `tally_import_csv_purchases` with zero cloud LLM calls.
- **Unstructured images / handwritten registers:** Use Vision AI only to extract structured JSON, verify math locally, and hand off to `tally-local` for posting.

## Mandatory TallyPrime Safety Rules
1. **Company Creation Hygiene:** Never send `<COMPANY ACTION="Create">` over port 9000 (unsupported). Use `tally_create_company` with TallyPrime on Gateway of Tally (no modal dialog open) and preview with `dry_run=True` first.
2. **Crash-Proof Ledger Alter:** Always use `tally_create_or_update_ledger` (never omit `<NAME.LIST>` or `<PARENT>` on `Alter`, or TallyPrime crashes with `c0000005`).
3. **GSTIN Verification:** Always run `tally_validate_gstin` before creating/updating companies or party ledgers.
4. **Small Safe Batches:** Max 10 masters or 20–25 vouchers per batch; test 1–2 records first.
5. **Duplicate & GST Hygiene:** Verify invoice number/date against existing vouchers before posting. Use `Purchases (Manual Register)` (`GST: Not Applicable`) for historical non-GST register entries and GST-enabled purchase/tax ledgers (`Input CGST`, `Input SGST`, `Input IGST`) for regular GST purchase invoices.

## Adding New Tools or Skills to This Plugin (Anti-Error Checklist)
- Keep `server/tally_mcp_server.py` **100% Python stdlib** (never import `requests`, `pyautogui`, `lxml`, etc., or other PCs hit `ModuleNotFoundError`).
- Every new tool MUST be added to **all three** places: `TOOLS_SCHEMA`, `TOOL_HANDLERS` (exact matching key, or MCP returns `Unknown tool`), and `run_cli`.
- Never write debug prints to `sys.stdout` (breaks JSON-RPC stdio); always use `with open(...)` (prevents Windows file locks / `ResourceWarning`).
- Before committing or pushing, always run:
  ```powershell
  py -3 -m py_compile server/tally_mcp_server.py
  py -3 -m unittest discover -s tests -v
  ```
- Add new workflow skills under `skills/<skill-name>/SKILL.md`, then push (`git add . && git commit -m "..." && git push`) so other PCs update with `git pull`.
