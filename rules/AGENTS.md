# TallyPrime Local Operations — Always-On Safety Rules

- Always prefer `tally-local` MCP tools (`tally_check_connection`, `tally_list_data_companies`, `tally_select_company`, `tally_launch`, `tally_validate_gstin`, `tally_list_ledgers`, `tally_get_stock_items`, `tally_get_voucher_summary`, `tally_get_bank_statement`, `tally_get_gst_summary`, `tally_create_or_update_ledger`, `tally_post_purchase_voucher`, `tally_post_sales_voucher`, `tally_post_payment_receipt`, `tally_alter_or_cancel_voucher`, `tally_import_csv_purchases`) for all TallyPrime operations instead of ad-hoc PowerShell XML scripts.
- Keep cloud AI / Vision API usage strictly to reading unstructured photos or handwritten pages; run all GSTIN checksums, CSV/JSON imports, and Tally HTTP calls 100% locally.
- Never omit `<NAME.LIST>` or `<PARENT>` when altering a TallyPrime ledger (`ACTION="Alter"`), as omitting them triggers TallyPrime `Software Exception c0000005`.
- When altering or deleting a TallyPrime voucher (`ACTION="Alter"` / `ACTION="Delete"`), always include `DATE="{YYYYMMDD}" TAGNAME="Master ID" TAGVALUE="{mid}"`, preserve all `<BASICUSERDESCRIPTION.LIST>` item descriptions verbatim (`<FETCH>*, ALLINVENTORYENTRIES.*</FETCH>`), and always set `<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>` on `ROUND OFF` in Sales Invoice View (even for negative amounts).
- Always fetch live `BASEUNITS` before posting inventory vouchers (never map to `Not Applicable`) and verify `MissingQty == 0` via live read-back — **exception:** on `Solar Items With Installation &Commissioning` (the 30% @ 18% installation/service line in 70:30 solar composite invoices), NEVER put quantity or rate; post ONLY `<AMOUNT>`.
- Never alter any invoice that already has an E-Way Bill or IRN generated.
- Take cold Tally data backups only before bulk alterations/deletions or month-end/GST filing — not after routine daily bank entries.
- Always validate 15-character Indian GSTINs with Modulo-36 checksum (`tally_validate_gstin`) before creating or updating party ledgers.
- Always import bulk masters in batches of at most 10 and bulk vouchers in batches of at most 20–25, testing 1–2 items first before bulk posting.
- Never commit `local.env` to Git; keep per-PC Tally paths and default company names strictly in `local.env`.
