# TallyPrime Local Operations (`tally-ops`) — Antigravity Plugin (v2.2.0)

A portable, zero-dependency Antigravity plugin bundling a local TallyPrime MCP server (27 tools), company creation & F11 configuration, offline `Company.900`/`.1800` disk inspector, GSTIN validator, Stock Item + HSN/GST master tool, Journal/Contra/Credit-Debit Note/Purchase/70:30 Solar Sales voucher tools, GSTR-1 vs GSTR-3B mismatch & Uncertain Transactions fixer, Rule 88A ITC set-off engine, bank reconciliation, local bill OCR, accounting skills, and strict anti-error guardrails.

## Bundled Local MCP Tools (`tally-local` v2.2.0 — 27 Tools)
- **Connection & Company (7):** `tally_check_connection`, `tally_list_data_companies` *(offline `Company.900`/`.1800` name, GUID, format & blank-template detection)*, `tally_select_company`, `tally_launch`, `tally_get_company_details`, `tally_create_company` *(Windows UI `Alt+K → C`, headless `mode="clone"` with non-empty guard, or `mode="import_zip"`)*, `tally_configure_company_features`
- **Validation & Masters (5):** `tally_validate_gstin`, `tally_list_ledgers`, `tally_get_stock_items`, `tally_create_or_update_ledger`, `tally_create_or_update_stock_item` *(TallyPrime 3.x–7.x `HSNDETAILS.LIST` + `GSTDETAILS.LIST` + auto-unit creation)*
- **Vouchers, Auditing & GST Returns (6):** `tally_get_voucher_summary`, `tally_get_bank_statement`, `tally_get_gst_summary`, `tally_audit_gstr1_vs_3b` *(live `VchGSTStatusIsIncluded`/`IsUncertain`/`IsExcluded` scan + GSTR-1 vs 3B variance + root-cause diagnostics)*, `tally_fix_voucher_for_gst_return` *(Master-ID fixer to move Uncertain/Excluded vouchers into Included in Return with IRN/EWB lock + live read-back)*, `tally_compute_gst_setoff` *(Section 49 / Rule 88A ITC utilization + PMT-06 cash payable + optional auto-post Set-Off Journal)*
- **Posting & Safe Alterations (8):** `tally_post_purchase_voucher`, `tally_post_sales_voucher`, `tally_post_payment_receipt`, `tally_post_journal_voucher` *(balanced multi-line Journal + GST Statutory Adjustments)*, `tally_post_contra_voucher` *(Cash/Bank Contra with duplicate guard)*, `tally_post_credit_debit_note` *(GST Credit Note & Debit Note with Original Invoice No/Date)*, `tally_alter_or_cancel_voucher`, `tally_import_csv_purchases`
- **Local OCR (1):** `tally_extract_bill_local`

## Quick CLI Examples
```powershell
# Audit GSTR-1 vs GSTR-3B mismatches & Uncertain Transactions
py -3 server/tally_mcp_server.py --cli gstr1-3b-audit 2026-04-01 2026-11-30

# Compute legal GST Rule 88A ITC Set-Off & Cash Payable (PMT-06)
py -3 server/tally_mcp_server.py --cli gst-setoff 2026-04-01 2026-11-30

# Preview creating a new Tally company
py -3 server/tally_mcp_server.py --cli create-company "ACME SOLAR PVT LTD" --state Rajasthan --fy 2026-04-01 --dry-run

# Run full unit test suite (zero warnings)
py -3 -W error::ResourceWarning -m unittest discover -s tests -v
```

## Syncing Across Multiple PCs (GitHub Private Repo)
```powershell
# Install on a new PC
git clone https://github.com/<your-username>/tally-ops-plugin.git "$env:USERPROFILE\.gemini\config\plugins\tally-ops"

# Update any PC later
cd "$env:USERPROFILE\.gemini\config\plugins\tally-ops"
git pull
```
*(Note: `local.env` is git-ignored so each PC keeps its own `TALLY_COMPANY` & Tally paths.)*
