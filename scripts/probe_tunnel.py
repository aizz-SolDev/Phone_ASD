"""Probe the scrcpy tunnel step by step (debugging aid).

Prerequisites (set up by the caller)::

    adb forward tcp:27183 localabstract:scrcpy
    adb forward tcp:27184 localabstract:scrcpy
    adb shell CLASSPATH=/data/local/tmp/soldev-scrcpy-server.jar app_process / \
        com.genymobile.scrcpy.Server <version> tunnel_forward=true audio=false ...

Then::

    python scripts\\probe_tunnel.py [video_port]

Distinguishes the three failure modes:

* EOF          -> adb closed the connection, the server is not listening yet
* TIMEOUT      -> the server accepted but sent nothing
* data         -> the handshake works and packets flow
"""

from __future__ import annotations

import socket
import struct
import sys
import time

VIDEO_PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 27183
CONTROL_PORT = VIDEO_PORT + 1


def step(label: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {label}", flush=True)


def read_exact(sock: socket.socket, size: int, label: str, timeout: float = 5.0) -> bytes:
    sock.settimeout(timeout)
    data = b""
    while len(data) < size:
        try:
            chunk = sock.recv(size - len(data))
        except socket.timeout:
            step(f"  {label}: TIMEOUT {timeout:.0f}s (server menerima tapi diam)")
            raise SystemExit(3)
        if not chunk:
            step(f"  {label}: EOF (adb menutup koneksi -> server belum listen)")
            raise SystemExit(2)
        data += chunk
    return data


def main() -> int:
    step(f"connect 127.0.0.1:{VIDEO_PORT}")
    sock = socket.create_connection(("127.0.0.1", VIDEO_PORT), 3)
    step("  connected (TCP)")
    # The server accepts video, then control, and only sends the device name
    # afterwards: both sockets must be open before reading anything.
    control = socket.create_connection(("127.0.0.1", CONTROL_PORT), 3)
    step(f"  control {CONTROL_PORT} connected (wajib sebelum membaca metadata)")

    step(f"  dummy byte: 0x{read_exact(sock, 1, 'dummy byte').hex()}")

    name = read_exact(sock, 64, "device name")
    step(f"  device name: {name.split(b'\0', 1)[0].decode('utf-8', 'replace')!r}")

    header = read_exact(sock, 12, "stream header")
    step(f"  stream header RAW: {header.hex(' ')}")
    codec = header[0:4].decode("ascii", "replace").strip("\0 ")
    width, height = struct.unpack(">II", header[4:12])
    step(f"  (parse 12B) codec={codec} {width}x{height}")

    raw = read_exact(sock, 64, "dump 64 byte berikutnya", timeout=8.0)
    step(f"  dump: {raw.hex(' ')}")
    for offset in (4, 8, 12, 16, 20):
        pts = int.from_bytes(raw[offset : offset + 8], "big")
        size = int.from_bytes(raw[offset + 8 : offset + 12], "big")
        step(
            f"  coba framing di offset {offset}: pts_flags=0x{pts:016x} "
            f"keyframe={bool(pts >> 62 & 1)} config={bool(pts >> 63 & 1)} size={size}"
        )

    for index in range(1, 6):
        packet_header = read_exact(sock, 12, f"packet {index} header", timeout=8.0)
        raw = int.from_bytes(packet_header[0:8], "big")
        size = int.from_bytes(packet_header[8:12], "big")
        payload = read_exact(sock, size, f"packet {index} payload", timeout=8.0) if size else b""
        step(
            f"  packet {index}: {size} B  keyframe={bool(raw >> 62 & 1)} "
            f"config={bool(raw >> 63 & 1)}"
        )

    step("SELESAI: handshake + paket OK")
    sock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
