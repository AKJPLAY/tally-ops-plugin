---
name: tally-gst-return-fixer
description: >-
  Diagnose GSTR-1 vs GSTR-3B mismatches, fix Uncertain/Excluded vouchers so they
  appear under Included in Return, create Stock Items with HSN/GST rates, post
  Credit/Debit Notes and GST Statutory Adjustment Journals, and run Rule 88A
  month-end ITC set-off in TallyPrime.
---

# GSTR-1 vs GSTR-3B Mismatch & Uncertain Voucher Fixer Runbook

## 1. Diagnose Mismatches & Uncertain Vouchers
Run `tally_audit_gstr1_vs_3b(from_date="YYYY-MM-DD", to_date="YYYY-MM-DD")`.
It reads live TallyPrime voucher flags (`VchGSTStatusIsIncluded`, `VchGSTStatusIsUncertain`, `VchGSTStatusIsExcluded`) and flags exact root causes:
- **Missing State / Place of Supply** (`MISSING_STATE_AND_PLACE_OF_SUPPLY` / `MISSING_PLACE_OF_SUPPLY`)
- **Invalid or Missing Party GSTIN** (`INVALID_GSTIN` / `MISSING_GSTIN_FOR_REGULAR_PARTY`)
- **Wrong Registration Type** (`MISSING_GST_REGISTRATION_TYPE` / `UNREGISTERED_TYPE_WITH_VALID_GSTIN`)
- **Inter-state vs Intra-state Tax Head Mismatch** (e.g. CGST+SGST charged to an out-of-state party or IGST charged to a home-state party)
- **Stock Item Missing HSN/SAC or GST Rate** (fix master via `tally_create_or_update_stock_item`)

## 2. Move Uncertain / Excluded Vouchers into "Included in Return"
For each flagged voucher (that has **no IRN or E-Way Bill**):
1. Preview first with `tally_fix_voucher_for_gst_return(master_id="...", date="...", ..., dry_run=True)`.
2. Run live with `sync_party_ledger=True` if the party master itself is also missing GSTIN/State/Reg Type.
3. Verify the returned `after_status.included == "Yes"` and `after_status.uncertain == "No"`.
4. **Never alter** an invoice that already has an IRN or E-Way Bill — issue a **Credit Note / Debit Note** via `tally_post_credit_debit_note` instead.

## 3. GST Statutory Adjustments & Rule 88A Month-End ITC Set-Off
- **ITC Reversal / Liability Adjustment:** Use `tally_post_journal_voucher` with `gst_adjustment_type="Reversal of Input Tax Credit"` (or `"Increase of Tax Liability"`, `"Decrease of Tax Liability"`, etc.) and balanced `Dr == Cr` entries.
- **Month-End ITC Set-Off (Section 49 / Rule 88A):** Run `tally_compute_gst_setoff(from_date="...", to_date="...", post_journal=True, dry_run=True)` to inspect the exact legal utilization (Input IGST exhausted first against Output IGST → CGST → SGST; then CGST/SGST without cross-utilization) and Net Cash Payable (PMT-06), then set `dry_run=False` to post the balanced Set-Off Journal.
