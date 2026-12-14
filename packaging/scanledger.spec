# PyInstaller spec for the Windows build. Run from the repository root:
#
#     pyinstaller packaging/scanledger.spec --noconfirm
#
# Expects a portable Tesseract in packaging/tesseract/ (tesseract.exe, its DLLs
# and tessdata/eng.traineddata). The GitHub "Windows build" workflow puts it
# there; see docs/building.md to do it by hand.

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent  # noqa: F821 (SPECPATH is set by PyInstaller)

datas = [
    (str(ROOT / "core" / "templates"), "core/templates"),
    (str(ROOT / "core" / "static"), "core/static"),
    (str(ROOT / "core" / "sample_templates"), "core/sample_templates"),
]
if (ROOT / "scanledger" / "VERSION").exists():  # written by the Windows build workflow
    datas.append((str(ROOT / "scanledger" / "VERSION"), "scanledger"))
tess = ROOT / "packaging" / "tesseract"
if tess.is_dir():
    datas.append((str(tess), "tesseract"))

datas += collect_data_files("django")  # admin templates, locale for built-in messages
datas += collect_data_files("axes")
datas += collect_data_files("webview")

hiddenimports = (
    collect_submodules("core")
    + collect_submodules("scanledger")
    + collect_submodules("axes")
    + collect_submodules("waitress")
    + ["argon2", "keyring.backends.Windows", "whitenoise.middleware"]
)

a = Analysis(  # noqa: F821
    [str(ROOT / "desktop.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="scanledger",
    console=False,
    icon=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="scanledger")  # noqa: F821
