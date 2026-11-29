"""Build SolDev Mirror as a standalone Windows app.

    python build_exe.py              # dist/SolDevMirror/SolDevMirror.exe (no console)
    python build_exe.py --console    # keep a console window (debugging)
    python build_exe.py --clean      # wipe build/ and dist/ first

The result is a folder with ``SolDevMirror.exe`` plus its DLLs: double click it
and it runs as its own app (own icon, own process name, no Python visible).

Needs PyInstaller: ``python -m pip install pyinstaller``.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    parser = argparse.ArgumentParser(description="Build SolDevMirror.exe")
    parser.add_argument(
        "--console", action="store_true", help="keep a console window (debugging)"
    )
    parser.add_argument(
        "--clean", action="store_true", help="remove build/ and dist/ first"
    )
    parser.add_argument(
        "--no-vendor",
        action="store_true",
        help="do not copy vendor/ (adb + scrcpy-server) next to the exe",
    )
    args = parser.parse_args()

    if args.clean:
        for name in ("build", "dist"):
            shutil.rmtree(ROOT / name, ignore_errors=True)
            print(f"dihapus: {name}/")

    print("[1/3] regenerate icon ...", flush=True)
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "make_icon.py")], cwd=ROOT, check=True
    )

    print("[2/3] pyinstaller ...", flush=True)
    environment = dict(os.environ)
    environment["SOLDEV_CONSOLE"] = "1" if args.console else "0"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            str(ROOT / "SolDevMirror.spec"),
            "--noconfirm",
            "--distpath",
            str(ROOT / "dist"),
            "--workpath",
            str(ROOT / "build"),
        ],
        cwd=ROOT,
        env=environment,
    )
    if result.returncode != 0:
        print("BUILD GAGAL")
        return result.returncode

    exe = ROOT / "dist" / "SolDevMirror" / "SolDevMirror.exe"
    if not exe.is_file():
        print("BUILD SELESAI tapi exe tidak ditemukan")
        return 1

    print("[3/3] copy vendor/ (adb + scrcpy-server) di samping exe ...", flush=True)
    source = ROOT / "vendor"
    target = exe.parent / "vendor"
    if args.no_vendor:
        print("      dilewati (--no-vendor): jalankan scripts\\setup-vendor.ps1 manual")
    elif source.is_dir():
        shutil.copytree(source, target, dirs_exist_ok=True)
        print(f"      {target}")
    else:
        print("      vendor/ belum ada: jalankan scripts\\setup-vendor.ps1 dulu")

    size = sum(item.stat().st_size for item in exe.parent.rglob("*") if item.is_file())
    print(f"      selesai: {exe}")
    print(f"      total paket: {size / 1024 / 1024:.0f} MB")
    print("      jalankan: double click SolDevMirror.exe")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
