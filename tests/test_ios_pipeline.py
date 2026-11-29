"""iOS / AirPlay video pipeline test - no iPhone required.

An iPhone mirroring over Wi-Fi exercises: the AirPlay receiver lifecycle,
connecting to its GStreamer sink, codec auto-detection (H.264 vs HEVC),
decoding the raw Annex-B stream to JPEG, and the session-level fan-out the UI
consumes. ``scripts/mock_airplay.py`` reproduces the stream side, so all of that
is verifiable here.

Run:  python tests\\test_ios_pipeline.py
"""

from __future__ import annotations

import io
import queue
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from engine import airplay  # noqa: E402
from engine.encoder import H264ToJpeg, detect_codec  # noqa: E402
from engine.session import MirrorSession, SessionConfig  # noqa: E402
from scripts.mock_airplay import MockAirplayReceiver  # noqa: E402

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


def test_codec_detection() -> None:
    h264_sps = bytes([0, 0, 0, 1, 0x67, 0x42, 0x80, 0x20])
    hevc_vps = bytes([0, 0, 0, 1, 0x40, 0x01, 0x0C, 0x01])
    h264_idr = bytes([0, 0, 1, 0x65, 0x88, 0x84])
    expect("detect h264 dari SPS", detect_codec(h264_sps) == "h264", detect_codec(h264_sps))
    expect("detect hevc dari VPS", detect_codec(hevc_vps) == "hevc", detect_codec(hevc_vps))
    expect("detect h264 dari IDR", detect_codec(h264_idr) == "h264")
    expect("None kalau belum ada NAL", detect_codec(b"\x00\x01") is None)


def test_receiver_pipeline() -> None:
    mock = MockAirplayReceiver(port=0, frames=100_000).start()
    receiver = airplay.AirplayReceiver(port=mock.port, external=True)
    try:
        expect("mode external: uxplay tidak dijalankan", receiver.external is True)
        receiver.connect(timeout=8)
        expect("terhubung ke sink receiver", receiver.stream_sock is not None)

        encoder = H264ToJpeg(preview_width=360, quality=70, target_fps=60)
        pending = b""
        detected: str | None = None
        frames = 0
        last: bytes | None = None
        deadline = time.time() + 30
        while frames < 10 and time.time() < deadline:
            for chunk in receiver.read_chunks():
                if detected is None:
                    pending += chunk
                    detected = detect_codec(pending)
                    if detected is None:
                        continue
                    chunk, pending = pending, b""
                    encoder.codec_name = detected
                    encoder.drop_codec()
                jpeg = encoder.feed(chunk)
                if jpeg is not None:
                    frames += 1
                    last = jpeg
                if frames >= 10:
                    break
        expect("codec terdeteksi dari stream", detected == "h264", detected)
        expect(">= 10 frame ter-decode jadi JPEG", frames >= 10, frames)

        if last:
            image = Image.open(io.BytesIO(last))
            expect("JPEG valid (SOI)", last[:2] == b"\xff\xd8")
            expect(
                "di-downscale ke 360x780",
                (image.width, image.height) == (360, 780),
                f"{image.width}x{image.height}",
            )
        else:
            expect("ada JPEG", False)
    finally:
        receiver.stop()
        mock.stop()
    expect("mock airplay tanpa error", mock.error is None, mock.error)


def test_session_airplay() -> None:
    mock = MockAirplayReceiver(port=0, frames=100_000).start()
    session = MirrorSession()
    frames: list[bytes] = []
    channel: queue.Queue | None = None
    try:
        session.start(
            SessionConfig(
                serial="",
                source="airplay",
                airplay_port=mock.port,
                airplay_name="SolDev Mirror",
                external_source=True,
                preview_width=360,
                target_fps=60,
            )
        )
        expect(
            "state -> running (airplay)",
            wait_until(lambda: session.state == "running", 25),
            f"{session.state} {session.error or ''}",
        )
        expect("status.source == airplay", session.status()["source"] == "airplay")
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
        expect("frame JPEG valid", bool(frames) and frames[-1][:2] == b"\xff\xd8")
        expect("device_size dari frame", session.device_size == (540, 1170), session.device_size)

        try:
            session.command("home")
            expect("input iOS ditolak dengan pesan jelas", False, "tidak error")
        except ValueError as exc:
            expect("input iOS ditolak dengan pesan jelas", "AirPlay" in str(exc), exc)

        status = session.status()
        expect(
            "mode input == idle (tanpa jalur input)",
            status["input"]["mode"] == "idle",
            status["input"],
        )
    finally:
        session.stop()
        if channel is not None:
            session.unsubscribe(channel)
        mock.stop()

    expect("state idle setelah stop", session.state == "idle", session.state)
    expect("mock airplay tanpa error", mock.error is None, mock.error)
    expect("teardown tidak menyisakan receiver", session.airplay is None)


def main() -> int:
    print("test_codec_detection")
    test_codec_detection()
    print("\ntest_receiver_pipeline (mock AirPlay)")
    test_receiver_pipeline()
    print("\ntest_session_airplay (MirrorSession source=airplay)")
    test_session_airplay()

    print()
    if FAILURES:
        print(f"HASIL: {len(FAILURES)} GAGAL -> {', '.join(FAILURES)}")
        return 1
    print("HASIL: pipeline iOS/AirPlay LULUS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

