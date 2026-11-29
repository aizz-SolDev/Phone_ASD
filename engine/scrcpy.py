"""Drive the scrcpy *server* directly and consume its video stream.

Protocol (scrcpy >= 2.0, see ``doc/develop.md``):

* the jar is pushed to ``/data/local/tmp`` and started via ``app_process`` with
  the server version as first positional argument;
* ``tunnel_forward=true`` makes the server listen on a single
  ``localabstract:scrcpy`` socket; the video, audio and control sockets are
  accepted on it *in that order*, reached via ``adb forward tcp:<port>``;
* the server writes one dummy byte on the first accepted socket, so it must be
  consumed before the 64-byte device name;
* the video socket sends the 64-byte device name, a 12-byte stream header
  (codec id + width + height), then frames of
  ``[uint64 pts|flags][uint32 size][payload]`` where bit 63 = codec config
  packet and bit 62 = key frame.
"""

from __future__ import annotations

import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

from . import adb, control

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "vendor"
SERVER_JAR = VENDOR / "scrcpy" / "scrcpy-server"
VERSION_FILE = VENDOR / "scrcpy" / "version.txt"

DEVICE_NAME_LEN = 64
STREAM_HEADER_LEN = 12
PACKET_HEADER_LEN = 12

FLAG_CONFIG = 1 << 63
FLAG_KEY_FRAME = 1 << 62
PTS_MASK = (1 << 62) - 1
PTS_SIGN = 1 << 61

DEVICE_JAR = "/data/local/tmp/soldev-scrcpy-server.jar"
# DesktopConnection opens ONE LocalServerSocket named "scrcpy" (when no scid is
# set) and accepts the video, then audio, then control socket on it. All three
# purposes therefore share the same abstract socket name; distinct local TCP
# ports stay distinct because each `adb forward` opens its own connection.
SOCKET_NAME = "localabstract:scrcpy"
SOCKET_VIDEO = SOCKET_NAME
SOCKET_AUDIO = SOCKET_NAME
SOCKET_CONTROL = SOCKET_NAME
# The server writes one dummy byte on the first accepted socket (see
# DesktopConnection.open / sendDummyByte) so the client can detect a failed
# tunnel. It must be consumed before the 64-byte device name.
DUMMY_BYTE_SIZE = 1

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ScrcpyError(RuntimeError):
    """Raised when the scrcpy server cannot be started or spoke garbage."""


def server_version() -> str:
    """Version string of the bundled server jar (required by app_process)."""
    if VERSION_FILE.is_file():
        text = VERSION_FILE.read_text(encoding="ascii", errors="replace").strip()
        if text:
            return text
    return "5.0.1"


def jar_available() -> bool:
    return SERVER_JAR.is_file()


def recv_exact(sock: socket.socket, size: int) -> bytes:
    """Read exactly ``size`` bytes or raise."""
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ScrcpyError("koneksi ke device ditutup")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def packet_pts(raw: int) -> int:
    """Decode the signed 62-bit PTS from a raw header value."""
    pts = raw & PTS_MASK
    if pts & PTS_SIGN:
        pts -= 1 << 62
    return pts


class ScrcpyServer:
    """Owns one mirroring session on a single Android device."""

    def __init__(
        self,
        serial: str,
        *,
        video_port: int = 27183,
        control_port: int = 27184,
        max_size: int = 1280,
        max_fps: int = 60,
        bit_rate: int = 8_000_000,
        codec: str = "h264",
        stay_awake: bool = True,
        video: bool = True,
        control: bool = True,
        external: bool = False,
        log_path: Path | None = None,
    ) -> None:
        self.serial = serial
        self.video_port = video_port
        self.control_port = control_port
        self.max_size = max_size
        self.max_fps = max_fps
        self.bit_rate = bit_rate
        self.codec = codec
        self.stay_awake = stay_awake
        self.enable_video = video
        self.enable_control = control
        # external=True: sockets already exist (mock device / manual tunnel),
        # so no adb push, forward or on-device process is started.
        self.external = external
        self.log_path = log_path or (ROOT / "soldev-scrcpy.log")
        self.process: subprocess.Popen | None = None
        self.video_sock: socket.socket | None = None
        self.control_sock: socket.socket | None = None
        self.device_name: str = ""
        self.codec_id: str = ""
        self.width: int = 0
        self.height: int = 0
        self.started_at: float = 0.0
        self.frames: int = 0
        self._lock = threading.Lock()
        self._reader_stop = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self.device_messages: int = 0
        self.last_control_error: str | None = None
        self._log_handle = None

    # -- server lifecycle ---------------------------------------------------

    def _server_args(self) -> list[str]:
        options = {
            "tunnel_forward": "true",
            "audio": "false",
            "video": "true" if self.enable_video else "false",
            "control": "true" if self.enable_control else "false",
            "cleanup": "false",
            "video_codec": self.codec,
            "video_bit_rate": str(self.bit_rate),
            "max_size": str(self.max_size),
            "max_fps": str(self.max_fps),
            "stay_awake": "true" if self.stay_awake else "false",
            "power_on": "true",
            "log_level": "info",
        }
        return [
            "app_process",
            "/",
            "com.genymobile.scrcpy.Server",
            server_version(),
            *[f"{key}={value}" for key, value in options.items()],
        ]

    def push_server(self) -> None:
        if not jar_available():
            raise ScrcpyError(
                "scrcpy-server tidak ada di vendor/scrcpy. Jalankan setup-vendor.ps1."
            )
        adb.push(self.serial, SERVER_JAR, DEVICE_JAR)

    def start(self) -> None:
        """Push the jar, open the forwards and launch the on-device server."""
        if self.external:
            self.started_at = time.time()
            return
        self.push_server()
        if self.enable_video:
            adb.forward_remove(self.serial, self.video_port)
            adb.forward(self.serial, self.video_port, SOCKET_VIDEO)
        if self.enable_control:
            adb.forward_remove(self.serial, self.control_port)
            adb.forward(self.serial, self.control_port, SOCKET_CONTROL)

        command = [
            adb.adb_path(),
            "-s",
            self.serial,
            "shell",
            f"CLASSPATH={DEVICE_JAR}",
            *self._server_args(),
        ]
        self._log_handle = open(self.log_path, "wb")
        self.process = subprocess.Popen(
            command,
            stdout=self._log_handle,
            stderr=subprocess.STDOUT,
            creationflags=_NO_WINDOW,
        )
        self.started_at = time.time()

    def server_log(self, tail: int = 4000) -> str:
        if not self.log_path.is_file():
            return ""
        try:
            data = self.log_path.read_bytes()[-tail:]
        except OSError:
            return ""
        return data.decode("utf-8", "replace")

    def _ensure_alive(self) -> None:
        if self.process is not None and self.process.poll() is not None:
            raise ScrcpyError(
                "scrcpy server berhenti. Log:\n" + self.server_log().strip()
            )

    # -- video stream -------------------------------------------------------

    def connect(self, timeout: float = 12.0) -> None:
        """Connect the video/control sockets and read the stream header."""
        last_error: Exception | None = None
        if self.enable_video:
            deadline = time.time() + timeout
            sock = None
            while time.time() < deadline:
                try:
                    sock = socket.create_connection(("127.0.0.1", self.video_port), 2.0)
                    break
                except OSError as exc:
                    last_error = exc
                    self._ensure_alive()
                    time.sleep(0.25)
            if sock is None:
                raise ScrcpyError(f"gagal konek video socket: {last_error}")
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            # create_connection() leaves the connect timeout on the socket;
            # clear it so idle periods never raise socket.timeout.
            sock.settimeout(None)
            self.video_sock = sock
            # The server's dummy byte arrives first on the very first socket.
            recv_exact(sock, DUMMY_BYTE_SIZE)
            self.device_name = (
                recv_exact(sock, DEVICE_NAME_LEN).split(b"\0", 1)[0].decode("utf-8", "replace")
            )
            header = recv_exact(sock, STREAM_HEADER_LEN)
            self.codec_id = header[0:4].decode("ascii", "replace").strip("\0 ")
            self.width, self.height = struct.unpack(">II", header[4:12])

        if self.enable_control:
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    self.control_sock = socket.create_connection(
                        ("127.0.0.1", self.control_port), 2.0
                    )
                    self.control_sock.settimeout(None)
                    break
                except OSError as exc:
                    last_error = exc
                    time.sleep(0.25)

    def send_control(self, payload: bytes) -> None:
        """Write raw control bytes to the device over the control socket."""
        if not payload:
            return
        with self._lock:
            sock = self.control_sock
            if sock is None:
                raise ScrcpyError("control socket belum terhubung")
            sock.sendall(payload)

    def start_control_reader(self, on_message=None) -> None:
        """Drain ``DeviceMessage`` frames so the device never blocks on write.

        The control socket is bidirectional: the device pushes clipboard
        updates through it. With nobody reading, the server's writer thread
        eventually blocks and input injection stops working.
        """
        if self.control_sock is None or self._reader_thread is not None:
            return
        self._reader_stop.clear()

        def pump() -> None:
            reader = control.DeviceMessageReader(self.control_sock)
            while not self._reader_stop.is_set():
                try:
                    message = reader.read()
                except OSError as exc:
                    # Socket closed by stop(), or a transient socket error:
                    # never let the pump die silently, otherwise clipboard
                    # updates and input acknowledgement stop working.
                    if self._reader_stop.is_set():
                        break
                    self.last_control_error = str(exc)
                    time.sleep(0.1)
                    continue
                if message is None:
                    break
                self.device_messages += 1
                if on_message is not None:
                    try:
                        on_message(message)
                    except Exception:  # noqa: BLE001 - never kill the pump
                        pass

        self._reader_thread = threading.Thread(
            target=pump, name="soldev-control", daemon=True
        )
        self._reader_thread.start()

    def read_packet(self) -> tuple[bool, bool, int, bytes]:
        """Read one framed packet: (is_config, is_keyframe, pts, payload)."""
        if self.video_sock is None:
            raise ScrcpyError("video socket belum terhubung")
        header = recv_exact(self.video_sock, PACKET_HEADER_LEN)
        raw = int.from_bytes(header[0:8], "big")
        size = int.from_bytes(header[8:12], "big")
        payload = recv_exact(self.video_sock, size) if size else b""
        return (
            bool(raw & FLAG_CONFIG),
            bool(raw & FLAG_KEY_FRAME),
            packet_pts(raw),
            payload,
        )

    def iter_frames(self):
        """Yield (is_config, is_keyframe, pts, payload) until the stream ends."""
        while True:
            yield self.read_packet()

    def stop(self) -> None:
        """Tear down sockets, forwards and the on-device server process."""
        self._reader_stop.set()
        reader_thread, self._reader_thread = self._reader_thread, None
        if reader_thread is not None and reader_thread.is_alive():
            reader_thread.join(timeout=2)
        for sock in (self.video_sock, self.control_sock):
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
        self.video_sock = None
        self.control_sock = None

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

        if self.external:
            return
        try:
            if self.enable_video:
                adb.forward_remove(self.serial, self.video_port)
            if self.enable_control:
                adb.forward_remove(self.serial, self.control_port)
        except Exception:  # noqa: BLE001 - cleanup must never raise
            pass


