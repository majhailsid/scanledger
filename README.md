# scanledger

**Turn a folder of scanned client files into a checked, ready-to-call Excel list.**

scanledger is a Windows desktop app. You point it at a folder of scans (TIFF,
JPG, PNG or PDF). It reads every page on your computer and finds each
customer's name, phone, email, site addresses and service history. It suggests
reasons to call, such as a backflow test that is due, a heating service that
has lapsed, or work a technician recommended. It then gives you an Excel call
list for your caller.

It works for any business with paper client files: what it looks for is set by
a [template](docs/templates.md) you can edit.

## Your files are never changed

scanledger only **reads** your scans. It never renames, moves, copies over or
deletes anything in the folders you point it at. Page previews and results are
kept in scanledger's own data folder (`%LOCALAPPDATA%\scanledger`).

Scans named like `Image (3).tif` get a **suggested file name** (e.g.
`1234-Oak Street (Maple Grove Strata).tif`) in the app and in the export. Staff
can rename and file them themselves.

## How it works

1. **Import**: add a folder, or a subfolder such as `Files M`, and start a run.
2. **Read**: each page is read with OCR on your computer. The template's rules
   find the values and note the page each one came from.
3. **Review**: the scan is shown beside the values. Approve, correct, or mark a
   value unreadable. You can export at any time; doubtful values are flagged
   in a *Needs check* column.
4. **Export**: one row per customer and site, plus an *Opportunities* sheet.
   It includes caller columns (call date, outcome, follow-up date, notes) and
   clickable phone and email links. Customers marked *Do not call* are left
   out by default.

## Extraction modes

| Mode | What it does | Cost |
|---|---|---|
| **Rules only** (default) | OCR and rules, entirely on your computer. | Free |
| **Hybrid** | Rules first. Only pages the rules could not read confidently (handwriting, messy forms) go to a cloud model (Claude Haiku 5.5 by default). | Shown before every run; you approve it. A spending cap stops the run. |

In Hybrid mode, pages are sent to Anthropic's API. Use it only if you are
comfortable with client details leaving your computer. The API key is stored
in Windows Credential Manager, never in scanledger's database, logs or exports.

## Install

Download `scanledger-setup-<version>.exe` from the **Windows build** workflow
run (Actions tab) or from a release, and run it. No administrator rights are
needed. Tesseract OCR is included.

On first start, scanledger asks you to create the **admin** account. There is
no default password.

### Scans in SharePoint or OneDrive

scanledger reads local folders. To use a SharePoint document library, sync it
with OneDrive:

1. Open the library in your browser and click **Sync** (or **Add shortcut to My
   files**). Sync just the folder you need, e.g. `SCANNED FILES`.
2. In File Explorer, right-click the synced folder and choose **Always keep on
   this device**, so the scans are on disk when scanledger reads them.
3. In scanledger, **Import → Add folder**, and paste the folder's path (e.g.
   `C:\Users\you\Company\Documents - Office Operations\SCANNED FILES`).

## Security

- Local accounts with **Admin** and **Staff** roles. Admins manage templates,
  settings, folders and users; Staff review and export.
- Passwords hashed with Argon2id, minimum 12 characters, common passwords
  refused.
- Five failed sign-ins lock the account for 15 minutes; the app locks itself
  after 15 minutes idle.
- The app's internal server listens only on `127.0.0.1` on a random port, and
  needs a secret created at each launch. Other computers on the network, and
  other programs on this one, cannot reach it.
- CSRF protection, a strict Content-Security-Policy, and no framing.
- An audit log of sign-ins, imports, exports, user, template and settings changes.
  Each reviewed value also records who reviewed it and when.
- A warning if BitLocker drive encryption is off. scanledger stores client
  details, so the drive should be encrypted.
- Dependencies are pinned and scanned (`pip-audit`, `bandit`, Dependabot) in CI.

**Do Not Call:** the export reminds you to check numbers against your national
Do Not Call list. scanledger does not check those lists for you.

## Limitations of this version

- Windows 10/11 only (it runs from source on macOS and Linux, unsupported).
- English only.
- No backups yet: back up `%LOCALAPPDATA%\scanledger` yourself.
- Does not match the same customer across different scanned files.
- Handwriting is read poorly in Rules-only mode; use Hybrid for it.

## Developing

See [docs/building.md](docs/building.md).

## License

Not yet decided. All rights reserved until a license is added.
