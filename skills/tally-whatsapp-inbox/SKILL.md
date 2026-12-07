---
name: tally-whatsapp-inbox
description: >-
  Monitor and process Jala Engineering Works / Jala Agriculture messages and
  documents (Purchase/Sales Invoices, Bank Statements, RTGS/NEFT/UPI Payment or
  Receipt instructions) sent to the user's WhatsApp "Message Yourself" chat,
  with strict duplicate protection via whatsapp_processed.json and automated
  posting into TallyPrime via tally-local MCP.
---

# WhatsApp Self-Chat → TallyPrime Auto-Inbox (`JALA ENGINEERING WORKS`)

## 1. Source & Scope Filter
- **Inbox Chat:** User's WhatsApp **"Message Yourself" (`You`)** chat on WhatsApp Web (`web.whatsapp.com`, via Antigravity browser or Chrome DevTools MCP).
- **Relevance Filter:** Process **ONLY** messages/documents related to **Jala Engineering Works** (GSTIN `08ADEPJ1064C1Z2`) / **Jala Agriculture** (explicitly mentioning `Jala`, a known Jala supplier/customer party, `RTGS`/`NEFT`/`Payment`/`Receipt`, or an attached GST invoice/bank statement billed to/from `JALA ENGINEERING WORKS`).
- **Ignore** all personal or unrelated messages in the self-chat.

## 2. Mandatory Duplicate Protection & FIFO Task Queue
- Maintain two persistent local JSON files:
  - `e:\Tally Operations\whatsapp_processed.json` (deduplication ledger)
  - `e:\Tally Operations\whatsapp_task_queue.json` (strict FIFO task queue)
- On every poll (manual or scheduled):
  1. Scan the **"Message Yourself" (`You`)** chat from oldest unread/unprocessed message to newest.
  2. For each Jala-related message/document not already in `whatsapp_processed.json`, enqueue it into `whatsapp_task_queue.json` (`queue[]`) with `id`, `received_at`, `type`, `summary`, `status: "queued"`.
  3. Process `queue[]` strictly **one-by-one in FIFO order**: set `status: "in_progress"` → execute Tally operation via `tally-local` MCP → verify live balance → move item to `completed[]` with `status: "done"` (or `"needs_review"`) and record in `whatsapp_processed.json`.
  4. Never process the same item twice; skip immediately if already in `whatsapp_processed.json` or already booked in Tally.

## 3. Classification & Routing Workflow
Ensure TallyPrime is running with `JALA ENGINEERING WORKS` (`100001`) using `tally_check_connection` (or `tally_launch` with `company_number: "100001"` if closed).

Route each new relevant WhatsApp item by type:
1. **RTGS / NEFT / UPI Payment or Receipt Text Message** (e.g., `"Jala RTGS SK Pipe 50000"`):
   - Match exact existing Tally party ledger via `tally_list_ledgers`.
   - Post via `tally_post_payment_receipt` (`contra_ledger: "Bank Account"` by default unless cash/specific bank stated).
   - Verify updated party closing balance via `tally_list_ledgers`.
2. **Purchase Invoice / Sales Invoice (PDF or Photo)**:
   - Download attachment into `e:\Tally Operations\WhatsApp_Inbox\`.
   - Follow `tally-invoice-entry-and-alter` skill rules (extract text locally via `pdfplumber` for digital PDFs; use Vision AI only for photos/scanned bills).
   - Validate supplier/customer GSTIN via `tally_validate_gstin`, create missing party ledger via `tally_create_or_update_ledger`, post voucher via `tally_post_purchase_voucher` (or GST inventory XML if item-wise), and move processed file to `e:\Tally Operations\WhatsApp_Inbox\Entered\`.
3. **Bank Statement (PDF / CSV / Excel)**:
   - Download into `e:\Tally Operations\WhatsApp_Inbox\`.
   - Follow `tally-bank-reconciliation` skill rules: check existing Tally bank vouchers first to skip duplicates, map parties/expenses cleanly, route truly unidentified entries to `Suspense A/c` with full bank narration, post via `tally_post_payment_receipt`, and verify closing balance.

## 4. Safety, Quote-Reply & Reporting Guardrails
- Never guess an unknown party or ambiguous amount — route unidentified bank lines to `Suspense A/c` and flag ambiguous invoices/messages as `status: "needs_review"` in `whatsapp_processed.json` for user confirmation.
- Never alter any invoice that already has an E-Way Bill or IRN.
- **Mandatory WhatsApp Quote-Reply on Completion:** As soon as any task is completed (or flagged for review), quote-reply (tag) that exact WhatsApp message using `py -3 "e:\Tally Operations\whatsapp_chrome_inbox.py" --reply "<data_id>" "[Tally Bot] ..."` with voucher number, party, amount, and updated closing balance. Always start replies with `[Tally Bot]` so the anti-loop filter ignores them on future polls.
- After each scan, append every processed/flagged item to `e:\Tally Operations\whatsapp_processed.json` and report a concise summary table (Processed, Skipped Duplicates, Needs Review, Updated Balances).
