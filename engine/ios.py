"""iOS support status.

Mirroring an iPhone from Windows has no official API. The realistic routes are:

1. *AirPlay receiver* (Wi-Fi): implement Apple's AirPlay mirroring protocol.
   The known open implementation is ``uxplay`` (GPL-3.0, needs GStreamer).
2. *USB*: the QuickTime / CoreMediaIO tunnel exposed by ``libimobiledevice``
   (LGPL-2.1) or ``pymobiledevice3`` (GPL-3.0). Needs the Apple Mobile Device
   Support driver (iTunes / "Apple Devices") and, on iOS 17+, an administrator
   tunnel.

Neither route is wired up in this build; this module only reports what the host
already provides so the UI can be honest about it (Fase 2 in AGENTS.md).
"""

from __future__ import annotations

import shutil
from pathlib import Path

NOTES = (
    "iOS belum diimplementasikan. Butuh AirPlay receiver (Wi-Fi) atau tunnel USB "
    "QuickTime; tidak ada API resmi Apple untuk Windows."
)

APPLE_SUPPORT_DIRS = (
    r"C:\Program Files\Common Files\Apple\Mobile Device Support",
    r"C:\Program Files\Apple\Mobile Device Support",
    r"C:\Program Files\iTunes",
    r"C:\Program Files\WindowsApps",
)


def _has_tool(name: str) -> bool:
    return bool(shutil.which(name))


def detect() -> dict:
    """Host-side readiness report for the iOS route."""
    return {
        "implemented": False,
        "apple_driver": any(Path(p).exists() for p in APPLE_SUPPORT_DIRS),
        "libimobiledevice": _has_tool("ideviceinfo"),
        "pymobiledevice3": _has_tool("pymobiledevice3"),
        "uxplay": _has_tool("uxplay"),
        "notes": NOTES,
        "plan": [
            "AirPlay receiver untuk mirroring Wi-Fi (HD)",
            "libimobiledevice QuickTime tunnel untuk mirroring USB",
            "butuh keputusan lisensi: uxplay GPL-3.0 vs implementasi sendiri",
        ],
    }
