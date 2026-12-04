# TallyPrime Local Operations (`tally-ops`) — Antigravity Plugin

A portable, zero-dependency Antigravity plugin bundling a local TallyPrime MCP server, GSTIN validator, safe voucher importer, accounting skills, and safety rules.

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
