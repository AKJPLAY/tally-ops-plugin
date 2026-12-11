---
name: tally-local-ops
description: >-
  Run local TallyPrime operations via the zero-dependency tally-local MCP server
  bundled in the tally-ops plugin, adapting per PC via local.env and minimizing
  cloud AI usage strictly to OCR for unstructured photos or handwritten pages.
---

# Local Tally Operations Runbook (`tally-ops` Plugin v3.2.0)

> **New or small AI model?** Read `skills/tally-professional-accounting/SKILL.md` first for the simple step-by-step decision table and copy-paste JSON tool examples.

## Core Principle: Local First, Cloud AI Only When Needed
- **Use `tally-local` MCP tools (54 tools)** for ALL Tally operations:
  - Connection, Company & Backup (8): `tally_check_connection`, `tally_list_data_companies`, `tally_select_company`, `tally_launch`, `tally_get_company_details`, `tally_create_company`, `tally_configure_company_features`, `tally_backup_company`, `tally_save_company_profile`, `tally_list_company_profiles`, `tally_restore_company_profile`
  - Professional GST Masters & Validation (7): `tally_validate_gstin`, `tally_list_ledgers`, `tally_get_stock_items`, `tally_create_or_update_ledger`, `tally_create_or_update_gst_classification`, `tally_create_or_update_stock_group`, `tally_create_or_update_stock_item`
  - Reports, Outstanding & Financials (6): `tally_get_voucher_summary`, `tally_get_bank_statement`, `tally_get_gst_summary`, `tally_get_outstanding_bills`, `tally_get_ledger_statement`, `tally_get_financial_summary`, `tally_run_ca_compliance_audit`
  - GST Returns, Reconciliation & Fixers (5): `tally_reconcile_gstr2b`, `tally_audit_gstr1_vs_3b`, `tally_fix_voucher_for_gst_return`, `tally_batch_fix_uncertain_vouchers`, `tally_compute_gst_setoff`, `tally_close_monthly_gst_ledgers`
  - Posting & Safe Alterations (8): `tally_post_purchase_voucher`, `tally_post_sales_voucher`, `tally_post_payment_receipt`, `tally_post_journal_voucher`, `tally_auto_fill_journal_narrations`, `tally_post_month_end_accruals`, `tally_post_contra_voucher`, `tally_post_credit_debit_note`, `tally_alter_or_cancel_voucher`, `tally_import_csv_purchases`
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


### Crash Recovery (`tally_recover_after_crash`)
- Automatic `_auto_last_good` snapshot runs silently before live writes (throttled to once every 6 hours).
- On TallyPrime crash/disconnect, call `tally_recover_after_crash(profile_name='_auto_last_good', dry_run=False)` to restore `Tally.cfg` before relaunching TallyPrime and re-applying F11 & Voucher Type settings.


### High-Speed Workflows & Bulk Automation (v3.2.0)
- `tally_create_voucher_class`: Create/update Sales or Purchase auto-GST Voucher Classes (CGST/SGST/IGST + Normal Round-Off, exclusive or inclusive) to eliminate manual tax selection.
- `tally_batch_import_vouchers`: High-speed CSV/JSON bulk importer (Sales, Purchase, Payment, Receipt, Journal) with saved reusable column mapping templates, duplicate skip, Exceptions Report, optional missing-master creation, and chunked single-HTTP-POST XML batches.
- `tally_reconcile_bank_statement`: Automated Bank Reconciliation from any bank statement CSV (exact + ±3-day probable matches, uncleared book entries, and auto-suggested Payment/Receipt/Contra posting for missing bank lines).
- `tally_duplicate_voucher`: Programmatic `Alt+2` clone (strips `GUID`/`MASTERID`/`IRN` cleanly, supports date/narration override and `amount_multiplier`).
- `tally_speed_diagnostics`: Audits XML port latency, data folder sizes (>500 MB split check), free disk space, backup path isolation, and returns a 0–100 Speed Score.


### Exact Input Formats & Copy-Paste Examples for AI Models (v3.2.0)
Whenever an AI model is unsure about exact parameter names, date/amount formats, or CSV columns, call `tally_get_tool_format_guide(tool_name="...")` first. If any tool receives wrong/missing arguments, the MCP server automatically replies with a `FORMAT HINT` listing `required` and `allowed_params`.

**Universal Rules (Apply to ALL 49 Tools):**
1. **Dates:** Always `'YYYY-MM-DD'` (e.g. `'2026-12-11'`) or `'YYYYMMDD'`.
2. **Amounts:** Plain positive numbers (`11800.50`) — never strings with `₹` or commas.
3. **Ledger Names:** Must match TallyPrime exactly (run `tally_list_ledgers` first if unsure).
4. **Safety First:** Always call mutating tools with `dry_run=True` first, review preview/`exceptions_report`, then call with `dry_run=False`.
5. **GST Hygiene:** Never pass both `igst > 0` and `cgst/sgst > 0` on the same invoice; first 2 digits of `gstin` must match `state`.

**Copy-Paste JSON Call Examples:**
- **Auto-GST Voucher Class:** `tally_create_voucher_class(class_name="GST Local Sales", voucher_type="Sales", default_account_ledger="GST Sales", tax_ledgers=["Output CGST", "Output SGST"], round_off_ledger="Round Off", tax_mode="exclusive", dry_run=True)`
- **Bulk CSV/JSON Import:** `tally_batch_import_vouchers(file_path="C:/TallyData/sales.csv", voucher_type="Sales", mapping_template_name="Monthly Sales", auto_create_missing_masters=True, ignore_duplicates=True, chunk_size=50, dry_run=True)`
  - *Expected Sales/Purchase CSV headers:* `date,party,invoice_no,gstin,state,taxable,cgst,sgst,igst,round_off,narration`
  - *Expected Payment/Receipt CSV headers:* `date,party,invoice_no,amount,bank_ledger,narration`
  - *Expected Journal CSV headers:* `date,party,cr_ledger,amount,narration`
- **Bank Reconciliation:** `tally_reconcile_bank_statement(csv_path="C:/TallyData/bank.csv", bank_ledger="HDFC Bank", tolerance_days=3, auto_post_unmatched=False, dry_run=True)`
  - *Expected Bank CSV headers:* `Txn Date,Description,Ref No,Debit,Credit` (auto-detected or mapped via `column_map`)
- **Clone Voucher (`Alt+2`):** `tally_duplicate_voucher(master_id="1042", source_date="2026-11-30", new_date="2026-12-31", amount_multiplier=1.0, dry_run=True)`
- **Journal Entry:** `tally_post_journal_voucher(date="2026-12-31", entries=[{"ledger": "Salary Expense", "drcr": "Dr", "amount": 45000}, {"ledger": "Salary Payable", "drcr": "Cr", "amount": 45000}], dry_run=True)`


### Global CFO, Forensic Audit, Depreciation, Inventory & Cashflow Intelligence (v3.2.0)
- `tally_run_forensic_anomaly_scan`: Big-4 style full-population audit (Benford's Law first-digit analysis, split-transaction detection below ₹10k/₹50k/₹2L thresholds, near-duplicate entries within 7 days, round-number journals/payments, and Sunday postings).
- `tally_compute_and_post_depreciation`: Income Tax Act block-of-assets WDV depreciation (with automatic 180-day half-rate rule & built-in statutory rates) + optional balanced year-end Depreciation Journal posting (`dry_run=True` default).
- `tally_get_cfo_ratio_scorecard`: Live Gross/Net Profit Margin, Current Ratio, Working Capital, Debt-to-Equity, and Cash/Bank Liquidity scorecard with `HEALTHY`/`WATCH`/`CRITICAL` alerts.
- `tally_analyze_inventory_health`: Detects negative stock (critical GST/audit error), zero stock, low-stock reorder alerts, and top capital-locking inventory items.
- `tally_generate_collection_reminders_and_cashflow`: Projects net working-capital cashflow (`Cash/Bank + Receivables - Payables`) and drafts polite English/Hinglish WhatsApp/Email payment reminders for overdue debtors.
