---
name: tally-invoice-entry-and-alter
description: >-
  Parse Vyapar and e-Invoice PDFs, post Sales and Purchase vouchers into
  TallyPrime with zero missing quantities, safely alter or delete vouchers by
  Master ID while preserving item serial-number descriptions and exact Round
  Off signs, and organize processed PDFs into an Entered folder.
---

# TallyPrime Invoice Entry, Safe Alteration & Verification

## 1. PDF Parsing Rules (Vyapar & e-Invoice)
- **Column-Coordinate Parsing (`pdfplumber`)**: Vyapar PDFs often omit horizontal row lines and wrap long item names or GST percentages across lines. Group words using header column x-bounds and vertical midpoints around each `#` (Sr No) anchor rather than relying on `page.lines`.
- **Exact Grand Total Regex**: Always match `(?<!Sub )Total\s*:?\s*₹?\s*([\d,]+\.\d{2})` so `Sub Total` is never captured instead of the rounded Grand Total.
- **Exact Line Taxable Value**: Use `taxable = round(line_total - gst_amt, 2)` rather than `qty * printed_rate` to avoid ₹0.01–₹0.15 rounding mismatches when Vyapar prints a 4-decimal rate rounded to 2 decimals.
- **Duplicate PDF Check**: Deduplicate by `(Invoice No, Date, Party)` before posting, and always check live Tally vouchers for existing invoice numbers before creating any voucher.

## 2. Zero Missing Quantities Rule
- Always fetch live `STOCKITEM` `BASEUNITS` from Tally before generating voucher XML.
- **Never** map a PDF item to a Tally Stock Item whose `BASEUNITS` is `Not Applicable` or empty — map to a valid unitized item or create a clean Stock Item with valid `BASEUNITS` (`Nos`, `Pcs`, `Mtr`, `Set`, `Kg`, `MT`, `Bag`, `Pac`).
- Format `<ACTUALQTY>`, `<BILLEDQTY>`, and `<RATE>` with that exact `BASEUNITS` (e.g., `<ACTUALQTY> 5 Nos</ACTUALQTY>`, `<RATE>14520.00/Nos</RATE>`).
- Always run a **live read-back query** after posting and assert `MissingQty == 0`, exact line count, exact qty sum, and exact bill total before moving PDFs into the `Entered` subfolder.

## 3. Safe In-Place Voucher Alteration & Deletion
- **Targeting by Master ID**: Always include the `DATE` attribute alongside `TAGNAME="Master ID"` and `TAGVALUE="{mid}"`:
  ```xml
  <VOUCHER DATE="20261104" TAGNAME="Master ID" TAGVALUE="17674" VCHTYPE="Sales" ACTION="Alter" OBJVIEW="Invoice Voucher View">
  ```
  *(Omitting the `DATE` attribute causes `Cannot delete/alter unnamed object: VOUCHER!` in TallyPrime.)*
- **Preserve Item Descriptions (`BASICUSERDESCRIPTION.LIST`)**:
  - Always fetch with `<FETCH>*, ALLINVENTORYENTRIES.*</FETCH>` before altering any voucher.
  - Preserve every `<BASICUSERDESCRIPTION.LIST TYPE="String"><BASICUSERDESCRIPTION>...</BASICUSERDESCRIPTION></BASICUSERDESCRIPTION.LIST>` inside `<ALLINVENTORYENTRIES.LIST>` (such as solar panel & inverter serial numbers) verbatim, and verify description line counts via live read-back after altering.
- **Sales Invoice `ROUND OFF` Sign Rule**:
  - In Tally **Sales Invoice View**, `ROUND OFF` MUST **always** use `<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>` with a signed `<AMOUNT>` (e.g., `-0.01` to subtract 1 paisa, `0.31` to add 31 paise). Setting `ISDEEMEDPOSITIVE=Yes` on `-0.01` causes Tally to flip the display sign to `+0.01`.
- **Pre-Alter Backup**: Take a cold backup of the Tally company data folder (`D:\TALLYPRIME DATA\<company_number>`) ONLY before bulk alterations/deletions (10+ vouchers), not after routine single entries.
