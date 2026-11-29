"""Filesystem locations that work both from source and in a frozen build.

PyInstaller (onedir) layout::

    dist/SolDevMirror/SolDevMirror.exe     <- user double-clicks this
    dist/SolDevMirror/vendor/...           <- adb + scrcpy-server (NOT bundled)
    dist/SolDevMirror/_internal/...        <- bundled code, app/static, assets

``vendor/`` is deliberately not bundled: Android platform-tools (adb) may not be
redistributed under Google's SDK terms. The build script copies it next to the
exe for convenience, and ``SOLDEV_VENDOR`` can point anywhere.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """What the user sees: the folder of the exe when frozen, else the repo root."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def bundle_dir() -> Path:
    """Where bundled resources live (code, ``app/static``, ``assets``)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent.parent


def vendor_dir() -> Path:
    """Locate ``vendor/`` (adb + scrcpy-server).

    Order: ``SOLDEV_VENDOR`` env var, next to the exe/repo, inside the bundle,
    then the repo root as a last resort.
    """
    candidates: list[Path] = []
    override = os.environ.get("SOLDEV_VENDOR")
    if override:
        candidates.append(Path(override))
    candidates.append(app_dir() / "vendor")
    bundle = bundle_dir()
    if bundle != app_dir():
        candidates.append(bundle / "vendor")
    candidates.append(Path(__file__).resolve().parent.parent / "vendor")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[1]


ASSETS_DIR = bundle_dir() / "assets"
STATIC_DIR = bundle_dir() / "app" / "static"
