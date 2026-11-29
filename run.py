"""SolDev Mirror entry point.

Starts the local FastAPI/uvicorn server (UI + control API + frame WebSocket) and
opens the desktop shell. The shell prefers a pywebview WebView2 window and
gracefully falls back to the default browser when pywebview is unavailable.
"""

from __future__ import annotations

import argparse
import socket
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from app.server import app
from engine.session import session

ROOT = Path(__file__).resolve().parent
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
BASE_SIZE = (1180, 780)
COMPACT_SIZE = (540, 720)

# keeps the dev-mode mock device alive for the lifetime of the process
MOCK_SERVERS: list = []


def free_port(preferred: int = DEFAULT_PORT) -> int:
    """First bindable port at/after ``preferred``."""
    for port in range(preferred, preferred + 40):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((DEFAULT_HOST, port))
            except OSError:
                continue
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((DEFAULT_HOST, 0))
        return int(probe.getsockname()[1])


def wait_for_server(host: str, port: int, timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), 0.5):
                return True
        except OSError:
            time.sleep(0.15)
    return False


class WindowBridge:
    """Object exposed to the WebView as ``window.pywebview.api``."""

    def __init__(self) -> None:
        self.window = None
        self.collapsed = False
        self.on_top = False

    def bind(self, window) -> None:
        self.window = window

    # -- called from JS ----------------------------------------------------
    def app_info(self) -> dict:
        return {
            "name": "SolDev Mirror",
            "shell": "pywebview" if self.window is not None else "browser",
        }

    def window_action(self, action: str) -> dict:
        win = self.window
        if win is None:
            return {"ok": False, "reason": "native window tidak tersedia"}
        if action == "collapse":
            self.collapsed = True
            win.resize(*COMPACT_SIZE)
        elif action == "expand":
            self.collapsed = False
            win.resize(*BASE_SIZE)
        elif action == "minimize":
            win.minimize()
        elif action == "close":
            win.destroy()
            return {"ok": True, "closed": True}
        elif action == "toggle_top":
            self.on_top = not self.on_top
            win.on_top = self.on_top
        elif action == "fullscreen":
            win.toggle_fullscreen()
        return {"ok": True, "collapsed": self.collapsed, "on_top": self.on_top}


def _idle() -> int:
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="SolDev Mirror")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--browser",
        action="store_true",
        help="open in the default browser instead of a WebView window",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="dev mode: mirror the fake device from scripts/mock_device.py",
    )
    args = parser.parse_args()

    if args.mock:
        from scripts.mock_device import MockScrcpyServer

        mock = MockScrcpyServer(video_port=0, control_port=0, frames=1_000_000, fps=30).start()
        MOCK_SERVERS.append(mock)
        session.enable_mock(mock.video_port, mock.control_port)
        print(
            f"mock device aktif: video {mock.video_port} / control {mock.control_port}"
        )
    else:
        session.disable_mock()

    port = free_port(args.port)
    url = f"http://{args.host}:{port}"

    config = uvicorn.Config(
        app, host=args.host, port=port, log_level="warning", access_log=False
    )
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, name="soldev-api", daemon=True).start()

    if not wait_for_server(args.host, port):
        print("server tidak siap, dibatalkan.")
        return 1

    print(f"SolDev Mirror  ->  {url}")

    bridge = WindowBridge()
    webview = None
    if not args.browser:
        try:
            import webview as webview_module  # type: ignore[import-not-found]
        except ImportError:
            print("pywebview tidak tersedia -> fallback ke browser.")
        else:
            webview = webview_module

    if webview is None:
        webbrowser.open(url)
        return _idle()

    window = webview.create_window(
        "SolDev Mirror",
        url,
        width=BASE_SIZE[0],
        height=BASE_SIZE[1],
        min_size=(420, 520),
        background_color="#0b0f17",
        js_api=bridge,
        resizable=True,
    )
    bridge.bind(window)
    webview.start(debug=False)
    server.should_exit = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
