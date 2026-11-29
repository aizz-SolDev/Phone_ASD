"""iOS support status.

Mirroring an iPhone to Windows has no official API from Apple, so every app that
does it uses a reverse-engineered route. There are two:

1. **Wi-Fi / AirPlay** - an AirPlay *receiver* (uxplay, GPL-3.0) that the iPhone
   mirrors to. This is implemented here: :mod:`engine.airplay` drives uxplay,
   reads its raw H.264/HEVC elementary stream and feeds the normal preview
   pipeline. Verified end to end against ``scripts/mock_airplay.py``; needs an
   iPhone + uxplay to be verified for real.
2. **USB / QuickTime tunnel** - ``pymobiledevice3`` (GPL-3.0) or
   ``libimobiledevice`` (LGPL-2.1). The current pymobiledevice3 screen mirroring
   needs iOS 27+, Developer Mode and a mounted DeveloperDiskImage, so it is not
   wired up. Input injection (touch/keyboard) is only possible on this route.

This module reports what the host provides so the UI can be honest about it.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from . import airplay

APPLE_SUPPORT_DIRS = (
    r"C:\Program Files\Common Files\Apple\Mobile Device Support",
    r"C:\Program Files\Apple\Mobile Device Support",
    r"C:\Program Files\iTunes",
)


def _has_tool(name: str) -> bool:
    return bool(shutil.which(name))


def detect() -> dict:
    """Host-side readiness report for the iOS routes."""
    uxplay = airplay.resolve_binary()
    return {
        # AirPlay video path is implemented; USB is not.
        "implemented": True,
        "airplay_ready": uxplay is not None,
        "airplay_binary": str(uxplay) if uxplay else "",
        "airplay_port": airplay.DEFAULT_PORT,
        "airplay_name": airplay.DEFAULT_NAME,
        "instructions": airplay.instructions(),
        "apple_driver": any(Path(p).exists() for p in APPLE_SUPPORT_DIRS),
        "libimobiledevice": _has_tool("ideviceinfo"),
        "pymobiledevice3": _has_tool("pymobiledevice3"),
        "notes": (
            "iOS lewat Wi-Fi (AirPlay) siap dipakai kalau uxplay terpasang. "
            "Jalur USB belum di-wire: mirroring pymobiledevice3 butuh iOS 27+, "
            "Developer Mode, dan DDI ter-mount."
        ),
        "plan": [
            "Wi-Fi: uxplay + GStreamer -> stream H.264/HEVC -> pipeline preview",
            "USB (opsional): pymobiledevice3 QuickTime -> video + kontrol input",
        ],
    }

