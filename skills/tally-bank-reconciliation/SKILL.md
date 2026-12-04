---
name: tally-bank-reconciliation
description: >-
  Reconcile bank statements (CSV/XLS) against live TallyPrime Bank Account
  ledgers with duplicate protection, historical ledger convention matching,
  and exact ₹0.00 closing balance verification.
---

# TallyPrime Bank Statement Reconciliation

## Workflow
1. **Check Existing Vouchers First**: Fetch existing `Payment`, `Receipt`, and `Contra` vouchers touching the target Bank ledger for the statement period and check the current live `CLOSINGBALANCE`. Skip all transactions already reconciled up to the previous closing balance.
2. **Match Historical Ledger Conventions**: Before posting new UPI/NEFT/RTGS/IMPS entries, inspect recent Tally vouchers for the same payee/keywords (e.g., fuel pumps -> `Vehicle Diesel & Petrol Expenses`, tea/snacks -> `Staff Welfare`, stamping/agreements -> `Stamping Charges`, Fastag -> `Fastag Recharge`, Discom/lineman -> `Discom Charges`, dealer receipts/payments -> respective Dealer ledger).
3. **Create Missing Party Ledgers Cleanly**: Only create a new `Sundry Creditors` / `Sundry Debtors` ledger when a genuine new vendor/party appears; route truly unidentified items to `Suspense A/c` with the full bank narration and flag them explicitly in the summary.
4. **Verify Exact Closing Balance (`₹0.00` Variance)**: After posting all new entries, query live `CLOSINGBALANCE` of the Bank ledger from Tally and assert `abs(live_balance - statement_closing_balance) < 0.01`.
5. **Backup Hygiene**: Do **not** take cold data backups after routine daily bank entries; reserve backups for bulk voucher alterations/deletions or month-end closing.
