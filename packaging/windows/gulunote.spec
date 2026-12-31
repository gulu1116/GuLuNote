# Windows PyInstaller onedir application; large assets have stable installed paths.
import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules

repo = Path(SPECPATH).parents[1]
sys.path.insert(0, str(repo / "backend"))
stage = Path(os.environ["GULUNOTE_PACKAGE_STAGE"])
datas = [
    (str(repo / "backend/app/demo/手记.txt"), "app/demo"),
    (str(repo / "front/dist"), "front/dist"),
    (str(repo / "backend/migrations"), "backend/migrations"),
    (str(stage / "payload-manifest.json"), "."),
]
for name in ("mysql", "playwright", "codex", "licenses"):
    datas.append((str(stage / name), name))
hiddenimports = collect_submodules("app") + collect_submodules("sqlalchemy.dialects.mysql")
binaries = []
for package in ("playwright", "PIL", "certifi", "pystray", "tzdata"):
    package_data, package_binaries, package_imports = collect_all(package)
    datas += package_data
    binaries += package_binaries
    hiddenimports += package_imports
hiddenimports += ["win32api", "win32con", "win32security", "win32crypt", "win32job", "win32process", "win32pipe", "win32file", "win32event", "ntsecuritycon", "win32com.shell.shell", "win32com.shell.shellcon", "tkinter", "tkinter.filedialog", "tkinter.messagebox", "tkinter.simpledialog", "tkinter.ttk"]
a = Analysis([str(Path(SPECPATH) / "console.py")], pathex=[str(repo / "backend")],
             binaries=binaries, datas=datas, hiddenimports=hiddenimports, excludes=["pytest", "ruff"], noarchive=False)
pyz = PYZ(a.pure)
console = EXE(pyz, a.scripts, [], exclude_binaries=True, name="GuLuNote.Cli", console=True)
# The same allowlisted entry supports GUI and CLI. Default command opens Tk.
gui = EXE(pyz, a.scripts, [], exclude_binaries=True, name="GuLuNote.App", console=False)
coll = COLLECT(console, gui, a.binaries, a.datas, name="GuLuNoteApp")
