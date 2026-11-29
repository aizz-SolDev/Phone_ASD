"""Session-level end-to-end test: ``MirrorSession`` + mock device.

This exercises exactly the code path the UI drives through
``POST /api/session/start``: adb-free device resolution, encoder setup, the
frame subscriber fan-out used by ``/ws/stream``, control-socket input, and
clean teardown.

Run:  python tests\\test_session_mock.py
"""

from __future__ import annotations

import queue
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.session import MirrorSession, SessionConfig  # noqa: E402
from scripts.mock_device import MockScrcpyServer  # noqa: E402

FAILURES: list[str] = []


def expect(name: str, condition: bool, detail: object = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        FAILURES.append(name)
        print(f"  FAIL {name}  {detail}")


def wait_until(predicate, timeout: float = 20.0, interval: float = 0.1) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def wait_until(predicate, timeout: float = 20.0, interval: float = 0.1) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def main() -> int:
    mock = MockScrcpyServer(video_port=0, control_port=0, frames=1_000_000, fps=30)
    mock.start()
    print(f"  mock video={mock.video_port} control={mock.control_port}")

    session = MirrorSession()
    session.enable_mock(mock.video_port, mock.control_port)

    frames: list[bytes] = []
    channel: queue.Queue | None = None
    try:
        session.start(
            SessionConfig(
                serial="mock",
                max_size=720,
                max_fps=60,
                preview_width=360,
                quality=70,
                target_fps=60,
            )
        )
        expect(
            "state -> running",
            wait_until(lambda: session.state == "running", 25),
            session.state,
        )
        expect(
            "device name dari sesi",
            session.device_name == "Mock Pixel",
            session.device_name,
        )
        expect(
            "device_size 720x1280",
            session.device_size == (720, 1280),
            session.device_size,
        )
        expect(
            "mode input == control", session._input_mode() == "control", session._input_mode()
        )

        channel = session.subscribe()

        def collect() -> bool:
            try:
                while True:
                    frames.append(channel.get_nowait())
            except queue.Empty:
                pass
            return len(frames) >= 5

        expect(
            ">= 5 frame lewat subscriber (jalur /ws/stream)",
            wait_until(collect, 25),
            len(frames),
        )
        expect(
            "frame berupa JPEG valid",
            bool(frames) and frames[-1][:2] == b"\xff\xd8",
            frames[-1][:4].hex() if frames else None,
        )

        stats = session.status()["stats"] or {}
        expect("stats.frames_out > 0", stats.get("frames_out", 0) > 0, stats)

        result = session.command("home")
        expect("input 'home' via control socket", str(result).startswith("control:"), result)
        result = session.command("tap", {"x": 0.5, "y": 0.5})
        expect("input 'tap' via control socket", str(result).startswith("control:"), result)
        expect("control_events >= 2", session.control_events >= 2, session.control_events)
        expect(
            "clipboard device masuk ke sesi",
            wait_until(lambda: session.clipboard != "", 8),
            session.clipboard,
        )

        status = session.status()
        expect(
            "status.input.mode == control",
            status["input"]["mode"] == "control",
            status["input"],
        )
        expect("event log terisi", len(status["events"]) > 0, status["events"][:2])
    finally:
        session.stop()
        if channel is not None:
            session.unsubscribe(channel)
        mock.stop()

    expect("state kembali idle setelah stop", session.state == "idle", session.state)
    expect("mock tanpa error", mock.error is None, mock.error)

    print()
    if FAILURES:
        print(f"HASIL: {len(FAILURES)} GAGAL -> {', '.join(FAILURES)}")
        return 1
    print("HASIL: sesi + mock device LULUS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
