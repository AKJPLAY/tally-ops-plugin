# TallyPrime Local Operations (`tally-ops`) — Antigravity Plugin (v2.1.1)

A portable, zero-dependency Antigravity plugin bundling a local TallyPrime MCP server, company creation & F11 configuration tools, offline `Company.900`/`.1800` disk inspector, GSTIN validator, 70:30 solar sales & purchase voucher importer, safe Master-ID alter/cancel tools, bank reconciliation & GST audit tools, local bill OCR, accounting skills, and safety rules.

## Bundled Local MCP Tools (`tally-local` v2.1.1 — 20 Tools)
- **Connection & Company:** `tally_check_connection`, `tally_list_data_companies` *(offline `Company.900`/`.1800` name, GUID, format & blank-template detection)*, `tally_select_company`, `tally_launch`, `tally_get_company_details` *(live profile + F11 feature flags)*, `tally_create_company` *(native Windows UI `Alt+K → C` + port 9000 verification + XML F11/GST setup; headless `mode="clone"` with non-empty transaction guard; or `mode="import_zip"` for `.zip` company archives)*, `tally_configure_company_features` *(XML HTTP `ACTION="Alter"` for F11 features & GSTIN)*
- **Validation & Masters:** `tally_validate_gstin`, `tally_list_ledgers` *(fast server-side `CHILDOF` group filter)*, `tally_get_stock_items` *(live `BASEUNITS` check)*, `tally_create_or_update_ledger` *(TallyPrime 7.x `LEDMAILINGDETAILS.LIST` + safe ledger rename)*
- **Vouchers & Auditing:** `tally_get_voucher_summary`, `tally_get_bank_statement` *(live balance + duplicate detection)*, `tally_get_gst_summary` *(monthly Input vs Output GST audit)*
- **Posting & Safe Alterations:** `tally_post_purchase_voucher`, `tally_post_sales_voucher` *(70:30 solar composite split + serial numbers + live `MissingQty==0` read-back)*, `tally_post_payment_receipt` *(with duplicate guard)*, `tally_alter_or_cancel_voucher` *(Cancel/Delete/ReassignParty with IRN & E-Way Bill safety lock)*, `tally_import_csv_purchases`
- **Local OCR:** `tally_extract_bill_local` *(100% local CPU bill text/GSTIN/HSN extraction)*
- Every tool supports an optional `company` override parameter and automatic XML control-char (`&#4;`) sanitization.

## Creating or Installing a Company in TallyPrime (CLI & MCP Examples)
```powershell
# Preview keystrokes & F11 XML without touching TallyPrime
py -3 server/tally_mcp_server.py --cli create-company "ACME SOLAR PVT LTD" --state Rajasthan --fy 2026-04-01 --gstin 08AABCU9603R1ZM --dry-run

# Create company live in TallyPrime (ensure TallyPrime is on Gateway of Tally)
py -3 server/tally_mcp_server.py --cli create-company "ACME SOLAR PVT LTD" --state Rajasthan --fy 2026-04-01 --gstin 08AABCU9603R1ZM

# Install a Tally company .zip archive (e.g. TallyPrime_Demo.zip) into the next free folder
py -3 server/tally_mcp_server.py --cli create-company "Demo" --mode import_zip --zip C:\path\to\TallyPrime_Demo.zip

# Inspect live company profile & F11 features
py -3 server/tally_mcp_server.py --cli company-info "ACME SOLAR PVT LTD"
```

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

## Running Local Unit Tests
```powershell
py -3 -m unittest discover -s tests -v
```
