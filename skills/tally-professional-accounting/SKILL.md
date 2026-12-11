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
