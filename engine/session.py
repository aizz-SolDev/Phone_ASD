"""Mirroring session manager.

Wires adb, the scrcpy server and the H.264 -> JPEG encoder together and fans
JPEG frames out to WebSocket subscribers. Slow subscribers drop frames instead
of stalling the capture thread.
"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import asdict, dataclass

from . import adb, airplay, control, ios_native, scrcpy
from .encoder import H264ToJpeg, detect_codec

SUBSCRIBER_QUEUE_SIZE = 2
MAX_EVENTS = 200


@dataclass
class SessionConfig:
    """Everything the settings panel can change."""

    serial: str = ""
    max_size: int = 1280
    max_fps: int = 60
    bit_rate: int = 8_000_000
    codec: str = "h264"
    preview_width: int = 720
    quality: int = 70
    target_fps: int = 60
    stay_awake: bool = True
    use_control_socket: bool = True
    #: "android" (scrcpy) | "airplay" (iOS 17-26) | "ios" (iOS 27+ via pymobiledevice3)
    source: str = "android"
    airplay_port: int = airplay.DEFAULT_PORT
    airplay_name: str = airplay.DEFAULT_NAME
    ios_port: int = ios_native.DEFAULT_PORT
    #: iPhone audio over this route needs macOS (AAC-ELD via AudioToolbox), so
    #: it is off by default; the viewer still shows video either way.
    ios_audio: bool = False
    #: True when another process already serves the AirPlay sink (mock/manual)
    external_source: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


class MirrorSession:
    """One active mirroring session (a single device at a time)."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.server: scrcpy.ScrcpyServer | None = None
        self.airplay: airplay.AirplayReceiver | None = None
        self.ios_viewer: ios_native.NativeIosViewer | None = None
        self.viewer_url = ""
        self.encoder: H264ToJpeg | None = None
        self.config = SessionConfig()
        self.state = "idle"  # idle | starting | running | error
        self.error: str | None = None
        self.device_name = ""
        self.device_size = (0, 0)
        self.latest_jpeg: bytes | None = None
        self.started_at = 0.0
        self.events: list[dict] = []
        self.control_events = 0
        self.clipboard = ""
        self.mock_endpoints: tuple[int, int] | None = None
        self._subscribers: set[queue.Queue] = set()

    # -- dev mode ----------------------------------------------------------
    def enable_mock(self, video_port: int, control_port: int) -> None:
        """Mirror the fake device from ``scripts/mock_device.py`` instead of adb.

        Used by ``python run.py --mock`` so the whole UI can be exercised with
        no phone attached.
        """
        self.mock_endpoints = (video_port, control_port)

    def disable_mock(self) -> None:
        self.mock_endpoints = None

    # -- logging -----------------------------------------------------------
    def log(self, message: str, level: str = "info") -> None:
        entry = {"ts": round(time.time(), 3), "level": level, "message": message}
        with self._lock:
            self.events.append(entry)
            del self.events[:-MAX_EVENTS]
        print(f"[soldev:{level}] {message}", flush=True)

    # -- frame subscribers -------------------------------------------------
    def subscribe(self) -> queue.Queue:
        channel: queue.Queue = queue.Queue(maxsize=SUBSCRIBER_QUEUE_SIZE)
        with self._lock:
            self._subscribers.add(channel)
            if self.latest_jpeg:
                try:
                    channel.put_nowait(self.latest_jpeg)
                except queue.Full:
                    pass
        return channel

    def unsubscribe(self, channel: queue.Queue) -> None:
        with self._lock:
            self._subscribers.discard(channel)

    def _publish(self, jpeg: bytes) -> None:
        with self._lock:
            channels = list(self._subscribers)
        for channel in channels:
            try:
                channel.put_nowait(jpeg)
            except queue.Full:
                try:
                    channel.get_nowait()
                    channel.put_nowait(jpeg)
                except (queue.Empty, queue.Full):
                    pass

    # -- lifecycle ---------------------------------------------------------
    def start(self, config: SessionConfig) -> dict:
        with self._lock:
            if self.state in ("starting", "running"):
                raise RuntimeError("sesi mirroring sudah berjalan")
            endpoint = self.mock_endpoints
            if config.source == "airplay":
                # iOS over Wi-Fi needs no adb device; only the receiver.
                if not config.external_source and not airplay.available():
                    raise ValueError(
                        "uxplay tidak ditemukan. " + airplay.instructions()
                    )
            elif config.source == "ios":
                # iOS 27+ over USB/Wi-Fi needs pymobiledevice3.
                if not ios_native.cli_available():
                    raise ValueError(
                        "pymobiledevice3 tidak terpasang (GPL-3.0). Jalankan: "
                        "python -m pip install pymobiledevice3"
                    )
            else:
                if not config.serial:
                    raise ValueError("device belum dipilih")
                if endpoint is None:
                    device = adb.get_device(config.serial)
                    if device is None or not device.online:
                        raise ValueError(f"device {config.serial} tidak online")

            self.config = config
            self.error = None
            self.state = "starting"
            self.latest_jpeg = None
            self.device_size = (0, 0)
            self.encoder = H264ToJpeg(
                config.preview_width, config.quality, config.target_fps
            )
            if config.source == "airplay":
                self.server = None
                self.ios_viewer = None
                self.airplay = airplay.AirplayReceiver(
                    port=config.airplay_port,
                    name=config.airplay_name,
                    external=config.external_source,
                )
            elif config.source == "ios":
                self.airplay = None
                self.server = None
                self.ios_viewer = ios_native.NativeIosViewer(
                    http_port=config.ios_port, audio=config.ios_audio
                )
            else:
                self.airplay = None
                self.ios_viewer = None
                self.server = scrcpy.ScrcpyServer(
                    config.serial,
                    video_port=endpoint[0] if endpoint else 27183,
                    control_port=endpoint[1] if endpoint else 27184,
                    max_size=config.max_size,
                    max_fps=config.max_fps,
                    bit_rate=config.bit_rate,
                    codec=config.codec,
                    stay_awake=config.stay_awake,
                    external=endpoint is not None,
                )
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="soldev-stream", daemon=True
            )
            self._thread.start()
        return self.status()

    def stop(self) -> dict:
        self._stop.set()
        self._teardown()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=4)
        self._thread = None
        with self._lock:
            if self.state != "error":
                self.state = "idle"
        self.started_at = 0.0
        self.log("sesi dihentikan")
        return self.status()

    def _teardown(self) -> None:
        server, self.server = self.server, None
        receiver, self.airplay = self.airplay, None
        viewer, self.ios_viewer = self.ios_viewer, None
        self.viewer_url = ""
        for label, closer in (
            ("scrcpy", server),
            ("airplay", receiver),
            ("ios", viewer),
        ):
            if closer is None:
                continue
            try:
                closer.stop()
            except Exception as exc:  # noqa: BLE001
                self.log(f"teardown {label}: {exc}", "warn")

    def _run(self) -> None:
        try:
            if self.config.source == "airplay":
                self._run_airplay()
            elif self.config.source == "ios":
                self._run_ios_native()
            else:
                self._run_android()
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI
            if not self._stop.is_set():
                self.error = str(exc)
                with self._lock:
                    self.state = "error"
                self.log(str(exc), "error")
                if self.config.source != "airplay" and self.config.serial:
                    device_log = scrcpy.logcat_tail(self.config.serial)
                    if device_log:
                        self.log("logcat device: " + device_log[-800:], "error")
            return
        finally:
            self._teardown()
            if not self._stop.is_set():
                with self._lock:
                    self.state = "idle"

    def _run_android(self) -> None:
        server, encoder = self.server, self.encoder
        if server is None or encoder is None:
            return
        self.log(
            f"push scrcpy-server v{scrcpy.server_version()} -> {self.config.serial}"
        )
        server.start()
        server.connect()
        server.start_control_reader(self._on_device_message)
        self.device_name = server.device_name or self.config.serial
        self.device_size = (server.width, server.height)
        with self._lock:
            self.state = "running"
        self.started_at = time.time()
        self.log(f"stream {server.width}x{server.height} codec={server.codec_id}")
        if server.control_sock is not None:
            self.log("control socket aktif (input latensi rendah)")
        else:
            self.log("control socket tidak tersedia -> pakai adb shell input", "warn")
        while not self._stop.is_set():
            is_session, _config, keyframe, _pts, payload = server.read_packet()
            if is_session:
                # A new stream session (rotation, encoder restart): no video
                # data in this packet, so just drop the decoder state.
                encoder.drop_codec()
                continue
            if not payload:
                continue
            jpeg = encoder.feed(payload, keyframe)
            if jpeg is not None:
                self.latest_jpeg = jpeg
                self.device_size = encoder.last_dimensions or self.device_size
                self._publish(jpeg)

    def _run_airplay(self) -> None:
        """iOS over Wi-Fi: consume uxplay's raw elementary stream."""
        receiver, encoder = self.airplay, self.encoder
        if receiver is None or encoder is None:
            return
        self.log(f"start AirPlay receiver '{receiver.name}' port {receiver.port}")
        receiver.start()
        receiver.connect()
        self.device_name = receiver.name
        with self._lock:
            self.state = "running"
        self.started_at = time.time()
        self.log(
            f"receiver siap - di iPhone: Control Center -> Screen Mirroring -> {receiver.name}"
        )

        pending = b""
        detected: str | None = None
        for chunk in receiver.read_chunks():
            if self._stop.is_set():
                break
            if detected is None:
                # AirPlay carries H.264 or HEVC depending on the device, so the
                # codec is decided from the first NAL unit.
                pending += chunk
                detected = detect_codec(pending)
                if detected is None and len(pending) < 64 * 1024:
                    continue
                detected = detected or "h264"
                encoder.codec_name = detected
                encoder.drop_codec()
                self.log(f"codec terdeteksi: {detected}")
                chunk, pending = pending, b""
            jpeg = encoder.feed(chunk)
            if jpeg is not None:
                self.latest_jpeg = jpeg
                self.device_size = encoder.last_dimensions or self.device_size
                self._publish(jpeg)

    def _run_ios_native(self) -> None:
        """iOS 27+ over USB/Wi-Fi: own pymobiledevice3's viewer process.

        That viewer already implements Apple's RemoteXPC tunnel, the RTP/HEVC
        depacketizer and the HID injector, and is tested against real devices -
        so the UI embeds it instead of us reimplementing it blind. This thread
        only manages the process and reports readiness.
        """
        viewer = self.ios_viewer
        if viewer is None:
            return
        self.log("menyiapkan jalur iOS 27+ (pymobiledevice3 display serve-web)")
        self.viewer_url = viewer.start()
        self.device_name = "iPhone (pymobiledevice3)"
        with self._lock:
            self.state = "running"
        self.started_at = time.time()
        self.log(f"viewer iOS siap: {self.viewer_url}")
        while not self._stop.is_set():
            time.sleep(0.5)
            if viewer.process is not None and viewer.process.poll() is not None:
                raise ios_native.NativeIosError(
                    "viewer iOS berhenti. Log:\n" + viewer.log_tail().strip()
                )

    # -- input -------------------------------------------------------------
    def command(self, action: str, payload: dict | None = None) -> str:
        """Send an input action.

        Prefers the low-latency scrcpy control socket, and falls back to
        ``adb shell input`` when the control socket is not available (for
        example before a session is running).
        """
        payload = payload or {}
        if self.config.source == "airplay":
            raise ValueError(
                "iOS lewat AirPlay hanya mengirim video: tidak ada kanal input. "
                "Untuk kontrol penuh, pakai sumber 'iOS (iOS 27+)' atau Android."
            )
        if self.config.source == "ios":
            raise ValueError(
                "Jalur iOS 27+ memakai viewer pymobiledevice3: input ditangani di "
                "dalam viewer (klik/ketik di preview), bukan lewat gesture bar."
            )
        if not self.config.serial:
            raise ValueError("belum ada device aktif")
        server = self.server
        if (
            self.config.use_control_socket
            and server is not None
            and server.control_sock is not None
        ):
            try:
                batch = self._control_messages(action, payload)
            except ValueError:
                batch = None
            if batch:
                server.send_control(batch)
                self.control_events += 1
                return f"control:{action} ({len(batch)} B)"
        return self._adb_input(action, payload)

    def _control_messages(self, action: str, payload: dict) -> bytes:
        """Raw scrcpy control bytes for one action.

        Touch events are generated in device pixels; pointer coordinates from
        the UI are normalised (0..1) and scaled here.
        """
        width, height = self.device_size
        width, height = width or 1080, height or 1920

        def point(nx: float, ny: float) -> tuple[int, int]:
            return int(float(nx) * width), int(float(ny) * height)

        def touch_down(x: int, y: int) -> bytes:
            return control.inject_touch(control.ACTION_DOWN, x, y, width, height)

        def touch_up(x: int, y: int) -> bytes:
            return control.inject_touch(
                control.ACTION_UP, x, y, width, height, pressure=0.0, buttons=0
            )

        def tap(x: int, y: int) -> bytes:
            return touch_down(x, y) + touch_up(x, y)

        def swipe(x1: int, y1: int, x2: int, y2: int, ms: int = 180) -> bytes:
            steps = max(min(int(ms / 10), 24), 4)
            parts = [touch_down(x1, y1)]
            for index in range(1, steps):
                ratio = index / steps
                parts.append(
                    control.inject_touch(
                        control.ACTION_MOVE,
                        int(x1 + (x2 - x1) * ratio),
                        int(y1 + (y2 - y1) * ratio),
                        width,
                        height,
                    )
                )
            parts.append(touch_up(x2, y2))
            return b"".join(parts)

        def key(name: str | int) -> bytes:
            code = control.keycode_of(name)
            return control.inject_keycode(
                control.KEY_ACTION_DOWN, code
            ) + control.inject_keycode(control.KEY_ACTION_UP, code)

        if action == "tap":
            x, y = point(payload.get("x", 0.5), payload.get("y", 0.5))
            return tap(x, y)
        if action == "swipe":
            x1, y1 = point(payload.get("x1", 0.2), payload.get("y1", 0.5))
            x2, y2 = point(payload.get("x2", 0.8), payload.get("y2", 0.5))
            return swipe(x1, y1, x2, y2, int(payload.get("ms", 180)))
        if action == "swipe_left":
            y = int(height * 0.72)
            return swipe(int(width * 0.15), y, width - 2, y)
        if action == "swipe_right":
            y = int(height * 0.72)
            return swipe(width - 2, y, int(width * 0.15), y)
        if action == "swipe_up":
            x = width // 2
            return swipe(x, int(height * 0.75), x, int(height * 0.25))
        if action == "swipe_down":
            x = width // 2
            return swipe(x, int(height * 0.25), x, int(height * 0.75))
        if action == "back":
            # back_or_screen_on also wakes the device when the screen is off
            return control.back_or_screen_on(control.ACTION_UP)
        if action == "home":
            return key("HOME")
        if action == "recent":
            return key("APP_SWITCH")
        if action == "wake":
            return control.set_display_power(True) + key("WAKEUP")
        if action == "screen_off":
            return control.set_display_power(False)
        if action == "screen_on":
            return control.set_display_power(True)
        if action == "rotate":
            return control.rotate_device()
        if action == "expand_notifications":
            return control.empty(control.TYPE_EXPAND_NOTIFICATION_PANEL)
        if action == "collapse_panels":
            return control.collapse_panels()
        if action == "text":
            return control.inject_text(str(payload.get("text", "")))
        if action == "key":
            return key(payload.get("keycode", "ENTER"))
        raise ValueError(f"aksi tidak dikenal: {action}")

    def _adb_input(self, action: str, payload: dict) -> str:
        """Legacy input path: ``adb shell input`` (higher latency)."""
        serial = self.config.serial
        width, height = self.device_size
        width, height = width or 1080, height or 1920

        def point(nx: float, ny: float) -> tuple[int, int]:
            return int(float(nx) * width), int(float(ny) * height)

        if action == "tap":
            x, y = point(payload.get("x", 0.5), payload.get("y", 0.5))
            return adb.input_tap(serial, x, y)
        if action == "swipe":
            x1, y1 = point(payload.get("x1", 0.2), payload.get("y1", 0.5))
            x2, y2 = point(payload.get("x2", 0.8), payload.get("y2", 0.5))
            return adb.input_swipe(serial, x1, y1, x2, y2, int(payload.get("ms", 180)))
        if action == "text":
            return adb.input_text(serial, str(payload.get("text", "")))
        if action == "key":
            return adb.input_key(serial, str(payload.get("keycode", "KEYCODE_ENTER")))
        if action == "swipe_left":
            y = int(height * 0.72)
            return adb.input_swipe(serial, int(width * 0.15), y, width - 2, y, 160)
        if action == "swipe_right":
            y = int(height * 0.72)
            return adb.input_swipe(serial, width - 2, y, int(width * 0.15), y, 160)
        if action == "swipe_up":
            x = int(width / 2)
            return adb.input_swipe(
                serial, x, int(height * 0.75), x, int(height * 0.25), 160
            )
        if action == "swipe_down":
            x = int(width / 2)
            return adb.input_swipe(
                serial, x, int(height * 0.25), x, int(height * 0.75), 160
            )
        if action == "back":
            return adb.input_key(serial, "KEYCODE_BACK")
        if action == "home":
            return adb.input_key(serial, "KEYCODE_HOME")
        if action == "recent":
            return adb.input_key(serial, "KEYCODE_APP_SWITCH")
        if action == "wake":
            return adb.input_key(serial, "KEYCODE_WAKEUP")
        raise ValueError(f"aksi tidak dikenal: {action}")

    # -- live tuning / status ---------------------------------------------
    def live_config(self, **changes) -> dict:
        encoder = self.encoder
        if encoder is not None:
            encoder.configure(
                preview_width=changes.get("preview_width"),
                quality=changes.get("quality"),
                target_fps=changes.get("target_fps"),
            )
        for key in ("preview_width", "quality", "target_fps"):
            value = changes.get(key)
            if value is not None:
                setattr(self.config, key, int(value))
        return self.config.to_dict()

    def _on_device_message(self, message: dict) -> None:
        """Handle a ``DeviceMessage`` pushed by the device."""
        kind = message.get("type")
        if kind == "clipboard":
            text = str(message.get("text", ""))
            self.clipboard = text
            self.log(f"clipboard device: {text[:60]!r}")
        elif kind == "uhid_output":
            data = message.get("data") or b""
            self.log(f"uhid output id={message.get('id')} ({len(data)} B)")
        else:
            self.log(f"device message: {kind}")

    def _input_mode(self) -> str:
        server = self.server
        if (
            self.config.use_control_socket
            and server is not None
            and server.control_sock is not None
        ):
            return "control"
        return "adb" if self.config.serial else "idle"

    def status(self) -> dict:
        encoder = self.encoder
        return {
            "state": self.state,
            "error": self.error,
            "source": self.config.source,
            "viewer_url": self.viewer_url,
            "serial": self.config.serial,
            "device_name": self.device_name,
            "device_size": {
                "width": self.device_size[0],
                "height": self.device_size[1],
            },
            "uptime": round(time.time() - self.started_at, 1) if self.started_at else 0.0,
            "config": self.config.to_dict(),
            "input": {
                "mode": self._input_mode(),
                "control_events": self.control_events,
                "device_messages": (
                    self.server.device_messages if self.server is not None else 0
                ),
            },
            "clipboard": self.clipboard,
            "stats": (
                encoder.stats.to_dict(encoder.preview_width, encoder.quality)
                if encoder
                else None
            ),
            "events": self.events[-40:],
        }


session = MirrorSession()


