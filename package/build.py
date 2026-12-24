"""Make the zip for a user: dist/SubSync.zip. Run: python package/build.py"""
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parent.parent
CMD = '@echo off\r\npowershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0{}" %*\r\npause\r\n'
files = {f"subsync/{p.name}": p.read_bytes() for p in (root / "subsync").glob("*.py")}
for name in ("pyproject.toml", "uv.lock", "install.ps1", "uninstall.ps1", "stop.ps1", "README.md", "LICENSE"):
    files[name] = (root / name).read_bytes()
for name in ("setup.ps1", "START HERE.txt"):
    text = (root / "package" / name).read_text("utf-8")
    files[name] = text.replace("\n", "\r\n").encode("ascii")  # Windows PowerShell 5.1 misreads other characters
files["setup.cmd"] = CMD.format("setup.ps1").encode()
files["uninstall.cmd"] = CMD.format("uninstall.ps1").encode()
out = root / "dist" / "SubSync.zip"
out.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for name, body in sorted(files.items()):
        z.writestr(f"SubSync/{name}", body)
print(out, out.stat().st_size, "bytes,", len(files), "files")
