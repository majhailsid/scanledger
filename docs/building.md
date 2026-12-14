# Building and developing scanledger

## Run from source (any OS)

Requires Python 3.11+ and Tesseract OCR
(Windows: the [UB Mannheim installer](https://github.com/UB-Mannheim/tesseract/wiki);
macOS: `brew install tesseract`; Debian/Ubuntu: `apt install tesseract-ocr`).

```bash
python -m venv .venv
```

```bash
.venv\Scripts\activate          # Windows
source .venv/bin/activate       # macOS / Linux
```

```bash
pip install -r requirements-dev.txt
```

```bash
python desktop.py               # native window
python desktop.py --browser     # or in your browser
```

Data goes to `%LOCALAPPDATA%\scanledger` on Windows and
`~/.local/share/scanledger` elsewhere. Set `SCANLEDGER_DATA_DIR` to use another
folder (handy for a throwaway test database).

## Tests and checks

```bash
python -m pytest
```

```bash
ruff check .
bandit -c pyproject.toml -r core scanledger desktop.py
pip-audit -r requirements.txt
```

The tests build real TIFF scans, OCR them with Tesseract, and check that the
source files are left byte-for-byte unchanged.

## Windows installer

The **Windows build** GitHub Actions workflow builds it: run it from the
Actions tab or push a tag such as `v0.1.0`, then download
`scanledger-windows-installer` from the run.

By hand, on Windows:

1. Install Tesseract (UB Mannheim installer) and Inno Setup 6.
2. Copy `C:\Program Files\Tesseract-OCR` to `packaging\tesseract`.
3. Run:

```bash
pip install -r requirements.txt pyinstaller
```

```bash
pyinstaller packaging/scanledger.spec --noconfirm
```

```bash
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" packaging\installer.iss
```

The installer is written to `dist\`. It installs per user, without
administrator rights.

## Updates

Every push to `main` runs the **Windows build** workflow, which publishes the
installer as a GitHub release `v0.2.<run number>` with a `.sha256` file.

In the app, an admin opens **Settings → Updates**:

1. Only if updates come from a private repository: save a GitHub
   fine-grained token with **Contents: Read-only** for that repository. It is
   kept in Windows Credential Manager. A public repository needs nothing.
2. **Check for updates** compares the latest release with the running version.
3. **Install** downloads the installer, checks it against its SHA-256, runs it
   silently, closes scanledger and reopens it on the new version. Data in
   `%LOCALAPPDATA%\scanledger` is kept.

Installs made before this feature need one last manual reinstall to get the
Updates card.

## Layout

| Path | What |
|---|---|
| `desktop.py` | Launcher: local server on 127.0.0.1 and the app window. |
| `scanledger/` | Django settings and paths. |
| `core/documents.py` | Finds and reads scans (read-only). |
| `core/ocr.py` | Tesseract. |
| `core/extract/` | Rules extractor, cloud extractor, value cleaning. |
| `core/pipeline.py` | Runs: OCR → extraction → opportunities. |
| `core/worker.py` | Background thread that processes runs. |
| `core/opportunities.py` | Opportunity rules. |
| `core/exporter.py` | Excel call list. |
| `core/security.py` | Launch token, login required, idle lock, BitLocker check. |
| `core/sample_templates/` | Templates that ship with the app. |
