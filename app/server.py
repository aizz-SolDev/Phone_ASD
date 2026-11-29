"""FastAPI application: serves the shell UI, the REST control surface and the
binary frame WebSocket consumed by the WebView preview canvas.
"""

from __future__ import annotations

import asyncio
import json
import queue
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from engine import adb, airplay, ios, ios_native, paths, scrcpy
from engine.session import SessionConfig, session

ROOT = paths.app_dir()
STATIC = paths.STATIC_DIR

app = FastAPI(title="SolDev Mirror", version="0.1.0")
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

MOCK_SERIAL = "mock"


def _mock_devices() -> list[dict]:
    """Synthetic device entry so ``run.py --mock`` shows up in the UI."""
    if not session.mock_endpoints:
        return []
    return [
        {
            "serial": MOCK_SERIAL,
            "state": "device",
            "model": "Mock Pixel (dev)",
            "product": "mock",
            "device": "mock",
            "transport_id": "0",
            "usb": "",
            "online": True,
            "display_name": "Mock Pixel (dev)",
            "connection": "mock",
        }
    ]


# --- request models ---------------------------------------------------------


class SessionRequest(BaseModel):
    serial: str = ""
    #: "android" (scrcpy) | "airplay" (iOS 17-26) | "ios" (iOS 27+ via pymobiledevice3)
    source: str = "android"
    airplay_port: int = airplay.DEFAULT_PORT
    airplay_name: str = airplay.DEFAULT_NAME
    ios_port: int = ios_native.DEFAULT_PORT
    ios_audio: bool = False
    max_size: int = Field(1280, ge=240, le=2560)
    max_fps: int = Field(60, ge=10, le=120)
    bit_rate: int = Field(8_000_000, ge=1_000_000, le=50_000_000)
    codec: str = "h264"
    preview_width: int = Field(720, ge=240, le=1920)
    quality: int = Field(70, ge=10, le=95)
    target_fps: int = Field(60, ge=5, le=120)
    stay_awake: bool = True

    def to_config(self) -> SessionConfig:
        return SessionConfig(
            serial=self.serial,
            source=self.source,
            airplay_port=self.airplay_port,
            airplay_name=self.airplay_name,
            ios_port=self.ios_port,
            ios_audio=self.ios_audio,
            max_size=self.max_size,
            max_fps=self.max_fps,
            bit_rate=self.bit_rate,
            codec=self.codec,
            preview_width=self.preview_width,
            quality=self.quality,
            target_fps=self.target_fps,
            stay_awake=self.stay_awake,
        )


class WirelessRequest(BaseModel):
    host: str
    port: int = 5555


class PairRequest(BaseModel):
    host: str
    port: int
    code: str


class EnableWirelessRequest(BaseModel):
    serial: str
    port: int = 5555


class InputRequest(BaseModel):
    action: str
    payload: dict = Field(default_factory=dict)


class TuningRequest(BaseModel):
    preview_width: int | None = None
    quality: int | None = None
    target_fps: int | None = None


# --- pages ------------------------------------------------------------------


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


# --- status / discovery -----------------------------------------------------

_MDNS_LINE = re.compile(
    r"^(?P<name>\S+)\s+(?P<service>_adb[^\s]+)\s+(?P<host>[\d.]+|\[[0-9a-fA-F:]+\]):(?P<port>\d+)\s*$"
)


@app.get("/api/status")
async def api_status() -> dict:
    devices: list[dict] = []
    error: str | None = None
    try:
        devices = [d.to_dict() for d in adb.devices()]
    except adb.AdbError as exc:
        error = str(exc)
    devices.extend(_mock_devices())
    return {
        "app": {"name": "SolDev Mirror", "version": app.version},
        "adb": {"path": _safe_adb_path(), "version": adb.version(), "error": error},
        "scrcpy": {
            "version": scrcpy.server_version(),
            "jar": scrcpy.jar_available(),
            "jar_path": str(scrcpy.SERVER_JAR),
        },
        "devices": devices,
        "ios": {
            **ios.detect(),
            # iOS 27+ over USB/Wi-Fi via pymobiledevice3
            "native": ios_native.status(),
        },
        "session": session.status(),
    }


def _safe_adb_path() -> str:
    try:
        return adb.adb_path()
    except adb.AdbError:
        return ""


@app.get("/api/devices")
async def api_devices() -> dict:
    devices: list[dict] = []
    try:
        devices = [d.to_dict() for d in adb.devices()]
    except adb.AdbError as exc:
        if not session.mock_endpoints:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
    devices.extend(_mock_devices())
    return {"devices": devices}


@app.get("/api/wireless/discover")
async def api_wireless_discover() -> dict:
    try:
        raw = adb.mdns_services()
    except adb.AdbError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    services = []
    for line in raw.splitlines():
        match = _MDNS_LINE.match(line.strip())
        if not match:
            continue
        services.append(
            {
                "name": match.group("name"),
                "service": match.group("service"),
                "host": match.group("host").strip("[]"),
                "port": int(match.group("port")),
                "kind": (
                    "pairing"
                    if "pairing" in match.group("service")
                    else "connect"
                ),
            }
        )
    return {"raw": raw, "services": services}


@app.post("/api/wireless/enable")
async def api_wireless_enable(body: EnableWirelessRequest) -> dict:
    try:
        return adb.enable_wireless(body.serial, body.port)
    except adb.AdbError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/wireless/connect")
async def api_wireless_connect(body: WirelessRequest) -> dict:
    try:
        output = adb.connect(body.host, body.port)
    except adb.AdbError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"output": output, "devices": [d.to_dict() for d in adb.devices()]}


@app.post("/api/wireless/pair")
async def api_wireless_pair(body: PairRequest) -> dict:
    try:
        output = adb.pair(body.host, body.port, body.code)
    except adb.AdbError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"output": output}


@app.post("/api/wireless/disconnect")
async def api_wireless_disconnect(body: WirelessRequest) -> dict:
    try:
        output = adb.disconnect(f"{body.host}:{body.port}")
    except adb.AdbError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"output": output}


# --- session control --------------------------------------------------------


@app.get("/api/session")
async def api_session() -> dict:
    return session.status()


@app.post("/api/session/start")
async def api_session_start(body: SessionRequest) -> dict:
    try:
        return session.start(body.to_config())
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/session/stop")
async def api_session_stop() -> dict:
    return session.stop()


@app.post("/api/session/tuning")
async def api_session_tuning(body: TuningRequest) -> dict:
    changes = body.model_dump(exclude_none=True)
    return {"config": session.live_config(**changes)}


@app.post("/api/input")
async def api_input(body: InputRequest) -> dict:
    try:
        output = await asyncio.to_thread(session.command, body.action, body.payload)
    except (ValueError, adb.AdbError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"action": body.action, "output": output}


# --- streams ----------------------------------------------------------------


def _channel_get(channel: queue.Queue, timeout: float) -> bytes | None:
    try:
        return channel.get(timeout=timeout)
    except queue.Empty:
        return None


@app.websocket("/ws/stream")
async def ws_stream(websocket: WebSocket) -> None:
    """Binary JPEG frames, with a JSON status ping whenever nothing is coming."""
    await websocket.accept()
    channel = session.subscribe()
    try:
        while True:
            jpeg = await asyncio.to_thread(_channel_get, channel, 1.0)
            if jpeg is None:
                await websocket.send_text(json.dumps({"type": "status", **session.status()}))
                continue
            await websocket.send_bytes(jpeg)
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001 - client vanished mid-write
        pass
    finally:
        session.unsubscribe(channel)


@app.websocket("/ws/events")
async def ws_events(websocket: WebSocket) -> None:
    """One status JSON per second: drives the status pills and the log view."""
    await websocket.accept()
    try:
        while True:
            await websocket.send_json({"type": "status", **session.status()})
            await asyncio.sleep(1.0)
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        pass


# --- iOS 27+ (pymobiledevice3) ---------------------------------------------


@app.get("/api/ios/status")
async def api_ios_status() -> dict:
    # refresh=True: this endpoint exists for explicit "check my iPhone" presses.
    return {
        "pymobiledevice3": await asyncio.to_thread(
            lambda: ios_native.status(refresh=True)
        ),
        "airplay": ios.detect(),
    }


@app.post("/api/ios/mount-ddi")
async def api_ios_mount_ddi() -> dict:
    """Mount the Developer Disk Image (required by the CoreDevice services)."""
    try:
        output = await asyncio.to_thread(ios_native.mount_ddi)
    except ios_native.NativeIosError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"output": output}


@app.post("/api/ios/enable-dev-mode")
async def api_ios_enable_dev_mode() -> dict:
    """1-click help to reveal/enable Developer Mode on the device."""
    try:
        output = await asyncio.to_thread(ios_native.enable_developer_mode)
    except ios_native.NativeIosError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"output": output}


@app.post("/api/ios/diagnose")
async def api_ios_diagnose() -> dict:
    """Run pymobiledevice3 doctor: names the broken prerequisite, explicitly."""
    try:
        output = await asyncio.to_thread(ios_native.diagnose)
    except ios_native.NativeIosError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"output": output}

