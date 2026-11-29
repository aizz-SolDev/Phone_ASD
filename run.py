"""SolDev Mirror entry point.

Runs **two processes on purpose**:

* this process hosts the FastAPI/uvicorn server (UI + control API + frame
  WebSocket) and is the *only* one doing networking;
* a child process (``--window``) hosts the pywebview/WebView2 window.

They are split because ``pythonnet`` (pywebview's Windows backend) is GIL
hungry: when the WebView message loop runs in the same process as uvicorn, the
API thread gets starved and HTTP requests hang until they time out. Keeping
pythonnet out of the server process fixes that completely.

Fallbacks: ``--browser`` opens the UI in the default browser, ``--headless``
runs the API only (useful with ``scripts/smoke_api.py``).
"""

from __future__ import annotations

import argparse
import socket
import subprocess
import sys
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


class WindowBridge:
    """Object exposed to the WebView as ``window.pywebview.api``.

    Lives in the window process, so every action is purely local to that window.
    """

    def __init__(self) -> None:
        self.window = None
        self.collapsed = False
        self.on_top = False

    def bind(self, window) -> None:
        self.window = window

    def app_info(self) -> dict:
        return {"name": "SolDev Mirror", "shell": "pywebview"}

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


def run_window(url: str) -> int:
    """Child process: the pywebview window only.

    pywebview is imported here, never in the server process, so pythonnet can
    never starve the API event loop.
    """
    import webview  # noqa: PLC0415 - deliberately late: keeps pythonnet out of the server process

    bridge = WindowBridge()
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
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="SolDev Mirror")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--window", action="store_true", help="internal: run only the WebView window"
    )
    parser.add_argument("--url", default="", help="internal: URL the window loads")
    parser.add_argument(
        "--browser",
        action="store_true",
        help="open the UI in the default browser instead of a WebView window",
    )
    parser.add_argument(
        "--headless", action="store_true", help="API only, no window (for smoke tests)"
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="dev mode: mirror the fake device from scripts/mock_device.py",
    )
    args = parser.parse_args()

    if args.window:
        return run_window(args.url or f"http://{args.host}:{args.port}")

    if args.mock:
        from scripts.mock_device import MockScrcpyServer

        mock = MockScrcpyServer(
            video_port=0, control_port=0, frames=1_000_000, fps=30
        ).start()
        MOCK_SERVERS.append(mock)
        session.enable_mock(mock.video_port, mock.control_port)
        print(
            f"mock device aktif: video {mock.video_port} / control {mock.control_port}",
            flush=True,
        )
    else:
        session.disable_mock()

    port = free_port(args.port)
    url = f"http://{args.host}:{port}"
    print(f"SolDev Mirror  ->  {url}", flush=True)

    server = uvicorn.Server(
        uvicorn.Config(app, host=args.host, port=port, log_level="warning", access_log=False)
    )
    threading.Thread(target=server.run, name="soldev-api", daemon=True).start()

    child: subprocess.Popen | None = None
    if args.headless:
        print("mode headless: API saja", flush=True)
    elif args.browser:
        webbrowser.open(url)
    else:
        child = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "--window", "--url", url]
        )
        print(f"window process pid={child.pid}", flush=True)

    try:
        if child is None:
            while True:
                time.sleep(1.0)
        else:
            # Closing the window ends the whole app.
            while child.poll() is None:
                time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True
        if child is not None and child.poll() is None:
            child.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

