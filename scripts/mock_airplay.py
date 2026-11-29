"""Fake AirPlay receiver so the iOS video path is testable without an iPhone.

uxplay hands the mirrored video to GStreamer, which we point at a TCP sink; our
client connects to that sink and reads the raw Annex-B elementary stream. This
mock speaks exactly that protocol: it listens on a port and streams H.264 to
whoever connects - no framing, no headers, just the elementary stream.

That is enough to exercise the whole iOS path: receiver lifecycle, the codec
auto-detection, PyAV decoding and the JPEG fan-out to the UI.

Usage::

    python scripts\\mock_airplay.py --port 7100
    python tests\\test_ios_pipeline.py
"""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# reuse the H.264 generator from the scrcpy mock
from scripts.mock_device import (  # noqa: E402
    FPS,
    HEIGHT,
    WIDTH,
    make_encoder,
    synthetic_frame,
)


class MockAirplayReceiver:
    """Streams a raw Annex-B elementary stream, like uxplay's TCP sink."""

    def __init__(
        self,
        port: int = 0,
        width: int = 540,
        height: int = 1170,
        fps: int = FPS,
        frames: int = 100_000,
    ) -> None:
        self.port = port
        self.width = width
        self.height = height
        self.fps = fps
        self.frames = frames
        self.error: str | None = None
        self.connected = threading.Event()
        self.finished = threading.Event()
        self.bytes_sent = 0
        self._listener: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self) -> "MockAirplayReceiver":
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", self.port))
        listener.listen(1)
        self.port = listener.getsockname()[1]
        self._listener = listener
        self._thread = threading.Thread(
            target=self._serve, name="mock-airplay", daemon=True
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._listener is not None:
            try:
                self._listener.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2)

    def __enter__(self) -> "MockAirplayReceiver":
        return self.start()

    def __exit__(self, *exc_info) -> None:
        self.stop()

    def _serve(self) -> None:
        listener = self._listener
        if listener is None:
            return
        try:
            conn, _ = listener.accept()
        except OSError:
            return
        with conn:
            self.connected.set()
            container, stream, buffer = make_encoder(self.width, self.height, self.fps)
            period = 1.0 / self.fps
            try:
                for index in range(self.frames):
                    if self._stop.is_set():
                        break
                    for packet in stream.encode(
                        synthetic_frame(self.width, self.height, index)
                    ):
                        container.mux(packet)
                    for chunk in buffer.drain():
                        conn.sendall(chunk)  # RAW elementary stream, no framing
                        self.bytes_sent += len(chunk)
                    time.sleep(period)
            except OSError as exc:
                if not isinstance(exc, ConnectionResetError) and not self._stop.is_set():
                    self.error = f"airplay mock: {exc}"
            finally:
                container.close()
                self.finished.set()


def main() -> int:
    parser = argparse.ArgumentParser(description="Mock AirPlay receiver")
    parser.add_argument("--port", type=int, default=7100)
    parser.add_argument("--fps", type=int, default=FPS)
    args = parser.parse_args()

    receiver = MockAirplayReceiver(port=args.port, fps=args.fps).start()
    print(f"mock AirPlay siap di tcp://127.0.0.1:{receiver.port}")
    print("client akan membaca raw Annex-B H.264; Ctrl+C untuk berhenti")
    try:
        while not receiver.finished.is_set():
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        receiver.stop()
    print(f"terkirim {receiver.bytes_sent / 1024:.0f} KB")
    if receiver.error:
        print("error:", receiver.error)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
