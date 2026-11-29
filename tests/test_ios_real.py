"""Acceptance test on a REAL iPhone / iPad.

Auto-detects which route applies and verifies as far as it can:

* **iOS 27+** -> pymobiledevice3 (USB or Wi-Fi). The viewer must come up and
  answer HTTP; that exercises the tunnel, the CoreDevice display service and the
  HID side of the stack.
* **iOS 17-26** -> AirPlay only (Apple sends no frames over USB/Wi-Fi). uxplay
  must be installed and its sink must start listening. The phone cannot be
  forced to mirror, so this ends by telling you what to tap on the device.

Usage::

    python tests\\test_ios_real.py
    python tests\\test_ios_real.py --wait 300     # poll for the device first
"""

from __future__ import annotations

import argparse
import socket
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine import airplay, console, ios_native  # noqa: E402

console.harden_streams()

FAILURES: list[str] = []
TEST_PORT = 8799


def expect(name: str, condition: bool, detail: object = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        FAILURES.append(name)
        print(f"  FAIL {name}  {detail}")


def device_version(device: dict) -> str:
    for key in ("ProductVersion", "product_version", "ProductVersionString"):
        value = device.get(key)
        if value:
            return str(value)
    return ""


def device_name(device: dict) -> str:
    for key in ("DeviceName", "device_name", "ProductType"):
        value = device.get(key)
        if value:
            return str(value)
    return str(device.get("UniqueDeviceID", "?"))[:12]


def wait_for_device(timeout: float) -> list[dict]:
    deadline = time.time() + timeout
    while True:
        devices = ios_native.list_devices()
        if devices:
            return devices
        if time.time() >= deadline:
            return []
        print("  menunggu iPhone/iPad… (colok kabel lalu pilih Trust This Computer)")
        time.sleep(4)


def check_native_route(device: dict) -> int:
    print("\n== jalur pymobiledevice3 (iOS 27+) ==")
    print(f"  device: {device_name(device)} · iOS {device_version(device)}")
    print("  mengaktifkan DDI (mounter auto-mount)… bisa beberapa menit kalau")
    print("  citra DDI-nya belum ada di cache")
    try:
        output = ios_native.mount_ddi()
        print("  " + (output.splitlines()[-1] if output else "DDI ok"))
        expect("mounter auto-mount berhasil", True)
    except ios_native.NativeIosError as exc:
        expect("mounter auto-mount berhasil", False, str(exc)[:300])

    viewer = ios_native.NativeIosViewer(http_port=TEST_PORT)
    try:
        print(f"  menjalankan viewer: {' '.join(viewer.command())}")
        url = viewer.start(timeout=75)
        expect("viewer iOS siap (HTTP menjawab)", bool(url), url)
        expect(
            "viewer masih hidup",
            viewer.process is not None and viewer.process.poll() is None,
            viewer.log_tail()[-400:],
        )

        import urllib.error
        import urllib.request

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        code = 0
        try:
            with opener.open(url, timeout=20) as response:
                code = response.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        except Exception as exc:  # noqa: BLE001
            print(f"       ({exc})")
        expect("halaman viewer mengembalikan 200", code == 200, code)
    finally:
        viewer.stop()
        print("  viewer dihentikan")

    print(f"  log viewer: {viewer.log_path}")
    print()
    if FAILURES:
        print(f"HASIL: {len(FAILURES)} GAGAL -> {', '.join(FAILURES)}")
        return 1
    print("HASIL: jalur iOS 27+ terverifikasi di iPhone asli")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Acceptance test di iPhone/iPad asli")
    parser.add_argument("--wait", type=float, default=0.0, help="tunggu device (detik)")
    args = parser.parse_args()

    print("== 0. pymobiledevice3 ==")
    expect(
        "pymobiledevice3 tersedia",
        ios_native.cli_available(),
        "pip install pymobiledevice3",
    )
    print(f"  versi: {ios_native.cli_version()}")
    if not ios_native.cli_available():
        print(f"\nHASIL: {len(FAILURES)} GAGAL")
        return 1

    devices = ios_native.list_devices()
    if not devices and args.wait > 0:
        devices = wait_for_device(args.wait)
    expect(
        "iPhone/iPad terdeteksi (usbmux)",
        bool(devices),
        "colok kabel, buka kunci layar, lalu pilih 'Trust This Computer'",
    )
    if not devices:
        print("\nHASIL: 1 GAGAL (device belum terdeteksi)")
        return 1

    for device in devices:
        print(
            f"  device: {device_name(device)} · iOS {device_version(device)} · "
            f"{str(device.get('UniqueDeviceID', ''))[:8]}…"
        )

    versions = [ios_native.version_tuple(device_version(d)) for d in devices]
    newest = max(versions) if versions else ()
    print(f"  iOS tertinggi: {'.'.join(str(v) for v in newest) or '?'}")

    if newest >= ios_native.MIN_IOS_VERSION:
        return check_native_route(devices[0])

    print(
        "\n  >>> iPhone ini iOS < 27: Apple tidak mengirim frame lewat USB/Wi-Fi,\n"
        "      jadi yang berlaku adalah jalur AirPlay (17-26)."
    )
    return check_airplay_route()


def check_airplay_route() -> int:
    print("\n== jalur AirPlay (iOS 17-26) ==")
    binary = airplay.resolve_binary()
    expect("uxplay terpasang", binary is not None, airplay.instructions())
    if binary is None:
        print(f"\nHASIL: {len(FAILURES)} GAGAL (uxplay belum ada)")
        return 1

    print(f"  uxplay: {binary}")
    receiver = airplay.AirplayReceiver(port=airplay.DEFAULT_PORT)
    try:
        receiver.start()
        expect(
            "proses uxplay hidup",
            receiver.process is not None and receiver.process.poll() is None,
            receiver.server_log()[-400:],
        )
        receiver.connect(timeout=20)
        expect("sink uxplay menerima koneksi", receiver.stream_sock is not None)
        print("  menunggu 30 s apakah iPhone mengirim frame.")
        print("  Di iPhone: Control Center -> Screen Mirroring -> 'SolDev Mirror'")
        received = b""
        if receiver.stream_sock is not None:
            receiver.stream_sock.settimeout(30)
            try:
                received = receiver.stream_sock.recv(4096)
            except (socket.timeout, OSError):
                received = b""
        expect(
            "menerima data video dari iPhone",
            bool(received),
            "belum ada data: pilih receiver di iPhone lalu ulangi tes ini",
        )
        if received:
            from engine.encoder import detect_codec

            codec = detect_codec(received)
            expect("codec terdeteksi dari stream iPhone", codec in ("h264", "hevc"), codec)
            print(f"  codec: {codec}")
    finally:
        receiver.stop()

    print()
    if FAILURES:
        print(f"HASIL: {len(FAILURES)} GAGAL -> {', '.join(FAILURES)}")
        return 1
    print("HASIL: jalur AirPlay terverifikasi di iPhone asli")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
