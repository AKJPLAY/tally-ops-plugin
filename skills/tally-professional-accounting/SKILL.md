---
name: tally-professional-accounting
description: >-
  Step-by-step Indian CA & GST professional accounting playbook for TallyPrime
  (v2.4.0, 35 tools). Written in simple, explicit rules with copy-paste tool
  recipes so any AI model (even small/basic models) enters bug-free,
  GSTR-1/2B/3B-compliant masters and vouchers.
---

# TallyPrime Professional Accounting & GST Playbook (Simple Model Guide)

Follow this playbook **literally step-by-step** whenever you create masters, enter Purchase/Sales bills, or prepare GST returns in TallyPrime.

## 1. Quick Router: User Request → Exact Tool Order

| What the user asks | Call these tools in this EXACT order |
|---|---|
| First message of any session | `1. tally_check_connection` → confirm active company |
| Add a new Supplier / Customer | `1. tally_validate_gstin` (if GSTIN given) → `2. tally_create_or_update_ledger` |
| Setup products with same HSN/GST rate | `1. tally_create_or_update_gst_classification` → `2. tally_create_or_update_stock_group` → `3. tally_create_or_update_stock_item` (`gst_source="stock_group"` or `"gst_classification"`) |
| Enter a Purchase Bill | `1. tally_list_ledgers` (verify party exists) → `2. tally_post_purchase_voucher` (always pass `invoice_no`, `invoice_date`, `party_gstin`, `state`, `place_of_supply`) |
| Enter a Sales Bill | `1. tally_get_stock_items` (verify item & unit) → `2. tally_post_sales_voucher` (pass `state`, `place_of_supply`, `party_gstin` for B2B) |
| Enter Payment / Receipt / Contra | `tally_post_payment_receipt` or `tally_post_contra_voucher` |
| Check GSTR-2B vs Books | `tally_reconcile_gstr2b` (100% local, pass downloaded JSON or CSV path) |
| Fix Uncertain GST Vouchers / 1 vs 3B | `1. tally_backup_company` → `2. tally_audit_gstr1_vs_3b` → `3. tally_batch_fix_uncertain_vouchers` (`dry_run=True` first, max 10/batch) |
| Month-end ITC Set-Off | `1. tally_compute_gst_setoff` (`post_journal=False` to preview) → `2. tally_compute_gst_setoff` (`post_journal=True`) |
| Party Ledger / Ageing / P&L / BS | `tally_get_ledger_statement`, `tally_get_outstanding_bills`, `tally_get_financial_summary` |

## 2. Professional GST & HSN Architecture (Stop Hardcoding Rates Per Item!)

Professional accountants in TallyPrime **do NOT** type HSN and GST rate manually into 50 separate stock items. If the GST Council changes a rate (e.g., 12% → 18%), editing 50 items causes mistakes. Instead, follow this **3-level hierarchy**:

1. **Level 1 — GST Classification (Best for 1-Click Bulk Updates):**
   Create one reusable `GST Classification` per HSN/Rate using `tally_create_or_update_gst_classification` (example: `"Solar Panels 5% (8541)"`). If the GST rate ever changes later, alter ONLY that 1 classification with a new `applicable_from` date — every linked Stock Group and Stock Item updates automatically.
2. **Level 2 — Stock Group (Best for Category Grouping):**
   Create a `Stock Group` using `tally_create_or_update_stock_group` with `gst_source="gst_classification"` (or group-level `hsn_code` + `gst_rate`).
3. **Level 3 — Stock Item:**
   Create items using `tally_create_or_update_stock_item` with:
   - `gst_source="stock_group"` (inherits from its Stock Group), OR
   - `gst_source="gst_classification"` + `gst_classification="<name>"`.
   - Use `gst_source="specify_here"` **ONLY** for a rare one-off item whose HSN/rate differs from its group.

## 3. Mandatory Fields Checklist (Prevents 95% of GST & Tally Bugs)

### A. Party Ledger (`tally_create_or_update_ledger`)
- **Group:** `Sundry Creditors` (suppliers) or `Sundry Debtors` (customers).
- **Country:** Always `"India"` (unless export/import).
- **State:** Mandatory! Must match the first 2 digits of GSTIN (e.g. `08...` → `"Rajasthan"`). The tool automatically blocks mismatched State vs GSTIN.
- **Registration Type:** `"Regular"` if GSTIN is given, `"Composition"` for composition dealers, or `"Unregistered/Consumer"` if no GSTIN (never leave blank).
- **Bill-by-Bill:** Keep `bill_wise=True` for all Debtors and Creditors so `tally_get_outstanding_bills` ageing works accurately.
- **Tax Ledgers:** Create `Input CGST`, `Input SGST`, `Input IGST`, `Output CGST`, `Output SGST`, `Output IGST` under `"Duties & Taxes"` with `gst_duty_head` (`"CGST"`, `"SGST/UTGST"`, `"IGST"`).

### B. Stock Item & Unit (`tally_create_or_update_stock_item`)
- **Base Unit:** MUST be a real unit (`NOS`, `PCS`, `SET`, `KGS`, `MTR`, `BOX`). NEVER `"Not Applicable"` (causes `MissingQty` in Sales invoices).
- **UQC (Unique Quantity Code):** Auto-mapped by the tool (`NOS` → `NOS-NUMBERS`, `PCS` → `PCS-PIECES`, `KGS` → `KGS-KILOGRAMS`, `SET` → `SET-SETS`) so GSTR-1 Table 12 HSN Summary never rejects UQC.
- **Type of Supply:** `"Goods"` for physical items, `"Services"` for installation/AMC/consulting.

### C. Purchase & Sales Vouchers (`tally_post_purchase_voucher` / `tally_post_sales_voucher`)
- **Supplier Invoice No & Date (Purchase):** Always pass BOTH `invoice_no` AND `invoice_date` (`REFERENCEDATE`) so GSTR-2B matches accurately.
- **State, Country & Place of Supply:** Always pass `state`, `country="India"`, and `place_of_supply` (plus `party_gstin` for B2B).
- **Intra-State vs Inter-State Rule:**
  - Same state as company → Use **CGST + SGST** (equal amounts), `igst_amount=0`.
  - Different state from company → Use **IGST**, `cgst_amount=0`, `sgst_amount=0`.
  - **NEVER** pass both IGST and CGST/SGST on the same voucher (the tool rejects this automatically).
- **E-Invoice / E-Way Bill Lock:** Never alter an invoice that already has an IRN or E-Way Bill; issue a Credit Note or Debit Note via `tally_post_credit_debit_note` instead.

## 4. Copy-Paste JSON Examples for Any Model

### Step 1: Create Reusable GST Classification
```json
{
  "name": "Solar Panels 5% (8541)",
  "hsn_code": "85414300",
  "hsn_description": "Photovoltaic Cells / Solar Modules",
  "gst_rate": 5,
  "taxability": "Taxable"
}
```

### Step 2: Create Stock Group Linked to Classification
```json
{
  "name": "Solar Modules",
  "parent": "Primary",
  "gst_source": "gst_classification",
  "gst_classification": "Solar Panels 5% (8541)"
}
```

### Step 3: Create Stock Item Inheriting From Stock Group
```json
{
  "name": "550W Mono PERC Solar Panel",
  "group": "Solar Modules",
  "base_unit": "NOS",
  "gst_source": "stock_group",
  "type_of_supply": "Goods"
}
```

### Step 4: Create GST-Compliant Supplier Ledger
```json
{
  "name": "Apex Solar Energy Pvt Ltd",
  "group": "Sundry Creditors",
  "gstin": "08AABCA1234E1Z5",
  "state": "Rajasthan",
  "country": "India",
  "gst_reg_type": "Regular",
  "bill_wise": true
}
```

### Step 5: Post GST-Compliant Purchase Bill
```json
{
  "date": "2026-05-15",
  "invoice_date": "2026-05-14",
  "invoice_no": "ASE/26-27/041",
  "party_name": "Apex Solar Energy Pvt Ltd",
  "party_gstin": "08AABCA1234E1Z5",
  "state": "Rajasthan",
  "place_of_supply": "Rajasthan",
  "country": "India",
  "purchase_ledger": "Purchase GST 5%",
  "taxable_amount": 100000,
  "cgst_amount": 2500,
  "sgst_amount": 2500,
  "igst_amount": 0,
  "narration": "Being 550W Solar Panels purchased vide Inv ASE/26-27/041"
}
```

## 5. Latest 2025–2026 ICAI, Income Tax, GST (IMS) & MCA Compliance Rules

Run **`tally_run_ca_compliance_audit(from_date, to_date)`** before every monthly GST filing and year-end closing to catch these statutory issues automatically:

| Statutory Rule / Law | Exact Threshold / Rule (2025–2026) | What the Agent Must Do |
|---|---|---|
| **Income Tax Sec 40A(3)** | Cash payment **> ₹10,000** in a single day to one party (₹35,000 for GTA) is **100% disallowed** | Warn/avoid cash payments > ₹10,000; route via Bank/UPI |
| **Income Tax Sec 269ST** | Cash receipt **≥ ₹2,00,000** in a day / single transaction triggers **100% penalty (Sec 271DA)** | Never book cash receipts ≥ ₹2,00,000 without alerting the user |
| **MSME Sec 43B(h) / Sec 37(2)(g) ITA 2025** | Unpaid bills to registered **Micro/Small** manufacturers/service providers beyond **15 days** (no agreement) or **45 days** (written agreement) from acceptance are **disallowed** (Medium & Traders excluded) | Run `tally_run_ca_compliance_audit` / `tally_get_outstanding_bills("Payables")` fortnightly and clear Micro/Small MSE bills before March 31 |
| **TDS Thresholds (FY 2025–26 / 2026–27)** | **194C:** ₹30k single / ₹1L agg (1%/2%); **194H:** ₹20k (2%); **194I Rent:** ₹50k/month (2%/10%); **194J:** ₹50k (2%/10%); **194Q:** ₹50L (0.1%); **No PAN (Sec 206AA):** 20% | Always collect & save Party PAN in `tally_create_or_update_ledger`; check `tds_watchlist` in CA Audit |
| **GST IMS (Mandatory w.e.f. Apr 1, 2026)** | Every supplier invoice lands in GST Portal **Invoice Management System (IMS)** (`Accept`/`Reject`/`Pending`) before GSTR-2B generates on the 14th; deemed-accepted blocked credits attract 24% interest | Run `tally_reconcile_gstr2b` before the 14th; accept only verified bills, reject wrong/unreceived bills, and do not keep Credit Notes pending > 1 period |
| **e-Invoice 30-Day Rule & HSN Table 12** | AATO ≥ ₹10 Cr must report e-Invoices on IRP within **30 days**; GSTR-1 Table 12 requires separate **B2B & B2C HSN tabs** with official GST UQC | Ensure every Stock Item has a valid HSN (4-digit ≤ ₹5 Cr, 6-digit > ₹5 Cr) and UQC (`NOS-NUMBERS`, etc.) |
| **MCA Edit Log / Audit Trail & ICAI Hygiene** | Companies must keep tamper-resistant Edit Logs for **8 years**; **Cash-in-Hand must NEVER go negative**, **Suspense Account must be ₹0**, **no duplicate supplier invoice numbers**, and every **Journal ≥ ₹10,000 must have a clear narration** | Never silently delete posted vouchers—pass reversal Journals or Credit/Debit Notes; verify `tally_run_ca_compliance_audit` shows 0 critical flags |

## 6. Smart Journal Narration & Month-End Recurring "Due" Automation (v2.6.0)

- **Automatic Smart Narration:** If you leave `narration=""` in `tally_post_journal_voucher`, the tool analyzes your Dr/Cr ledgers (Salary, Rent, Electricity, GST Set-Off, Depreciation, Interest, Provision, etc.) and automatically writes a clean CA-grade narration.
- **Fix Old Blank Journal Narrations:** Run `tally_auto_fill_journal_narrations(from_date, to_date, dry_run=True)` to preview smart narrations for all old Journal vouchers missing a narration, then set `dry_run=False` to update them safely by `MasterID`.
- **Month-End Recurring "Due" Entries (Salary Due, Rent Due, Utility Due):**
  - **Auto-Learn from Previous Month:** Call `tally_post_month_end_accruals(year=2026, month=5, mode="from_previous_month", dry_run=True)` — it scans last month's recurring Due/Provision Journals, dates them on the exact last day of the target month (`2026-05-31`), refreshes the month name in the narration, and automatically skips any entry already posted in the target month.
  - **Explicit List:** Or pass `mode="custom"` with `accruals=[{"expense_ledger": "Salary Expense", "payable_ledger": "Salary Payable", "amount": 45000, "label": "Salary"}]`.
  - Always preview with `dry_run=True` first, then run with `dry_run=False` once confirmed!

## 7. CA-Style Monthly GST Ledger Closing & Bank Challan Payment (v2.7.0)

Use **`tally_close_monthly_gst_ledgers`** at month-end so your Output GST, Input ITC, and GST Payable ledgers close cleanly just like a CA's books:
1. **Entry 1 (Month-End Closing Journal):** Debits full `Output IGST/CGST/SGST` (closing them to ₹0.00), credits `Input IGST/CGST/SGST` for the exact Rule 88A ITC utilized (leaving exact carry-forward ITC matching the GST Portal Electronic Credit Ledger), and credits `GST Payable` for the exact Net Cash Payable (PMT-06 + optional Late Fee / Interest).
2. **Entry 2 (Optional Bank Payment Voucher):** When `bank_ledger` is provided (e.g. `"SBI Bank"`) and cash payable > 0, posts `Dr GST Payable / Cr Bank` with the PMT-06 `cpin` in the narration—closing `GST Payable` cleanly to ₹0.00 too.
3. Always preview with `dry_run=True` first, inspect `ledger_closing_summary`, then run with `dry_run=False`.

## 8. Company Settings Snapshot & 1-Click Restore Profiles (v2.8.0)

TallyPrime often resets F11 features, Sales invoice default bank, print height/width/margins, or `Tally.cfg` when reinstalled, migrated to a new PC, or when creating a new company. Prevent re-configuring from scratch:
1. **Save a Master Snapshot:** Call `tally_save_company_profile(profile_name="padmanabh_solar_master", print_settings={"invoice_height_inches": 11.69, "invoice_width_inches": 8.27, "default_bank_ledger": "SBI Current A/c"})` — saves F11 features, all Voucher Type settings (Sales default bank, print title, declaration, jurisdiction, numbering), print dimensions, and local `Tally.cfg`/`tally.ini` backups into `profiles/<name>/`.
2. **List Saved Profiles:** Call `tally_list_company_profiles`.
3. **Restore Anytime (or Clone to a New Company):** Call `tally_restore_company_profile(profile_name="padmanabh_solar_master", target_company="New Company", dry_run=True)` to preview, then set `dry_run=False` (and `restore_tally_cfg=True` if you also want to restore `Tally.cfg` height/width/margins with an automatic `.bak` safety copy).

### Automatic Crash Protection & Recovery (v3.2.0)
- **Auto-Snapshot Before Writes:** Before the first mutating tool runs (every 6 hours), the MCP server silently saves a `_auto_last_good` profile (`F11 Features` + `Voucher Types` + `Tally.cfg`).
- **If TallyPrime Crashes & Closes After Clicking OK:** Never manually re-configure lost settings. Immediately call **`tally_recover_after_crash(profile_name="_auto_last_good", dry_run=False)`** — it restores `Tally.cfg` **before** relaunching TallyPrime (preserving print height/width/margins), relaunches TallyPrime, and re-applies your saved F11 & Sales Bank/Print settings automatically.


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
