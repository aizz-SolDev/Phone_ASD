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
# Stream metadata as written by Streamer.writeVideoHeader() +
# Streamer.writeSessionMeta():  codec id (4 B) then session meta
# flags (4 B) + width (4 B) + height (4 B).
STREAM_CODEC_SIZE = 4
STREAM_SESSION_SIZE = 12
STREAM_META_SIZE = STREAM_CODEC_SIZE + STREAM_SESSION_SIZE
PACKET_HEADER_LEN = 12

# Frame-header flags, straight from Streamer.PACKET_FLAG_*. Note that scrcpy
# shifted these by one bit (the old CONFIG bit 63 is now SESSION), so a client
# written for scrcpy <= 3.x misreads every packet.
FLAG_SESSION = 1 << 63
FLAG_CONFIG = 1 << 62
FLAG_KEY_FRAME = 1 << 61
PTS_MASK = (1 << 61) - 1
PTS_SIGN = 1 << 60

# A codec id of 0 (stream disabled) or 1 (configuration error) replaces the
# 4-byte codec id when the device refuses to stream (Streamer.writeDisableStream).
CODEC_DISABLED = 0
CODEC_CONFIGURATION_ERROR = 1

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
# Bound on the handshake only. Streaming reads have no timeout so a slow device
# never breaks; the handshake must not be able to hang forever.
HANDSHAKE_TIMEOUT = 8.0

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ScrcpyError(RuntimeError):
    """Raised when the scrcpy server cannot be started or spoke garbage."""


class ServerNotReady(ScrcpyError):
    """The tunnel accepted the TCP connection but nothing was listening yet.

    ``adb forward`` accepts the client connection eagerly, so while the
    on-device server is still booting (JVM + dex2oat + option parsing) the TCP
    connect succeeds and is then closed. That failure is safe to retry because
    the server never accepted on its socket.
    """


def server_version() -> str:
    """Version string of the bundled server jar (required by app_process)."""
    if VERSION_FILE.is_file():
        text = VERSION_FILE.read_text(encoding="ascii", errors="replace").strip()
        if text:
            return text
    return "5.0.1"


def jar_available() -> bool:
    return SERVER_JAR.is_file()


def logcat_tail(serial: str, lines: int = 150) -> str:
    """Recent device log lines for scrcpy.

    The server calls ``Ln.disableSystemStreams()``, so its output goes to
    logcat instead of stdout - this is the only place its errors appear.
    """
    try:
        output = adb.run(
            ["logcat", "-d", "-t", str(lines), "-s", "scrcpy:*", "AndroidRuntime:*"],
            serial=serial,
            timeout=25,
            check=False,
        )
    except adb.AdbError:
        return ""
    return output.strip()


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
    """Decode the signed PTS from a raw header value (61-bit now)."""
    pts = raw & PTS_MASK
    if pts & PTS_SIGN:
        pts -= 1 << 61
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
        self.session_flags: int = 0
        self.client_resized: bool = False
        self.started_at: float = 0.0
        self.frames: int = 0
        self._lock = threading.Lock()
        self._reader_stop = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self.device_messages: int = 0
        self.dummy_received = False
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

    def connect(self, timeout: float = 25.0) -> None:
        """Open every enabled socket, then read the video handshake.

        Order matters twice over:

        * ``DesktopConnection.open()`` accepts video, then audio, then control
          on the *same* socket, and only sends the dummy byte + device name
          once **all** accepts are done. So every enabled socket must be
          connected before we read anything, otherwise the client waits for
          metadata the server has not sent yet and both sides deadlock;
        * they are still opened in video -> audio -> control order, because
          that is the order the server accepts them in.
        """
        self.dummy_received = False
        deadline = time.time() + timeout
        while True:
            try:
                self._open_sockets()
                self._read_video_handshake()
                break
            except ServerNotReady as exc:
                self._close_sockets()
                if self.dummy_received:
                    raise ScrcpyError(
                        f"koneksi terputus setelah handshake dimulai: {exc}"
                    ) from exc
                self._ensure_alive()
                if time.time() >= deadline:
                    raise ScrcpyError(
                        "scrcpy-server tidak menerima koneksi dalam "
                        f"{timeout:.0f} s. Log device:\n{logcat_tail(self.serial)}"
                    ) from exc
                time.sleep(0.2)

        # Streaming reads must be allowed to block indefinitely; only the
        # handshake should ever time out.
        for sock in (self.video_sock, self.control_sock):
            if sock is not None:
                sock.settimeout(None)

    def _open_sockets(self) -> None:
        """Dial video, then control - without reading anything yet."""
        if self.enable_video and self.video_sock is None:
            self.video_sock = self._dial(self.video_port)
        if self.enable_control and self.control_sock is None:
            self.control_sock = self._dial(self.control_port)

    def _dial(self, port: int) -> socket.socket:
        sock = socket.create_connection(("127.0.0.1", port), 2.0)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        # A bounded timeout here is what makes a hang impossible: a blocking
        # read without one would wait forever if the server stays silent.
        sock.settimeout(HANDSHAKE_TIMEOUT)
        return sock

    def _close_sockets(self) -> None:
        for attribute in ("video_sock", "control_sock"):
            sock = getattr(self, attribute)
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
                setattr(self, attribute, None)

    def _read_video_handshake(self) -> None:
        """Read dummy byte + 64-byte device name + 12-byte stream header."""
        sock = self.video_sock
        if sock is None:
            return
        try:
            # The server's dummy byte arrives first on the very first socket.
            recv_exact(sock, DUMMY_BYTE_SIZE)
        except TimeoutError as exc:
            raise ScrcpyError(
                "server menerima koneksi tapi tidak mengirim dummy byte dalam "
                f"{HANDSHAKE_TIMEOUT:.0f} s"
            ) from exc
        except ScrcpyError as exc:
            # Nothing received at all: the server had not opened its socket.
            raise ServerNotReady(str(exc)) from exc
        self.dummy_received = True

        self.device_name = (
            recv_exact(sock, DEVICE_NAME_LEN).split(b"\0", 1)[0].decode("utf-8", "replace")
        )

        # Stream metadata: codec id + session meta (flags, width, height).
        meta = recv_exact(sock, STREAM_META_SIZE)
        codec_raw = meta[0:STREAM_CODEC_SIZE]
        codec_value = int.from_bytes(codec_raw, "big")
        if codec_value in (CODEC_DISABLED, CODEC_CONFIGURATION_ERROR):
            detail = "stream dinonaktifkan device" if codec_value == CODEC_DISABLED else "configuration error di device"
            raise ScrcpyError(f"device menolak streaming ({detail})")
        self.codec_id = codec_raw.decode("ascii", "replace").strip("\0 ")
        flags = int.from_bytes(meta[4:8], "big")
        self.width = int.from_bytes(meta[8:12], "big")
        self.height = int.from_bytes(meta[12:16], "big")
        self.session_flags = flags
        self.client_resized = bool(flags & 1)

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

    def read_packet(self) -> tuple[bool, bool, bool, int, bytes]:
        """Read one framed packet.

        Returns ``(is_session, is_config, is_keyframe, pts, payload)``. A packet
        with ``is_session`` set announces a new stream session - it carries no
        video data and must not be fed to the decoder.
        """
        if self.video_sock is None:
            raise ScrcpyError("video socket belum terhubung")
        header = recv_exact(self.video_sock, PACKET_HEADER_LEN)
        raw = int.from_bytes(header[0:8], "big")
        size = int.from_bytes(header[8:12], "big")
        payload = recv_exact(self.video_sock, size) if size else b""
        return (
            bool(raw & FLAG_SESSION),
            bool(raw & FLAG_CONFIG),
            bool(raw & FLAG_KEY_FRAME),
            packet_pts(raw),
            payload,
        )

    def iter_frames(self):
        """Yield (is_session, is_config, is_keyframe, pts, payload) forever."""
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


