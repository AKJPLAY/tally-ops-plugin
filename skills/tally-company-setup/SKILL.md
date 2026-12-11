---
name: tally-company-setup
description: >-
  Create a new company in TallyPrime, install a Tally company .zip archive,
  inspect offline Company.900/.1800 folders, and configure profile, financial
  year, F11 features, and GST registration details via the tally-local MCP server.
---

# TallyPrime Company Creation & F11 Setup Runbook

## Why Company Creation Uses a Hybrid Flow
TallyPrime's local XML HTTP server (`http://127.0.0.1:9000`) only imports Masters and Vouchers into an **already-loaded** company—it does not initialize a new binary company folder (`Company.900` / `Company.1800`, `Manager.*`, `TranMgr.*`, `.TSF` files) via `<COMPANY ACTION="Create">`.

The `tally-local` MCP server supports **three zero-dependency modes** plus offline folder inspection:
1. **`tally_create_company` (`mode="ui"`, default):** Brings the running TallyPrime desktop window to the foreground via Windows PowerShell (`SetForegroundWindow` + `SendKeys`), runs **Alt+K → C (Create Company)**, fills all company fields, saves with `Ctrl+A`, accepts the post-creation F11 dialog, verifies creation live on port 9000, and applies F11/GST settings over XML HTTP.
2. **`tally_create_company` (`mode="clone"`, headless template fallback):** Copies a verified blank template company folder (`template_company_number`) in `tally.ini`'s `Data=` directory to the next unused folder number (preserving 5-digit or 6-digit folder width) and blocks accidentally cloning folders with existing transactions unless `allow_non_empty_template=True`.
3. **`tally_create_company` (`mode="import_zip"`):** Safely validates and installs a Tally company `.zip` archive (such as `TallyPrime_Demo.zip` or a blank template zip) into the next unused folder number in `data_dir`, reads its offline metadata (`name`, `guid`, `.900`/`.1800` format), and flags `.900` archives that will prompt for migration in TallyPrime 6+/7.x.
4. **`tally_list_data_companies`:** Inspects every numeric company folder on disk directly from `Company.900` / `Company.1800` (company name, GUID, Tally version, `.900`/`.1800` format, `tran_size_kb`, and `is_likely_blank_template`) even when TallyPrime is closed.
5. **`tally_configure_company_features` & `tally_get_company_details`:** Update and read back any loaded company's profile and F11/GST settings 100% over XML HTTP (`ACTION="Alter"`).

## Step-by-Step Workflow
1. **Verify TallyPrime is running and idle:** Call `tally_check_connection` (or `tally_launch`). Ensure TallyPrime is on **Gateway of Tally** with no modal popup open before using `mode="ui"`.
2. **Validate GSTIN first (if GST-registered):** Pass `gstin` to `tally_create_company` (Modulo-36 validated automatically, auto-deriving State name).
3. **Preview first with `dry_run=True`:** Inspect the UI keystroke plan and F11 XML before running live.
4. **Create & Verify:** Run `tally_create_company(...)` and confirm via `tally_get_company_details`.
5. **Create Starter Ledgers:** Use `tally_create_or_update_ledger` for Bank, Input/Output CGST/SGST/IGST, and Round Off ledgers.
