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
  - Connection & Company Control: `tally_check_connection`, `tally_list_data_companies`, `tally_select_company`, `tally_launch`
  - Masters & GST: `tally_validate_gstin`, `tally_list_ledgers`, `tally_create_or_update_ledger`
  - Vouchers & Bulk Import: `tally_get_voucher_summary`, `tally_post_purchase_voucher`, `tally_post_payment_receipt`, `tally_import_csv_purchases`
- **Per-PC Configuration:** The server automatically reads `local.env` from the plugin root (`~/.gemini/config/plugins/tally-ops/local.env`) for `TALLY_URL`, `TALLY_EXE`, `TALLY_INI`, `TALLY_TIMEOUT`, and `TALLY_COMPANY`.
- **Structured files (CSV / JSON / GSTR-2B):** Process 100% locally via `tally_import_csv_purchases` with zero cloud LLM calls.
- **Unstructured images / handwritten registers:** Use Vision AI only to extract structured JSON, verify math locally, and hand off to `tally-local` for posting.

## Mandatory TallyPrime Safety Rules
1. **Crash-Proof Ledger Alter:** Always use `tally_create_or_update_ledger` (never omit `<NAME.LIST>` or `<PARENT>` on `Alter`).
2. **GSTIN Verification:** Always run `tally_validate_gstin` before creating/updating party ledgers.
3. **Small Safe Batches:** Max 10 masters or 20–25 vouchers per batch; test 1–2 records first.
4. **Duplicate & GST Hygiene:** Verify invoice number/date against existing vouchers before posting. Use `Purchases (Manual Register)` (`GST: Not Applicable`) for historical non-GST register entries and GST-enabled purchase/tax ledgers (`Input CGST`, `Input SGST`, `Input IGST`) for regular GST purchase invoices.

## Adding New Tools or Skills to This Plugin
- Add new MCP tools directly to `server/tally_mcp_server.py` (update `TOOLS_SCHEMA`, `TOOL_HANDLERS`, and `run_cli`).
- Add new workflow skills under `skills/<skill-name>/SKILL.md`.
- Push changes to the private GitHub repo (`git add . && git commit -m "..." && git push`) so other PCs get them with a single `git pull`.
