# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec: build SolDev Mirror as a standalone Windows app.

Build with the wrapper so the icon is regenerated first::

    python build_exe.py

Output: ``dist/SolDevMirror/SolDevMirror.exe`` (no console window, own icon).

Notes / gotchas baked in here:

* uvicorn resolves its loop, http and websocket implementations through
  ``import_string`` at runtime, so PyInstaller cannot see them: they are listed
  in ``hiddenimports``.
* pywebview's Windows backend (edgechromium + pythonnet) is imported lazily, so
  it needs the same treatment.
* ``scripts`` has no ``__init__.py`` (namespace package) and is imported inside
  a function - also forced into ``hiddenimports``.
* ``assets`` is copied as data because the window icon is loaded at runtime and
  ``app/static`` is served by the API process.
"""

from pathlib import Path
import os

ROOT = Path(SPECPATH)  # noqa: F821 - provided by PyInstaller

HIDDEN_IMPORTS = [
    # uvicorn (dynamic import strings)
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.asyncio",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.websockets_impl",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    # pywebview Windows backend
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
    "clr_loader",
    "pythonnet",
    # our namespace package, imported inside a function
    "scripts.mock_device",
]

a = Analysis(  # noqa: F821
    ["run.py"],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[
        ("app/static", "app/static"),
        ("assets", "assets"),
        ("scripts/setup-vendor.ps1", "scripts"),
    ],
    hiddenimports=HIDDEN_IMPORTS,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "pandas", "scipy", "PyQt5", "PySide6"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SolDevMirror",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=os.environ.get("SOLDEV_CONSOLE") == "1",
    disable_windowed_traceback=False,
    icon=str(ROOT / "assets" / "soldev-mirror.ico"),
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SolDevMirror",
)
