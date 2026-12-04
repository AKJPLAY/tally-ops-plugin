---
name: tally-gst-reconciliation
description: >-
  Audit monthly and cumulative GST Input vs Output across sister companies in
  TallyPrime, detect missing inter-company Purchase/Sales bills, perform
  E-Way-Bill-safe inter-company GST adjustments, and reconcile B2C solar
  composite invoices (70:30 split) against customer receipts and loan sanction
  letters.
---

# TallyPrime GST Audit, Inter-Company Mirroring & B2C Adjustment

## 1. Fast GST Audit in TallyPrime
- **Monthly Slab-Wise Audit**: Query `Voucher` collection for the target month (`SVFROMDATE`..`SVTODATE`) and aggregate GST ledgers by slab (`2.5%` = 5% slab, `9%` = 18% slab, `IGST 18%`) for both Output and Input.
- **Cumulative Duties & Taxes Balance**: Query `Ledger` collection filtered by `$Parent = "Duties & Taxes"` **without** `SVFROMDATE/SVTODATE` (adding date filters on full Ledger collections can time out on large companies). Separate `Not in 2B` ledgers from 2B-eligible ITC.

## 2. Inter-Company Mirroring & GST Transfer Safety
- **Detect Missing Mirror Bills**: Compare Supplier company `Sales` vouchers to Sister company vs Sister company `Purchase` vouchers from Supplier company by `(VoucherNumber, Date, Amount)`.
- **Mirror Sign Conversion**: When mirroring a Sales voucher into a Purchase voucher, negate accounting signs (Party becomes Credit `ISDEEMEDPOSITIVE=No`, Inventory & Input GST become Debit `ISDEEMEDPOSITIVE=Yes`, and `ROUND OFF` flips sign).
- **E-Way Bill & IRN Protection**: Before altering any existing invoice for inter-company GST adjustment, check both the source PDF and Tally voucher for E-Way Bill / IRN numbers. **Never alter invoices that have an E-Way Bill or IRN.**
- Always present a read-only reconciliation report first and wait for user approval before modifying any vouchers.

## 3. B2C Solar Composite Billing Adjustment (70:30 Formula)
- Standard rooftop solar composite invoices split total taxable value (`GrandTotal / 1.089`) as:
  - **70% @ 5% GST** (`CGST @2.5%` + `SGST @2.5%`) — Solar System Supply
  - **30% @ 18% GST** (`CGST @9%` + `SGST @9%`) — Installation & Commissioning
- When reconciling B2C bills against received customer payments:
  - Skip Cash bills (`CASH FILE` in narration), NBFC/Solfin loans, and zero-receipt bills unless explicitly instructed.
  - When only the 1st installment (70%) is received, verify against JanSamarth Digital Approval sanction letters where available (instead of blindly dividing odd amounts by `0.70`), and preserve all `<BASICUSERDESCRIPTION.LIST>` serial numbers when altering bills.
