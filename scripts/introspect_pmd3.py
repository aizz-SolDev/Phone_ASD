"""Introspect the installed pymobiledevice3 for the APIs we need.

Writes the interesting symbols so we code against the real API instead of
guessing. Usage: python scripts\\introspect_pmd3.py
"""

from __future__ import annotations

import pathlib
import sys

try:
    import pymobiledevice3
except ImportError:
    print("pymobiledevice3 belum terpasang")
    raise SystemExit(1)

root = pathlib.Path(pymobiledevice3.__file__).parent
print(f"PKG: {root}")
print(f"VERSION: {getattr(pymobiledevice3, '__version__', '?')}")

PATTERNS = [
    "start_video_stream",
    "video_stream",
    "read_video",
    "Display",
    "CoreDevice",
    "universal_hid",
    "HidService",
    "hid_service",
    "auto_mount",
    "mount_developer",
    "DeveloperMode",
    "enable_developer_mode",
]

for pattern in PATTERNS:
    hits: list[str] = []
    for path in root.rglob("*.py"):
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for index, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if pattern not in line:
                continue
            if stripped.startswith(("def ", "class ", "async def ")):
                hits.append(f"{path.relative_to(root)}:{index}: {stripped[:120]}")
    print(f"\n=== {pattern} ({len(hits)}) ===")
    for hit in hits[:14]:
        print("   ", hit)

sys.stdout.flush()
