---
name: tally-local-ops
description: >-
  Run local TallyPrime operations via the zero-dependency tally-local MCP server
  bundled in the tally-ops plugin, adapting per PC via local.env and minimizing
  cloud AI usage strictly to OCR for unstructured photos or handwritten pages.
---

# Local Tally Operations Runbook (`tally-ops` Plugin v2.4.0)

> **New or small AI model?** Read `skills/tally-professional-accounting/SKILL.md` first for the simple step-by-step decision table and copy-paste JSON tool examples.

## Core Principle: Local First, Cloud AI Only When Needed
- **Use `tally-local` MCP tools (35 tools)** for ALL Tally operations:
  - Connection, Company & Backup (8): `tally_check_connection`, `tally_list_data_companies`, `tally_select_company`, `tally_launch`, `tally_get_company_details`, `tally_create_company`, `tally_configure_company_features`, `tally_backup_company`
  - Professional GST Masters & Validation (7): `tally_validate_gstin`, `tally_list_ledgers`, `tally_get_stock_items`, `tally_create_or_update_ledger`, `tally_create_or_update_gst_classification`, `tally_create_or_update_stock_group`, `tally_create_or_update_stock_item`
  - Reports, Outstanding & Financials (6): `tally_get_voucher_summary`, `tally_get_bank_statement`, `tally_get_gst_summary`, `tally_get_outstanding_bills`, `tally_get_ledger_statement`, `tally_get_financial_summary`
  - GST Returns, Reconciliation & Fixers (5): `tally_reconcile_gstr2b`, `tally_audit_gstr1_vs_3b`, `tally_fix_voucher_for_gst_return`, `tally_batch_fix_uncertain_vouchers`, `tally_compute_gst_setoff`
  - Posting & Safe Alterations (8): `tally_post_purchase_voucher`, `tally_post_sales_voucher`, `tally_post_payment_receipt`, `tally_post_journal_voucher`, `tally_post_contra_voucher`, `tally_post_credit_debit_note`, `tally_alter_or_cancel_voucher`, `tally_import_csv_purchases`
  - Multi-Company Local Bill OCR (1): `tally_extract_bill_local`
- **Per-PC Configuration:** Reads `local.env` (`TALLY_URL`, `TALLY_EXE`, `TALLY_INI`, `TALLY_TIMEOUT`, `TALLY_COMPANY`, `TALLY_OWN_GSTINS`, `TALLY_OWN_NAMES`, `TALLY_BACKUP_DIR`, `TALLY_AUDIT_LOG`).
- **Automatic Audit Log:** Every write/alter/company/backup MCP call appends a JSONL entry to `logs/tally_audit.jsonl` (git-ignored).

## Mandatory TallyPrime Safety Rules
1. **GST Classification & Stock Group First:** Prefer `tally_create_or_update_gst_classification` + `tally_create_or_update_stock_group` over hardcoding GST rates in every individual Stock Item.
2. **Backup Before Bulk Work:** Run `tally_backup_company` before bulk voucher alterations, deletions, or month-end GST filing.
3. **GSTIN, State, Country & Place of Supply:** Validate GSTIN (`tally_validate_gstin`), ensure State matches GSTIN[:2], always pass `country="India"` and `place_of_supply`, and never mix IGST with CGST/SGST.
4. **Crash-Proof Ledger Alter:** Always use `tally_create_or_update_ledger` (never omit `<NAME.LIST>` or `<PARENT>` on `Alter`, or TallyPrime crashes with `c0000005`).
5. **Small Safe Batches:** Max 10 masters, max 10 Uncertain voucher fixes, or 20–25 vouchers per batch; test 1–2 records first.

## Verification Command Before Commit/Push
```powershell
py -3 -m py_compile server/tally_mcp_server.py server/local_bill_ocr.py
py -3 -W error::ResourceWarning -m unittest discover -s tests -v
```
