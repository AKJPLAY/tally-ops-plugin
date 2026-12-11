# TallyPrime Local Operations — Always-On Safety Rules & Anti-Error Guardrails

## 1. Tool-First & Local-First Rules
- Always prefer `tally-local` MCP tools (54 tools, including `tally_create_or_update_gst_classification`, `tally_create_or_update_stock_group`, `tally_create_or_update_stock_item`, `tally_create_or_update_ledger`, `tally_backup_company`, `tally_save_company_profile`, `tally_list_company_profiles`, `tally_restore_company_profile`, `tally_reconcile_gstr2b`, `tally_audit_gstr1_vs_3b`, `tally_batch_fix_uncertain_vouchers`, `tally_compute_gst_setoff`, `tally_close_monthly_gst_ledgers`, `tally_get_outstanding_bills`, `tally_get_ledger_statement`, `tally_get_financial_summary`, `tally_run_ca_compliance_audit`) instead of ad-hoc PowerShell XML scripts.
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


### Crash Recovery (v3.2.0)
- Before live mutating MCP calls, the server automatically takes a throttled settings snapshot (`_auto_last_good`, at most once every 6 hours).
- If TallyPrime crashes or closes on an error dialog and wipes settings, run `tally_recover_after_crash(profile_name='_auto_last_good', dry_run=False)` to restore `Tally.cfg`/`tally.ini` BEFORE relaunching TallyPrime, relaunch TallyPrime, and re-apply F11 & Voucher Type settings.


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
