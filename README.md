# TallyPrime Local Operations (`tally-ops`) — Antigravity Plugin (v2.0.0)

A portable, zero-dependency Antigravity plugin bundling a local TallyPrime MCP server, GSTIN validator, 70:30 solar sales & purchase voucher importer, safe Master-ID alter/cancel tools, bank reconciliation & GST audit tools, accounting skills, and safety rules.

## Bundled Local MCP Tools (`tally-local` v2.0.0 — 16 Tools)
- **Connection & Company:** `tally_check_connection`, `tally_list_data_companies`, `tally_select_company`, `tally_launch`
- **Validation & Masters:** `tally_validate_gstin`, `tally_list_ledgers` *(fast server-side `CHILDOF` group filter)*, `tally_get_stock_items` *(live `BASEUNITS` check)*, `tally_create_or_update_ledger` *(TallyPrime 7.x `LEDMAILINGDETAILS.LIST` + safe ledger rename)*
- **Vouchers & Auditing:** `tally_get_voucher_summary`, `tally_get_bank_statement` *(live balance + duplicate detection)*, `tally_get_gst_summary` *(monthly Input vs Output GST audit)*
- **Posting & Safe Alterations:** `tally_post_purchase_voucher`, `tally_post_sales_voucher` *(70:30 solar composite split + serial numbers + live `MissingQty==0` read-back)*, `tally_post_payment_receipt` *(with duplicate guard)*, `tally_alter_or_cancel_voucher` *(Cancel/Delete/ReassignParty with IRN & E-Way Bill safety lock)*, `tally_import_csv_purchases`
- Every tool supports an optional `company` override parameter and automatic XML control-char (`&#4;`) sanitization.

## Syncing Across Multiple PCs (GitHub Private Repo)

### First-Time Setup on Primary PC
1. Install Git if not already installed: `winget install Git.Git`
2. Create a **Private** repository on GitHub (e.g. `tally-ops-plugin`).
3. Inside `C:\Users\<YourUser>\.gemini\config\plugins\tally-ops\`:
   ```powershell
   git init -b main
   git add .
   git commit -m "Initial tally-ops plugin"
   git remote add origin https://github.com/<your-username>/tally-ops-plugin.git
   git push -u origin main
   ```
   *(Note: `local.env` is git-ignored so each PC keeps its own company & Tally path.)*

### Installing on Another PC (e.g. Chomu Office PC)
1. Ensure **Python 3** (`py -3`) and **Git** are installed.
2. Clone directly into Antigravity's plugins folder:
   ```powershell
   git clone https://github.com/<your-username>/tally-ops-plugin.git "$env:USERPROFILE\.gemini\config\plugins\tally-ops"
   ```
3. Copy `local.env.example` to `local.env` and set that PC's `TALLY_COMPANY` (optional).
4. Open Antigravity → **Customizations → Plugins** → verify `TallyPrime Local Operations` is enabled!

### Updating Any PC Later
Whenever new MCP tools or skills are added on one PC and pushed to GitHub, update any other PC in 2 seconds:
```powershell
cd "$env:USERPROFILE\.gemini\config\plugins\tally-ops"
git pull
```
