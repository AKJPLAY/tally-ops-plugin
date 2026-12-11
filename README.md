# TallyPrime Local Operations (`tally-ops`) — Antigravity Plugin (v2.3.0)

A portable, zero-dependency Antigravity plugin bundling a local TallyPrime MCP server (**33 tools**), company creation & F11 configuration, cold `.zip` company backups, offline `Company.900`/`.1800` disk inspector, local GSTR-2B JSON/CSV reconciler, GSTR-1 vs GSTR-3B mismatch & batch Uncertain Transactions fixer, Rule 88A ITC set-off engine, Receivables/Payables ageing, Ledger Statement & Trial Balance/P&L/Balance Sheet reports, Journal/Contra/Credit-Debit Note/Purchase/70:30 Solar Sales voucher tools, multi-company local bill OCR, append-only JSONL audit logging, accounting skills, and strict anti-error guardrails.

## Bundled Local MCP Tools (`tally-local` v2.3.0 — 33 Tools)
- **Connection, Company & Backups (8):** `tally_check_connection`, `tally_list_data_companies` *(offline `Company.900`/`.1800` name, GUID, format & blank-template detection)*, `tally_select_company`, `tally_launch`, `tally_get_company_details`, `tally_create_company` *(Windows UI `Alt+K → C`, headless `mode="clone"` with non-empty guard, or `mode="import_zip"`)*, `tally_configure_company_features`, `tally_backup_company` *(cold timestamped `.zip` backup into `backups/`)*
- **Validation & Masters (5):** `tally_validate_gstin`, `tally_list_ledgers`, `tally_get_stock_items`, `tally_create_or_update_ledger`, `tally_create_or_update_stock_item` *(TallyPrime 3.x–7.x `HSNDETAILS.LIST` + `GSTDETAILS.LIST` + auto-unit creation)*
- **Reports, Outstanding & Financials (6):** `tally_get_voucher_summary`, `tally_get_bank_statement`, `tally_get_gst_summary`, `tally_get_outstanding_bills` *(Receivables/Payables with `0-30`, `31-60`, `61-90`, `90+` days ageing)*, `tally_get_ledger_statement` *(Opening Balance, chronological Dr/Cr rows, running balance & Closing Balance)*, `tally_get_financial_summary` *(Trial Balance Dr/Cr, Trading/P&L summary & Balance Sheet snapshot)*
- **GST Return Auditing, Reconciliation & Fixers (5):** `tally_reconcile_gstr2b` *(100% local GST Portal GSTR-2B JSON or CSV vs Tally Purchase Register)*, `tally_audit_gstr1_vs_3b` *(live `VchGSTStatusIsIncluded`/`IsUncertain`/`IsExcluded` scan + GSTR-1 vs 3B variance)*, `tally_fix_voucher_for_gst_return` *(Master-ID fixer with IRN/EWB lock + live read-back)*, `tally_batch_fix_uncertain_vouchers` *(up to 10 Uncertain/Excluded vouchers per batch, skipping IRN/EWB-locked entries without aborting)*, `tally_compute_gst_setoff` *(Section 49 / Rule 88A ITC utilization + PMT-06 cash payable + optional auto-post Set-Off Journal)*
- **Posting & Safe Alterations (8):** `tally_post_purchase_voucher`, `tally_post_sales_voucher`, `tally_post_payment_receipt`, `tally_post_journal_voucher` *(balanced multi-line Journal + GST Statutory Adjustments)*, `tally_post_contra_voucher` *(Cash/Bank Contra with duplicate guard)*, `tally_post_credit_debit_note` *(GST Credit Note & Debit Note with Original Invoice No/Date)*, `tally_alter_or_cancel_voucher`, `tally_import_csv_purchases`
- **Multi-Company Local OCR (1):** `tally_extract_bill_local` *(reads `TALLY_OWN_GSTINS` & `TALLY_OWN_NAMES` from `local.env`)*

## Built-in Audit Trail & Multi-Company Config
- **Append-Only Audit Log:** Every mutating tool call (posting, altering, cancelling, creating/configuring companies, or backups) is automatically logged to `logs/tally_audit.jsonl` (git-ignored; never written to MCP `stdout`).
- **Multi-Company `local.env`:** Copy `local.env.example` to `local.env` and set `TALLY_OWN_GSTINS`, `TALLY_OWN_NAMES`, `TALLY_BACKUP_DIR`, and `TALLY_AUDIT_LOG` per PC.

## Quick CLI Examples
```powershell
# Take a cold timestamped .zip backup of the active Tally company
py -3 server/tally_mcp_server.py --cli backup

# Reconcile downloaded GSTR-2B JSON or CSV against Tally Purchase Register
py -3 server/tally_mcp_server.py --cli reconcile-2b gstr2b.json 2026-04-01 2026-11-30

# Fetch Receivables ageing & Trial Balance / P&L / Balance Sheet snapshot
py -3 server/tally_mcp_server.py --cli outstanding Receivables
py -3 server/tally_mcp_server.py --cli financials

# Audit GSTR-1 vs GSTR-3B mismatches & Uncertain Transactions
py -3 server/tally_mcp_server.py --cli gstr1-3b-audit 2026-04-01 2026-11-30

# Compute legal GST Rule 88A ITC Set-Off & Cash Payable (PMT-06)
py -3 server/tally_mcp_server.py --cli gst-setoff 2026-04-01 2026-11-30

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
*(Note: `local.env`, `logs/`, and `backups/` are git-ignored so each PC keeps its own Tally paths, GSTINs, audit logs, and backups.)*
