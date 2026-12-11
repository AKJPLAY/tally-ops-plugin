# TallyPrime Local Operations (`tally-ops`) — Antigravity Plugin (v2.4.0)

A portable, zero-dependency Antigravity plugin bundling a local TallyPrime MCP server (**35 tools**), reusable **GST Classification & Stock Group hierarchy**, **official UQC (`REPORTINGUQCNAME`)** unit mapping, strict **State/Country/Place-of-Supply/GSTIN** voucher hygiene guards, company creation & F11 configuration, cold `.zip` company backups, offline `Company.900`/`.1800` disk inspector, local GSTR-2B JSON/CSV reconciler, GSTR-1 vs GSTR-3B mismatch & batch Uncertain Transactions fixer, Rule 88A ITC set-off engine, Receivables/Payables ageing, Ledger Statement & Trial Balance/P&L/Balance Sheet reports, multi-company local bill OCR, append-only JSONL audit logging, and beginner-model-friendly accounting skills.

## Bundled Local MCP Tools (`tally-local` v2.4.0 — 35 Tools)
- **Connection, Company & Backups (8):** `tally_check_connection`, `tally_list_data_companies`, `tally_select_company`, `tally_launch`, `tally_get_company_details`, `tally_create_company`, `tally_configure_company_features`, `tally_backup_company`
- **Validation & Professional GST Masters (7):** `tally_validate_gstin`, `tally_list_ledgers`, `tally_get_stock_items`, `tally_create_or_update_ledger` *(GSTIN-vs-State cross-check, Country, Bill-wise, Duties & Taxes `GSTDUTYHEAD`)*, `tally_create_or_update_gst_classification` *(reusable HSN/SAC + GST rate template for 1-click bulk updates)*, `tally_create_or_update_stock_group` *(group-level HSN/GST or linked to GST Classification)*, `tally_create_or_update_stock_item` *(supports `gst_classification` / `stock_group` / `specify_here` + auto GST UQC `REPORTINGUQCNAME`)*
- **Reports, Outstanding & Financials (6):** `tally_get_voucher_summary`, `tally_get_bank_statement`, `tally_get_gst_summary`, `tally_get_outstanding_bills`, `tally_get_ledger_statement`, `tally_get_financial_summary`
- **GST Return Auditing, Reconciliation & Fixers (5):** `tally_reconcile_gstr2b`, `tally_audit_gstr1_vs_3b`, `tally_fix_voucher_for_gst_return`, `tally_batch_fix_uncertain_vouchers`, `tally_compute_gst_setoff`
- **Posting & Safe Alterations (8):** `tally_post_purchase_voucher` *(with `REFERENCEDATE`, `COUNTRYOFRESIDENCE`, `STATENAME`, `PLACEOFSUPPLY`, `PARTYGSTIN`, and IGST vs CGST/SGST mix blocker)*, `tally_post_sales_voucher` *(with B2B `PARTYGSTIN`, `PLACEOFSUPPLY`, `COUNTRYOFRESIDENCE` & GSTIN-State check)*, `tally_post_payment_receipt`, `tally_post_journal_voucher`, `tally_post_contra_voucher`, `tally_post_credit_debit_note`, `tally_alter_or_cancel_voucher`, `tally_import_csv_purchases`
- **Multi-Company Local OCR (1):** `tally_extract_bill_local` *(reads `TALLY_OWN_GSTINS` & `TALLY_OWN_NAMES` from `local.env`)*

## Bundled Skills (Model-Friendly Playbooks)
- `skills/tally-professional-accounting/SKILL.md` — Simple decision table, GST Classification/Stock Group hierarchy, mandatory field checklists, and copy-paste JSON tool recipes so even small/basic models use TallyPrime professionally with minimal errors.
- `skills/tally-local-ops/SKILL.md`, `tally-company-setup`, `tally-gst-reconciliation`, `tally-gst-return-fixer`, `tally-invoice-entry-and-alter`, `tally-bank-reconciliation`, `tally-payroll-attendance`, `tally-whatsapp-inbox`.

## Quick Verification
```powershell
py -3 -m py_compile server/tally_mcp_server.py server/local_bill_ocr.py
py -3 -W error::ResourceWarning -m unittest discover -s tests -v
```
