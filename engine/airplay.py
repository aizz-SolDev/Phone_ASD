"""AirPlay mirroring receiver integration - the "iOS over Wi-Fi" route.

Why this route: Apple ships no API to mirror an iPhone to Windows. Every app
that does it (including the reference app) uses a reverse-engineered AirPlay
*receiver*, which any iPhone will happily mirror to. The known open
implementation is **uxplay** (GPL-3.0, needs GStreamer), which we drive as an
external process and therefore do not bundle or redistribute.

How the video gets into our pipeline: uxplay renders through GStreamer, so we
point its video sink at a TCP port (``tcpserversink``), connect to it and read
the raw H.264/HEVC elementary stream. That stream is self-delimiting, so it goes
straight into the same :class:`~engine.encoder.H264ToJpeg` used for Android - no
extra framing layer needed.

Honest status: the pipeline below is implemented and covered end to end by
``scripts/mock_airplay.py`` + ``tests/test_ios_pipeline.py``. Verifying it
against a real iPhone needs an iOS device plus a uxplay install, and the exact
GStreamer sink string can differ per uxplay build - hence
``SOLDEV_AIRPLAY_SINK`` to override it.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

from . import paths

DEFAULT_PORT = 7100
DEFAULT_NAME = "SolDev Mirror"
DEFAULT_TIMEOUT = 40.0
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
BINARY_CANDIDATES = ("uxplay.exe", "uxplay")


class AirplayError(RuntimeError):
    """Raised when the AirPlay receiver cannot be started or spoke garbage."""


def _sink_description(port: int) -> str:
    """GStreamer sink that hands us the elementary stream over TCP."""
    return os.environ.get(
        "SOLDEV_AIRPLAY_SINK",
        f"tcpserversink host=127.0.0.1 port={port} sync=false",
    )


def resolve_binary(explicit: str | Path | None = None) -> Path | None:
    """Locate uxplay: explicit path, SOLDEV_UXPLAY, PATH, then vendor/uxplay."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    override = os.environ.get("SOLDEV_UXPLAY")
    if override:
        candidates.append(Path(override))
    for name in BINARY_CANDIDATES:
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
            break
    vendor = paths.vendor_dir() / "uxplay"
    for name in BINARY_CANDIDATES:
        candidates.append(vendor / name)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def available() -> bool:
    return resolve_binary() is not None


def instructions() -> str:
    """What the user has to install for the Wi-Fi route."""
    return (
        "iOS lewat Wi-Fi butuh receiver AirPlay 'uxplay' (GPL-3.0) + GStreamer. "
        "Di Windows: install GStreamer + MSYS2, build/unduh uxplay, lalu set "
        "SOLDEV_UXPLAY ke path uxplay.exe. Setelah itu di iPhone: Control Center -> "
        "Screen Mirroring -> pilih 'SolDev Mirror'."
    )


class AirplayReceiver:
    """Drive uxplay and expose its H.264/HEVC stream as a socket."""

    def __init__(
        self,
        port: int = DEFAULT_PORT,
        name: str = DEFAULT_NAME,
        binary: str | Path | None = None,
        log_path: Path | None = None,
        external: bool = False,
    ) -> None:
        self.port = port
        self.name = name
        self.binary = resolve_binary(binary)
        # external=True: something else already serves the sink (the mock), so
        # no uxplay process is started. Keeps the pipeline testable without iOS.
        self.external = external
        self.log_path = log_path or (paths.app_dir() / "soldev-airplay.log")
        self.process: subprocess.Popen | None = None
        self.stream_sock: socket.socket | None = None
        self._log_handle = None

    # -- introspection ------------------------------------------------------
    def command(self) -> list[str]:
        if self.binary is None:
            raise AirplayError("uxplay tidak ditemukan. " + instructions())
        return [
            str(self.binary),
            "-n",
            self.name,
            # consume the stream ourselves instead of opening a player window
            "-vs",
            _sink_description(self.port),
        ]

    def server_log(self, tail: int = 4000) -> str:
        if not self.log_path.is_file():
            return ""
        try:
            data = self.log_path.read_bytes()[-tail:]
        except OSError:
            return ""
        return data.decode("utf-8", "replace")

    # -- lifecycle ----------------------------------------------------------
    def start(self) -> None:
        if self.external:
            return
        command = self.command()
        self._log_handle = open(self.log_path, "wb")
        self.process = subprocess.Popen(
            command,
            stdout=self._log_handle,
            stderr=subprocess.STDOUT,
            creationflags=_NO_WINDOW,
        )
        # uxplay needs a moment before its GStreamer sink listens.
        time.sleep(1.2)
        self._ensure_alive()

    def connect(self, timeout: float = DEFAULT_TIMEOUT) -> socket.socket:
        """Wait for uxplay's sink to listen, then connect to it.

        Nothing arrives until an iPhone actually mirrors to the receiver, so a
        connected-but-silent socket just means "no device yet".
        """
        deadline = time.time() + timeout
        last_error: Exception | None = None
        while time.time() < deadline:
            self._ensure_alive()
            try:
                sock = socket.create_connection(("127.0.0.1", self.port), 1.0)
            except OSError as exc:
                last_error = exc
                time.sleep(0.3)
                continue
            sock.settimeout(None)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self.stream_sock = sock
            return sock
        raise AirplayError(
            f"tidak bisa terhubung ke sink uxplay di port {self.port} ({last_error}). "
            "Log uxplay:\n" + self.server_log()
        )

    def read_chunks(self, chunk_size: int = 65536):
        """Yield raw elementary-stream chunks until the stream closes.

        The data is Annex-B and self-delimiting, so the decoder's parser can be
        fed arbitrary chunk boundaries.
        """
        sock = self.stream_sock
        if sock is None:
            raise AirplayError("stream belum terhubung")
        while True:
            try:
                chunk = sock.recv(chunk_size)
            except OSError:
                return
            if not chunk:
                return
            yield chunk

    def _ensure_alive(self) -> None:
        if self.process is not None and self.process.poll() is not None:
            raise AirplayError("uxplay berhenti. Log:\n" + self.server_log().strip())

    def stop(self) -> None:
        if self.stream_sock is not None:
            try:
                self.stream_sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.stream_sock.close()
            except OSError:
                pass
            self.stream_sock = None

        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover
                self.process.kill()
        self.process = None

        if self._log_handle is not None:
            try:
                self._log_handle.close()
            except OSError:
                pass
            self._log_handle = None
