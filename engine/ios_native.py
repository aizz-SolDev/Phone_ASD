"""iOS 27+ over USB / Wi-Fi via pymobiledevice3 (the Xcode tunnel).

Why a component instead of our own protocol: iOS **27+** is the first iOS that
sends display frames over USB/Wi-Fi, and the transport is Apple's RemoteXPC
tunnel - exactly what Xcode's Device Hub uses. ``pymobiledevice3`` implements it,
along with the RSD tunnel, the RTP/HEVC depacketizer and the HID injector. Its
``display serve-web`` viewer is tested against real devices, which a blind
reimplementation here could not be, so this module drives that viewer as a child
process and the UI embeds it.

That dependency is why SolDev Mirror is **GPL-3.0** (see LICENSE).

Requirements, all reported to the UI at runtime:

* iOS **27+** - older versions accept input but never send frames (Apple's limit)
* **Developer Mode** ON, and the Developer Disk Image mounted
  (``pymobiledevice3 mounter auto-mount``)
* Apple Devices / iTunes for the USB driver
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import time
from pathlib import Path

from . import console, paths

DEFAULT_PORT = 8788
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MIN_IOS_VERSION = (27, 0)
#: ``usbmux list`` spawns a process, so cache the readiness report briefly.
STATUS_TTL = 5.0
_STATUS_CACHE: tuple[float, dict] | None = None
#: Developer Mode needs a tunnel, so its answer is cached much longer.
DEV_MODE_TTL = 30.0
_DEV_MODE_CACHE: tuple[float, bool | None] | None = None
#: Last usbmux query failure (empty when the query worked).
last_usbmux_error = ""

USBMUXD_HINT = (
    "Apple Mobile Device Service (usbmuxd) sedang berhenti, jadi Windows tidak "
    "bisa melihat iPhone.\n"
    "Nyalakan lewat PowerShell sebagai Administrator:\n"
    "  Start-Service 'Apple Mobile Device Service'\n"
    "Atau cabut lalu colok ulang kabelnya - Windows biasanya menyalakannya sendiri."
)


class NativeIosError(RuntimeError):
    """Raised when the iOS 27+ (pymobiledevice3) route cannot be used."""


def cli_path() -> str | None:
    """Locate the ``pymobiledevice3`` console script."""
    return shutil.which("pymobiledevice3")


def cli_available() -> bool:
    return cli_path() is not None


def _run(args: list[str], timeout: float = 30.0) -> tuple[int, str]:
    executable = cli_path()
    if executable is None:
        raise NativeIosError(
            "pymobiledevice3 tidak terpasang. Jalankan: "
            "python -m pip install pymobiledevice3"
        )
    try:
        completed = subprocess.run(
            [executable, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_NO_WINDOW,
            # device names are not ASCII-safe; force the child to emit UTF-8
            env=console.child_env(),
        )
    except subprocess.TimeoutExpired as exc:
        raise NativeIosError(f"pymobiledevice3 {' '.join(args)} timeout") from exc
    except OSError as exc:
        raise NativeIosError(f"gagal menjalankan pymobiledevice3: {exc}") from exc
    return completed.returncode, ((completed.stdout or "") + (completed.stderr or "")).strip()


def cli_version() -> str:
    """Version of the installed pymobiledevice3.

    The CLI's ``--version`` prints its usage text instead of a version, so read
    the package metadata. Doing it in-process also avoids spawning a process on
    every status poll.
    """
    try:
        from importlib.metadata import PackageNotFoundError, version as metadata_version

        return metadata_version("pymobiledevice3")
    except (ImportError, PackageNotFoundError):
        return "tidak diketahui"


def parse_usbmux_list(text: str) -> list[dict]:
    """Parse ``pymobiledevice3 usbmux list`` output.

    The command prints a JSON array; an empty result must not raise, because
    "no iPhone plugged in" is the normal state.
    """
    text = (text or "").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("[")  # tolerate a banner line before the JSON
        if start == -1:
            return []
        try:
            data = json.loads(text[start:])
        except json.JSONDecodeError:
            return []
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("device_list", "devices"):
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def list_devices() -> list[dict]:
    """Connected iOS devices as reported by usbmux.

    Sets :data:`last_usbmux_error` when the query itself failed, which is how the
    UI distinguishes "no iPhone plugged in" from "the Apple service is stopped".
    """
    global last_usbmux_error
    last_usbmux_error = ""
    if not cli_available():
        return []
    try:
        code, output = _run(["usbmux", "list"], timeout=25)
    except NativeIosError as exc:
        last_usbmux_error = str(exc)
        return []
    if code != 0 or "usbmuxd socket" in output:
        last_usbmux_error = output
        return []
    return parse_usbmux_list(output)


def version_tuple(text: str) -> tuple[int, ...]:
    """``"27.0"`` -> ``(27, 0)``; unparsable text yields an empty tuple."""
    parts: list[int] = []
    for chunk in str(text).replace("-", ".").split("."):
        digits = "".join(character for character in chunk if character.isdigit())
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def status(port: int = DEFAULT_PORT, *, refresh: bool = False) -> dict:
    """Readiness report for the iOS 27+ route, for the UI.

    ``usbmux list`` is a subprocess, so the report is cached briefly: the UI
    polls ``/api/status`` regularly, and a 1-3 s subprocess per poll would be
    wasteful. Pass ``refresh=True`` for a user-triggered check.
    """
    global _STATUS_CACHE
    if not refresh and _STATUS_CACHE is not None:
        age = time.time() - _STATUS_CACHE[0]
        if age < STATUS_TTL:
            cached = dict(_STATUS_CACHE[1])
            cached["viewer_port"] = port
            cached["cached_age"] = round(age, 1)
            return cached

    report = _build_status(port, refresh=refresh)
    _STATUS_CACHE = (time.time(), report)
    return report


def _build_status(port: int, *, refresh: bool = False) -> dict:
    if not cli_available():
        return {
            "available": False,
            "version": "tidak terpasang",
            "devices": [],
            "ios27_ready": False,
            "developer_mode": None,
            "developer_mode_hint": None,
            "usbmuxd_ready": not last_usbmux_error,
            "usbmuxd_hint": USBMUXD_HINT if last_usbmux_error else None,
            "viewer_port": port,
            "notes": "pymobiledevice3 belum terpasang (GPL-3.0, dipakai lewat pip).",
            "next_steps": ["python -m pip install pymobiledevice3"],
            "cached_age": 0.0,
        }

    devices = list_devices()
    ready = any(
        version_tuple(
            device.get("ProductVersion") or device.get("product_version") or ""
        )
        >= MIN_IOS_VERSION
        for device in devices
    )
    developer_mode = developer_mode_status(refresh=refresh) if devices else None
    usbmuxd_ready = not last_usbmux_error
    return {
        "available": True,
        "version": cli_version(),
        "devices": devices,
        "ios27_ready": ready,
        "developer_mode": developer_mode,
        "developer_mode_hint": None if developer_mode else DEVELOPER_MODE_HINT,
        "usbmuxd_ready": usbmuxd_ready,
        "usbmuxd_hint": None if usbmuxd_ready else USBMUXD_HINT,
        "viewer_port": port,
        "notes": (
            f"pymobiledevice3 {cli_version()} siap. Jalur ini butuh iOS 27+ "
            "(versi lama tidak mengirim frame), Developer Mode, dan DDI ter-mount. "
            "AirPlay tetap jalan untuk iOS 17-26."
        ),
        "next_steps": [
            "Colok iPhone lalu Trust This Computer (atau pairing Wi-Fi)",
            "pymobiledevice3 mounter auto-mount",
            "Aktifkan Developer Mode di iPhone",
        ],
        "cached_age": 0.0,
    }


def mount_ddi() -> str:
    """Mount the Developer Disk Image (needed by the CoreDevice services)."""
    code, output = _run(["mounter", "auto-mount"], timeout=300)
    if code != 0:
        raise NativeIosError(output or "mounter auto-mount gagal")
    return output or "DDI ter-mount"


DEVELOPER_MODE_HINT = (
    "Apple melarang tool mengaktifkan Developer Mode dari jauh selama iPhone "
    "memakai passcode, jadi ini harus kamu yang lakukan:\n"
    "  1. iPhone: Settings > Privacy & Security > Developer Mode\n"
    "  2. Nyalakan (ON) -> Restart\n"
    "  3. Setelah menyala, konfirmasi 'Turn On Developer Mode' + masukkan passcode\n"
    "Kalau menunya belum ada: biarkan kabel tercolok, buka kunci iPhone, lalu "
    "cabut dan colok ulang kabelnya."
)


def developer_mode_status(*, refresh: bool = False) -> bool | None:
    """Whether Developer Mode is on, or ``None`` when it cannot be read.

    Needs an RSD tunnel (~5-10 s), so the answer is cached for longer than the
    rest of the report.
    """
    global _DEV_MODE_CACHE
    if not cli_available():
        return None
    now = time.time()
    if (
        not refresh
        and _DEV_MODE_CACHE is not None
        and now - _DEV_MODE_CACHE[0] < DEV_MODE_TTL
    ):
        return _DEV_MODE_CACHE[1]

    value: bool | None = None
    try:
        code, output = _run(["amfi", "developer-mode-status"], timeout=45)
        if code == 0:
            text = output.strip().lower()
            if "true" in text:
                value = True
            elif "false" in text:
                value = False
    except NativeIosError:
        value = None
    _DEV_MODE_CACHE = (now, value)
    return value


def diagnose() -> str:
    """Run ``pymobiledevice3 doctor`` and return its report.

    It is the fastest way to tell *why* a device is unreachable: it names the
    broken host prerequisite (for example "Apple Mobile Device Service is
    installed but not serving") instead of a bare connection error.
    """
    code, output = _run(["doctor"], timeout=90)
    if not output:
        raise NativeIosError("doctor tidak menghasilkan output")
    return output.strip()


def enable_developer_mode() -> str:
    """Ask the device to enable Developer Mode.

    Succeeds only on a device **without** a passcode; otherwise Apple refuses
    and the user must flip the toggle on the device.
    """
    code, output = _run(["amfi", "enable-developer-mode"], timeout=180)
    if code != 0:
        raise NativeIosError(((output or "").strip() + "\n\n" + DEVELOPER_MODE_HINT).strip())
    return output or "permintaan Developer Mode dikirim (iPhone akan restart)"


class NativeIosViewer:
    """Run ``pymobiledevice3 ... display serve-web`` and expose its URL."""

    def __init__(
        self,
        http_port: int = DEFAULT_PORT,
        audio: bool = True,
        log_path: Path | None = None,
    ) -> None:
        self.http_port = http_port
        self.audio = audio
        self.log_path = log_path or (paths.app_dir() / "soldev-ios.log")
        self.process: subprocess.Popen | None = None
        self.url = f"http://127.0.0.1:{http_port}/"
        self._log_handle = None

    def command(self) -> list[str]:
        executable = cli_path()
        if executable is None:
            raise NativeIosError(
                "pymobiledevice3 tidak terpasang. Jalankan: "
                "python -m pip install pymobiledevice3"
            )
        command = [
            executable,
            "developer",
            "core-device",
            "display",
            "serve-web",
            "--http-port",
            str(self.http_port),
        ]
        if not self.audio:
            command.append("--no-audio")
        return command

    def log_tail(self, tail: int = 4000) -> str:
        if not self.log_path.is_file():
            return ""
        try:
            data = self.log_path.read_bytes()[-tail:]
        except OSError:
            return ""
        return data.decode("utf-8", "replace")

    def start(self, timeout: float = 45.0) -> str:
        """Launch the viewer and wait until its HTTP port answers."""
        if not cli_available():
            raise NativeIosError(
                "pymobiledevice3 tidak terpasang. Jalankan: "
                "python -m pip install pymobiledevice3"
            )
        if not list_devices():
            raise NativeIosError(
                "tidak ada iPhone/iPad terdeteksi. Colok kabel lalu pilih "
                "'Trust This Computer', atau aktifkan pairing Wi-Fi."
            )
        self._log_handle = open(self.log_path, "wb")
        self.process = subprocess.Popen(
            self.command(),
            stdout=self._log_handle,
            stderr=subprocess.STDOUT,
            creationflags=_NO_WINDOW,
        )
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.process.poll() is not None:
                raise NativeIosError(
                    "viewer iOS berhenti. Log:\n" + self.log_tail().strip()
                )
            try:
                with socket.create_connection(("127.0.0.1", self.http_port), 0.5):
                    return self.url
            except OSError:
                time.sleep(0.3)
        raise NativeIosError(
            f"viewer iOS tidak siap di port {self.http_port}. Log:\n"
            + self.log_tail().strip()
        )

    def stop(self) -> None:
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


