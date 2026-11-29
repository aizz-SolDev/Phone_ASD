"""Acceptance test on a REAL Android device.

Verifies what a mock cannot:

* the on-device ``scrcpy-server`` version handshake (the jar version must match
  the ``app_process`` argument);
* the server's dummy byte followed by the 64-byte device name - getting this
  wrong corrupts the stream from the very first byte;
* decoding a real MediaCodec H.264 stream into JPEG;
* the bidirectional control socket and input injection latency.

Usage::

    python tests\\test_device_real.py              # first online device
    python tests\\test_device_real.py <serial>     # specific device
"""

from __future__ import annotations

import queue
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine import adb, console, scrcpy  # noqa: E402
from engine.session import MirrorSession, SessionConfig  # noqa: E402

console.harden_streams()

FAILURES: list[str] = []


def expect(name: str, condition: bool, detail: object = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        FAILURES.append(name)
        print(f"  FAIL {name}  {detail}")


def wait_until(predicate, timeout: float = 30.0, interval: float = 0.1) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def pick_device(serial: str | None) -> adb.Device:
    devices = adb.devices(include_offline=True)
    if serial:
        for device in devices:
            if device.serial == serial:
                if not device.online:
                    raise SystemExit(f"device {serial} state={device.state}")
                return device
        raise SystemExit(f"device {serial} tidak ditemukan")

    online = [device for device in devices if device.online]
    if online:
        return online[0]

    unauthorized = [device.serial for device in devices if device.state == "unauthorized"]
    if unauthorized:
        raise SystemExit(
            "device terdeteksi tapi BELUM di-authorize: "
            + ", ".join(unauthorized)
            + "\n-> di HP: Allow USB debugging? -> centang Always allow -> Allow"
        )
    raise SystemExit(
        "tidak ada device online.\n"
        "-> cek: USB debugging ON, kabel data (bukan charge-only), mode File Transfer, "
        "dan driver USB vendor"
    )


def device_info(serial: str) -> dict:
    def get(*args: str) -> str:
        return adb.shell(serial, *args, check=False).strip()

    return {
        "model": get("getprop", "ro.product.model"),
        "brand": get("getprop", "ro.product.brand"),
        "android": get("getprop", "ro.build.version.release"),
        "sdk": get("getprop", "ro.build.version.sdk"),
        "abi": get("getprop", "ro.product.cpu.abi"),
        "wm_size": get("wm", "size").replace("\n", " "),
    }


def main() -> int:
    serial = sys.argv[1] if len(sys.argv) > 1 else None

    print("== 0. adb ==")
    print(f"  {adb.version()}")
    adb.start_server()
    device = pick_device(serial)
    print(f"  device: {device.serial}  ({device.connection})")
    info = device_info(device.serial)
    for key, value in info.items():
        print(f"  {key}: {value}")
    expect("jar scrcpy-server tersedia", scrcpy.jar_available(), scrcpy.SERVER_JAR)
    print(f"  scrcpy-server versi: {scrcpy.server_version()}")

    session = MirrorSession()
    frames: list[bytes] = []
    channel: queue.Queue | None = None
    try:
        print("\n== 1. start sesi ==")
        started = time.time()
        session.start(
            SessionConfig(
                serial=device.serial,
                max_size=1280,
                max_fps=60,
                preview_width=720,
                quality=70,
                target_fps=60,
            )
        )
        expect(
            "state -> running",
            wait_until(lambda: session.state == "running", 45),
            f"{session.state} {session.error or ''}",
        )
        if session.state != "running":
            if session.server is not None:
                print("  server log:")
                print("   ", session.server.server_log().strip()[:800])
            return 1
        print(f"  waktu start: {time.time() - started:.1f} s")

        expect(
            "dummy byte + 64 B nama device terbaca",
            bool(session.device_name),
            session.device_name,
        )
        expect(
            "resolusi dari stream header",
            session.device_size[0] > 0 and session.device_size[1] > 0,
            session.device_size,
        )
        codec = session.server.codec_id if session.server else ""
        expect("codec id terbaca", bool(codec), codec)
        expect("mode input == control", session._input_mode() == "control", session._input_mode())

        print("\n== 2. video ==")
        channel = session.subscribe()

        def collect() -> bool:
            try:
                while True:
                    frames.append(channel.get_nowait())
            except queue.Empty:
                pass
            return len(frames) >= 10

        expect(">= 10 frame ter-decode jadi JPEG", wait_until(collect, 40), len(frames))
        expect(
            "frame JPEG valid (SOI)",
            bool(frames) and frames[-1][:2] == b"\xff\xd8",
            frames[-1][:4].hex() if frames else None,
        )

        print("  menggerakkan layar (swipe berulang) supaya encoder mengirim frame...")
        stop_motion = threading.Event()

        def drive_screen() -> None:
            # MediaCodec only emits on change, so a static screen legitimately
            # produces a couple of frames per second. Drive real motion to
            # measure the achievable frame rate.
            while not stop_motion.wait(0.3):
                try:
                    session.command(
                        "swipe",
                        {"x1": 0.5, "y1": 0.75, "x2": 0.5, "y2": 0.30, "ms": 120},
                    )
                except Exception:  # noqa: BLE001
                    return

        motion = threading.Thread(target=drive_screen, daemon=True)
        motion.start()
        # Measure with the encoder's own counters: the subscriber queue holds at
        # most two frames on purpose (drop-oldest), so counting queue items
        # measures nothing useful.
        stats_before = session.status()["stats"] or {}
        window_start = time.time()
        time.sleep(5.0)
        stats_after = session.status()["stats"] or {}
        elapsed = max(time.time() - window_start, 0.001)
        packets = stats_after.get("frames_in", 0) - stats_before.get("frames_in", 0)
        encoded = stats_after.get("frames_out", 0) - stats_before.get("frames_out", 0)
        fps = encoded / elapsed
        stop_motion.set()
        motion.join(timeout=2)
        print(
            f"  paket dari device: {packets}, JPEG jadi: {encoded} "
            f"dalam {elapsed:.1f}s -> {fps:.1f} fps"
        )
        expect("fps > 5 dengan layar bergerak", fps > 5, f"{fps:.1f} fps")
        print(f"  stats: {session.status()['stats']}")

        print("\n== 3. input via control socket ==")
        for action, payload in (
            ("wake", {}),
            ("home", {}),
            ("tap", {"x": 0.5, "y": 0.85}),
            ("swipe_left", {}),
            ("screen_on", {}),
        ):
            t0 = time.time()
            result = session.command(action, payload)
            elapsed_ms = (time.time() - t0) * 1000
            expect(
                f"input '{action}' lewat control socket",
                str(result).startswith("control:"),
                result,
            )
            print(f"       {elapsed_ms:.1f} ms")
        expect("control_events >= 5", session.control_events >= 5, session.control_events)

        print("\n== 4. device -> client ==")
        messages = session.server.device_messages if session.server else 0
        print(f"  device_messages diterima: {messages}")
        print(f"  clipboard: {session.clipboard!r}")

        print("\n== 5. status akhir ==")
        status = session.status()
        print(f"  input.mode={status['input']['mode']}")
        for event in status["events"][-5:]:
            print(f"    [{event['level']}] {event['message']}")
    finally:
        print("\n== 6. teardown ==")
        session.stop()
        if channel is not None:
            session.unsubscribe(channel)

    expect("state idle setelah stop", session.state == "idle", session.state)
    forwards = adb.run(["forward", "--list"], timeout=15, check=False)
    expect(
        "tidak ada adb forward tertinggal",
        "27183" not in forwards and "27184" not in forwards,
        forwards.strip(),
    )

    print()
    if FAILURES:
        print(f"HASIL: {len(FAILURES)} GAGAL -> {', '.join(FAILURES)}")
        return 1
    print("HASIL: acceptance test di HP asli LULUS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

