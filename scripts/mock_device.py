"""A fake scrcpy server so the client can be tested without a phone.

It reproduces everything our client depends on:

* two TCP ports standing in for
  ``adb forward tcp:<port> localabstract:scrcpy`` (the real server accepts
  video, then audio, then control on one shared abstract socket);
* the first accepted socket receives: 1 dummy byte, the 64-byte device name,
  the 12-byte stream header, then framed H.264 packets;
* the second accepted socket is the control socket: incoming messages are
  decoded with :mod:`engine.control`, and a clipboard ``DeviceMessage`` is
  pushed back so the client's reader thread has real work to do.

Usage::

    python scripts\\mock_device.py
    python tests\\test_pipeline_mock.py
"""

from __future__ import annotations

import argparse
import io
import socket
import struct
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import av
import numpy as np

from engine import control

DEVICE_NAME = "Mock Pixel"
WIDTH = 720
HEIGHT = 1280
FPS = 30

FLAG_SESSION = 1 << 63
FLAG_CONFIG = 1 << 62
FLAG_KEY_FRAME = 1 << 61
PTS_MASK = (1 << 61) - 1


class PacketBuffer(io.RawIOBase):
    """Collects the bytes the raw H.264 muxer writes."""

    def __init__(self) -> None:
        super().__init__()
        self.chunks: list[bytes] = []

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:  # type: ignore[override]
        chunk = bytes(data)
        if chunk:
            self.chunks.append(chunk)
        return len(chunk)

    def drain(self) -> list[bytes]:
        chunks, self.chunks = self.chunks, []
        return chunks


def make_encoder(width: int, height: int, fps: int):
    """Raw H.264 encoder writing Annex-B access units into ``PacketBuffer``."""
    buffer = PacketBuffer()
    container = av.open(buffer, mode="w", format="h264")
    stream = container.add_stream("libx264", rate=fps)
    stream.width = width
    stream.height = height
    stream.pix_fmt = "yuv420p"
    stream.options = {"preset": "ultrafast", "tune": "zerolatency", "g": str(fps)}
    return container, stream, buffer


def synthetic_frame(width: int, height: int, index: int) -> av.VideoFrame:
    """A moving gradient, so the encoder really has to work."""
    array = np.empty((height, width, 3), dtype=np.uint8)
    array[:, :, 0] = (np.arange(width, dtype=np.int32) + index * 7) % 256
    array[:, :, 1] = (np.arange(height, dtype=np.int32)[:, None] + index * 3) % 256
    array[:, :, 2] = (index * 11) % 256
    return av.VideoFrame.from_ndarray(array, format="rgb24")


def frame_packet(
    payload: bytes, pts_us: int, keyframe: bool, config: bool = False
) -> bytes:
    """The 12-byte scrcpy frame header plus payload."""
    flags = pts_us & PTS_MASK
    if config:
        flags |= FLAG_CONFIG
    if keyframe:
        flags |= FLAG_KEY_FRAME
    return flags.to_bytes(8, "big") + len(payload).to_bytes(4, "big") + payload


def stream_meta(
    codec: str, width: int, height: int, client_resized: bool = False
) -> bytes:
    """Mirror of Streamer.writeVideoHeader() + writeSessionMeta().

    codec id (4 B) then session meta: flags (4 B) + width (4 B) + height (4 B).
    The flags field starts with PACKET_FLAG_SESSION >> 32 (0x80000000) and bit 0
    marks a client-side resize.
    """
    flags = FLAG_SESSION >> 32
    if client_resized:
        flags |= 1
    return (
        codec.encode("ascii")[:4].ljust(4, b"\0")
        + flags.to_bytes(4, "big")
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
    )


def device_name_field(name: str) -> bytes:
    return name.encode("utf-8")[:63].ljust(64, b"\0")


def listen(port: int) -> socket.socket:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", port))
    listener.listen(1)
    return listener


class MockScrcpyServer:
    """Stand-in for scrcpy-server, reachable over plain TCP."""

    def __init__(
        self,
        video_port: int = 27183,
        control_port: int = 27184,
        *,
        device_name: str = DEVICE_NAME,
        width: int = WIDTH,
        height: int = HEIGHT,
        fps: int = FPS,
        frames: int = 120,
        send_clipboard: bool = True,
        control_wait: float = 12.0,
    ) -> None:
        self.video_port = video_port
        self.control_port = control_port
        self.device_name = device_name
        self.width = width
        self.height = height
        self.fps = fps
        self.frames = frames
        self.send_clipboard = send_clipboard
        self.control_wait = control_wait

        self.received: list[dict] = []
        self.video_connected = threading.Event()
        self.control_connected = threading.Event()
        self.video_finished = threading.Event()
        self.error: str | None = None
        self.closed_by_client = False

        self._stop = threading.Event()
        self._listeners: list[socket.socket] = []
        self._threads: list[threading.Thread] = []

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> "MockScrcpyServer":
        video_listener = listen(self.video_port)
        control_listener = listen(self.control_port)
        self._listeners = [video_listener, control_listener]
        self.video_port = video_listener.getsockname()[1]
        self.control_port = control_listener.getsockname()[1]
        self._threads = [
            threading.Thread(
                target=self._video_loop,
                args=(video_listener,),
                name="mock-video",
                daemon=True,
            ),
            threading.Thread(
                target=self._control_loop,
                args=(control_listener,),
                name="mock-control",
                daemon=True,
            ),
        ]
        for thread in self._threads:
            thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        for listener in self._listeners:
            try:
                listener.close()
            except OSError:
                pass
        for thread in self._threads:
            thread.join(timeout=2)

    def __enter__(self) -> "MockScrcpyServer":
        return self.start()

    def __exit__(self, *exc_info) -> None:
        self.stop()

    def wait_for_messages(self, count: int, timeout: float = 5.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if len(self.received) >= count:
                return True
            time.sleep(0.02)
        return False

    # -- video socket ------------------------------------------------------
    def _video_loop(self, listener: socket.socket) -> None:
        try:
            conn, _ = listener.accept()
        except OSError:
            return
        with conn:
            self.video_connected.set()
            # Faithful to DesktopConnection.open(): the real server accepts
            # video, then audio, then control, and only THEN writes the dummy
            # byte and the device name. Waiting here reproduces that ordering,
            # so a client which reads before opening the control socket
            # deadlocks in this test exactly like it would on a real device.
            if not self.control_connected.wait(self.control_wait):
                self.error = (
                    "client tidak membuka control socket dalam "
                    f"{self.control_wait:.0f} s (deadlock ordering)"
                )
                self.video_finished.set()
                return

            conn.sendall(b"\x00")  # the dummy byte DesktopConnection writes
            conn.sendall(device_name_field(self.device_name))
            conn.sendall(stream_meta("h264", self.width, self.height))

            container, stream, buffer = make_encoder(self.width, self.height, self.fps)
            period = 1.0 / self.fps
            pts = 0
            try:
                for index in range(self.frames):
                    if self._stop.is_set():
                        break
                    frame = synthetic_frame(self.width, self.height, index)
                    for packet in stream.encode(frame):
                        container.mux(packet)
                    keyframe = index % self.fps == 0
                    pts = int(index / self.fps * 1_000_000)
                    for chunk in buffer.drain():
                        conn.sendall(frame_packet(chunk, pts, keyframe))
                    time.sleep(period)
                for packet in stream.encode(None):
                    container.mux(packet)
                for chunk in buffer.drain():
                    conn.sendall(frame_packet(chunk, pts, True))
            except OSError as exc:
                # A reset here means the client closed the socket first, which
                # is exactly what happens on teardown - not a mock failure.
                if isinstance(exc, ConnectionResetError) or self._stop.is_set():
                    self.closed_by_client = True
                else:
                    self.error = f"video: {exc}"
            finally:
                container.close()
                self.video_finished.set()

    # -- control socket ----------------------------------------------------
    def _control_loop(self, listener: socket.socket) -> None:
        try:
            conn, _ = listener.accept()
        except OSError:
            return
        with conn:
            self.control_connected.set()
            pending = b""
            sent_clipboard = False
            while not self._stop.is_set():
                try:
                    data = conn.recv(65536)
                except OSError:
                    break
                if not data:
                    break
                pending += data
                while pending:
                    try:
                        message, consumed = control.parse_message(pending)
                    except control.IncompleteMessage:
                        break
                    except ValueError as exc:
                        self.error = f"control: {exc}"
                        pending = b""
                        break
                    self.received.append(message)
                    pending = pending[consumed:]
                    if self.send_clipboard and not sent_clipboard:
                        # push a DeviceMessage so the client's reader has work
                        text = "mock clipboard".encode("utf-8")
                        conn.sendall(bytes([0]) + len(text).to_bytes(4, "big") + text)
                        sent_clipboard = True


def main() -> int:
    parser = argparse.ArgumentParser(description="Mock scrcpy device")
    parser.add_argument("--video-port", type=int, default=27183)
    parser.add_argument("--control-port", type=int, default=27184)
    parser.add_argument("--frames", type=int, default=300)
    parser.add_argument("--fps", type=int, default=FPS)
    args = parser.parse_args()

    server = MockScrcpyServer(
        args.video_port, args.control_port, frames=args.frames, fps=args.fps
    ).start()
    print(
        f"mock device siap: video tcp://127.0.0.1:{server.video_port} "
        f"control tcp://127.0.0.1:{server.control_port}"
    )
    print("Ctrl+C untuk berhenti")
    try:
        while not server.video_finished.is_set():
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()

    if server.received:
        print(f"menerima {len(server.received)} control message:")
        for message in server.received[:10]:
            print("  ", message)
    if server.error:
        print("error:", server.error)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


