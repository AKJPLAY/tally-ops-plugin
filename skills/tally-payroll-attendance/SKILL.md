---
name: tally-payroll-attendance
description: >-
  Calculate monthly employee salaries from attendance registers with Sunday
  weekly-off and compensatory Sunday-working rules, reconcile earned salary
  against live TallyPrime employee ledgers, and export WhatsApp-ready Excel
  and PNG salary sheets.
---

# TallyPrime Payroll & Attendance Reconciliation

## 1. Attendance & Comp-Off Formula
- Identify all Sundays in the target month (paid weekly offs — even if mistakenly marked `A` in the sheet).
- Count weekday (`Mon–Sat`) absences (`WkAbs = Absent + 0.5 * HalfDay`) and Sunday workings (`SunP = count of P on Sundays`).
- Apply compensatory off:
  - `NetAbsent = max(0, WkAbs - SunP)`
  - `PayableDays = DaysInMonth - NetAbsent`
  - `EarnedSalary = round(MonthlySalary * PayableDays / DaysInMonth)`
- Note any extra Sunday workings (`ExtraSun = max(0, SunP - WkAbs)`) in remarks for management review.

## 2. Live Tally Salary Ledger Reconciliation
- Query each employee's Tally ledger (`Creditors for Expences`) for:
  - Current `CLOSINGBALANCE`
  - Current-month `SALARY` booking Journal(s) already posted (if any)
  - Separate prior-month salary settlements (early-month payments for last month) from current-month advances by inspecting the full ledger history / pre-booking balance:
    - `PreBookBalance = TallyClosingBalance - CurrentMonthBookedJournal`
    - `NetPayableToBank = PreBookBalance + ActualEarnedSalary`
- Flag any discrepancies where full monthly salary was pre-booked in Tally without deducting attendance absents, or where a staff member is in net advance (`Dr`).

## 3. Shareable Outputs
- Export both a formatted `.xlsx` sheet (`openpyxl`) and a crisp `.png` image (`PIL`) plus a concise WhatsApp-ready text summary for management approval.
