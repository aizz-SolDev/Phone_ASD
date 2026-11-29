"""Smoke-test the running SolDev Mirror app over its own HTTP API.

Exercises exactly the endpoints the UI calls, against a real device:

    GET  /api/status          -> adb + device list
    POST /api/session/start   -> start mirroring
    GET  /api/session         -> state + encoder stats
    POST /api/input           -> control socket input
    POST /api/session/stop    -> teardown

Usage::

    python run.py                 # in one terminal
    python scripts\\smoke_api.py   # in another
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"

# Bypass any system/env proxy: a proxy configured for outbound traffic makes
# requests to 127.0.0.1 hang until they time out.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(path: str, payload: dict | None = None) -> dict:
    body = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        BASE + path,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST" if body is not None else "GET",
    )
    with OPENER.open(request, timeout=40) as response:
        return json.loads(response.read().decode())


def main() -> int:
    status = call("/api/status")
    print(f"  app      : {status['app']['name']} {status['app']['version']}")
    print(f"  adb      : {status['adb']['version']}")
    print(f"  scrcpy   : {status['scrcpy']['version']} (jar: {status['scrcpy']['jar']})")
    print(f"  ios      : implemented={status['ios']['implemented']}")

    serials = [device["serial"] for device in status["devices"]]
    print(f"  devices  : {serials}")
    serial = next(
        (device["serial"] for device in status["devices"] if device["state"] == "device"),
        None,
    )
    if not serial:
        print("  GAGAL: tidak ada device online")
        return 1

    print(f"\n  start    : {serial}")
    started = call(
        "/api/session/start",
        {"serial": serial, "max_size": 1280, "preview_width": 720, "target_fps": 60},
    )
    print(f"  state    : {started['state']}")

    session = started
    for _ in range(40):
        time.sleep(1)
        session = call("/api/session")
        stats = session.get("stats") or {}
        if session["state"] == "running" and stats.get("frames_out", 0) > 0:
            break
    print(f"  state    : {session['state']}  size={session['device_size']}")
    print(f"  name     : {session['device_name']!r}")
    print(f"  stats    : {session.get('stats')}")
    print(f"  input    : {session['input']}")

    if session["state"] != "running" or not (session.get("stats") or {}).get("frames_out"):
        print(f"  GAGAL: {session.get('error')}")
        return 1

    print("\n  input lewat API (jalur yang dipakai UI):")
    for action in ("home", "swipe_left", "swipe_right", "screen_on", "wake"):
        result = call("/api/input", {"action": action, "payload": {}})
        print(f"    {action:12s} -> {result['output']}")

    time.sleep(3)
    session = call("/api/session")
    stats = session.get("stats") or {}
    print(f"\n  stats akhir : frames_in={stats.get('frames_in')} "
          f"frames_out={stats.get('frames_out')} decoded={stats.get('decoder_ms')}ms")
    print(f"  control_events: {session['input']['control_events']}")
    print(f"  stop        : {call('/api/session/stop', {})['state']}")

    print("\nHASIL: API + sesi HP asli LULUS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
