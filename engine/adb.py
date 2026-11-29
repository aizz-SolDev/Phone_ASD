"""Thin wrapper around the ``adb`` binary shipped in ``vendor/``.

Only the adb features SolDev-Mirror needs are exposed: device discovery,
wireless (TCP/IP + pairing) connection and port forwarding.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Sequence

from . import paths

ROOT = paths.app_dir()
VENDOR = paths.vendor_dir()

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class AdbError(RuntimeError):
    """Raised when an adb invocation fails."""


@dataclass
class Device:
    serial: str
    state: str
    model: str = ""
    product: str = ""
    device: str = ""
    transport_id: str = ""
    usb: str = ""

    @property
    def online(self) -> bool:
        return self.state == "device"

    @property
    def display_name(self) -> str:
        if self.model:
            return self.model.replace("_", " ")
        return self.serial

    @property
    def connection(self) -> str:
        return "wifi" if ":" in self.serial else "usb"

    def to_dict(self) -> dict:
        data = asdict(self)
        data["online"] = self.online
        data["display_name"] = self.display_name
        data["connection"] = self.connection
        return data


def adb_path() -> str:
    """Locate adb: bundled vendor copy first, then PATH."""
    candidates = (
        VENDOR / "platform-tools" / "adb.exe",
        VENDOR / "platform-tools" / "adb",
        VENDOR / "scrcpy" / "adb.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("adb")
    if found:
        return found
    raise AdbError(
        "adb tidak ditemukan. Jalankan dulu: "
        r"powershell -ExecutionPolicy Bypass -File scripts\setup-vendor.ps1"
    )


def run(
    args: Sequence[str],
    serial: str | None = None,
    timeout: float = 30.0,
    check: bool = True,
) -> str:
    """Run an adb command and return combined stdout/stderr."""
    cmd: list[str] = [adb_path()]
    if serial:
        cmd += ["-s", serial]
    cmd += [str(a) for a in args]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:  # pragma: no cover - hardware dependent
        raise AdbError(f"adb timeout: {' '.join(cmd[1:])}") from exc
    except OSError as exc:
        raise AdbError(f"gagal menjalankan adb: {exc}") from exc

    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if check and proc.returncode != 0:
        raise AdbError(output or f"adb keluar dengan kode {proc.returncode}")
    return output


def version() -> str:
    """First line of ``adb version``, or an error marker."""
    try:
        return run(["version"], timeout=10).splitlines()[0].strip()
    except (AdbError, IndexError):
        return "unavailable"


def start_server() -> str:
    return run(["start-server"], timeout=30, check=False)


def kill_server() -> str:
    return run(["kill-server"], timeout=15, check=False)


_DEVICE_RE = re.compile(r"^(?P<serial>\S+)\s+(?P<state>\S+)(?P<rest>.*)$")


def devices(include_offline: bool = True) -> list[Device]:
    """Parse ``adb devices -l``."""
    output = run(["devices", "-l"], timeout=20)
    found: list[Device] = []
    for line in output.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        match = _DEVICE_RE.match(line)
        if not match:
            continue
        state = match.group("state")
        if state == "offline" and not include_offline:
            continue
        dev = Device(serial=match.group("serial"), state=state)
        for token in match.group("rest").split():
            if ":" not in token:
                continue
            key, _, value = token.partition(":")
            if hasattr(dev, key):
                setattr(dev, key, value)
        found.append(dev)
    return found


def get_device(serial: str) -> Device | None:
    for dev in devices():
        if dev.serial == serial:
            return dev
    return None


def mdns_services(timeout: float = 8.0) -> str:
    """Android 11+ wireless-debugging services advertised on the LAN."""
    return run(["mdns", "services"], timeout=timeout, check=False)


def device_ip(serial: str) -> str | None:
    """Best-effort LAN IP detection of the device (usable IPs only)."""
    try:
        output = run(["shell", "ip", "-f", "inet", "addr"], serial=serial, timeout=15)
    except AdbError:
        return None
    candidates: list[str] = []
    for match in re.finditer(r"inet\s+(\d+\.\d+\.\d+\.\d+)", output):
        ip = match.group(1)
        if not ip.startswith("127."):
            candidates.append(ip)
    for ip in candidates:
        if ip.startswith(("192.168.", "10.", "172.")):
            return ip
    return candidates[0] if candidates else None


def enable_wireless(serial: str, port: int = 5555) -> dict:
    """Switch a USB-connected device to TCP/IP mode.

    The device IP is read **before** ``adb tcpip``: that command restarts adbd
    in TCP mode and drops the USB link, so afterwards the serial is gone and
    the IP can no longer be queried.
    """
    ip = device_ip(serial)
    output = run(["tcpip", str(port)], serial=serial, timeout=30)
    return {
        "output": output,
        "ip": ip,
        "target": f"{ip}:{port}" if ip else None,
    }


def connect(host: str, port: int = 5555) -> str:
    return run(["connect", f"{host}:{port}"], timeout=25)


def disconnect(target: str) -> str:
    return run(["disconnect", target], timeout=15, check=False)


def pair(host: str, port: int, code: str) -> str:
    return run(["pair", f"{host}:{port}", code], timeout=40)


def forward(serial: str, local_port: int, remote: str) -> str:
    return run(["forward", f"tcp:{local_port}", remote], serial=serial, timeout=20)


def forward_remove(serial: str, local_port: int) -> str:
    return run(
        ["forward", "--remove", f"tcp:{local_port}"],
        serial=serial,
        timeout=20,
        check=False,
    )


def push(serial: str, local: str | Path, remote: str) -> str:
    return run(["push", str(local), remote], serial=serial, timeout=180)


def shell(serial: str, *args: str, timeout: float = 20.0, check: bool = True) -> str:
    return run(["shell", *args], serial=serial, timeout=timeout, check=check)


# --- input helpers (used by the on-screen gesture bar) -----------------------


def input_tap(serial: str, x: int, y: int) -> str:
    return shell(serial, "input", "tap", str(x), str(y), timeout=15, check=False)


def input_key(serial: str, keycode: str) -> str:
    return shell(serial, "input", "keyevent", keycode, timeout=15, check=False)


def input_swipe(serial: str, x1: int, y1: int, x2: int, y2: int, ms: int = 200) -> str:
    return shell(
        serial,
        "input",
        "swipe",
        str(x1),
        str(y1),
        str(x2),
        str(y2),
        str(ms),
        timeout=15,
        check=False,
    )


def input_text(serial: str, text: str) -> str:
    """Type text; spaces are escaped for the device shell."""
    return shell(serial, "input", "text", text.replace(" ", "%s"), timeout=15, check=False)
