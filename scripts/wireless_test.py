"""Wireless mirroring helper: enable adb-over-TCP, connect, and verify.

Goes through the app's own REST API, so it exercises exactly the path the UI
buttons use. It also starts a session on the ``ip:port`` transport to prove the
video really travels over Wi-Fi (not USB).

Usage::

    python run.py --headless          # or the GUI
    python scripts\\wireless_test.py              # auto: first USB device
    python scripts\\wireless_test.py 192.168.1.9  # reuse an existing Wi-Fi link
    python scripts\\wireless_test.py --port=5555

Notes for Android 9 (no wireless-debugging toggle): ``adb tcpip`` needs the
USB cable once. Android 11+ needs a one-time ``adb pair`` instead.
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8765"
# bypass any system proxy: proxied requests to 127.0.0.1 hang until timeout
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(path: str, payload: dict | None = None) -> dict:
    body = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        BASE + path,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST" if body is not None else "GET",
    )
    with OPENER.open(request, timeout=60) as response:
        return json.loads(response.read().decode())


def main() -> int:
    port = 5555
    positional: list[str] = []
    for arg in sys.argv[1:]:
        if arg.startswith("--port="):
            port = int(arg.split("=", 1)[1])
        elif arg.startswith("--"):
            print(f"argumen tidak dikenal: {arg}")
            return 2
        else:
            positional.append(arg)

    devices = call("/api/devices")["devices"]

    host = ""
    if positional:
        target = positional[0]
        if ":" in target:
            host = target.split(":")[0]
        elif re.fullmatch(r"\d+\.\d+\.\d+\.\d+", target):
            host = target
        if host:
            print(f"pakai target Wi-Fi yang diberikan: {host}:{port}")

    if not host:
        usb = next(
            (
                device
                for device in devices
                if device["state"] == "device" and ":" not in device["serial"]
            ),
            None,
        )
        if positional:
            usb = next(
                (device for device in devices if device["serial"] == positional[0]), usb
            )
        if usb is None:
            print("tidak ada device USB online; colok kabel dulu (cukup sekali)")
            return 1
        print(f"device USB: {usb['serial']}")
        result = call("/api/wireless/enable", {"serial": usb["serial"], "port": port})
        print(f"adb tcpip {port}: {result['output'].strip()}")
        host = result.get("ip")
        if not host:
            print("IP device tidak terdeteksi -> pastikan HP tersambung ke Wi-Fi")
            return 1
        print(f"ip device : {host}")

    print(f"connect ke {host}:{port} ...")
    print("  " + call("/api/wireless/connect", {"host": host, "port": port})["output"].strip())

    devices = call("/api/devices")["devices"]
    print("device terdeteksi:")
    for device in devices:
        print(f"  {device['serial']:24s} {device['connection']:5s} {device['state']}")

    wifi_serial = f"{host}:{port}"
    if not any(device["serial"] == wifi_serial for device in devices):
        print(f"GAGAL: {wifi_serial} tidak muncul di daftar device")
        return 1

    print(f"\nmulai sesi lewat Wi-Fi ({wifi_serial}) ...")
    call(
        "/api/session/start",
        {"serial": wifi_serial, "max_size": 1280, "preview_width": 720},
    )
    session: dict = {}
    for _ in range(40):
        time.sleep(1)
        session = call("/api/session")
        stats = session.get("stats") or {}
        if session["state"] == "running" and stats.get("frames_out", 0) > 0:
            break

    stats = session.get("stats") or {}
    print(f"  state : {session.get('state')}  size={session.get('device_size')}")
    print(
        f"  stats : frames_in={stats.get('frames_in')} frames_out={stats.get('frames_out')} "
        f"decoded={stats.get('decoder_ms')}ms encode={stats.get('encode_ms')}ms"
    )
    ok = session.get("state") == "running" and stats.get("frames_out", 0) > 0
    print(f"  stop  : {call('/api/session/stop', {})['state']}")

    if ok:
        print("\nHASIL: mirroring lewat Wi-Fi LULUS")
        print("Sekarang kabel USB bisa dicabut: di UI tekan Refresh, pilih entri")
        print(f"'{wifi_serial}', lalu Start.")
        return 0
    print(f"\nHASIL: GAGAL -> {session.get('error')}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
