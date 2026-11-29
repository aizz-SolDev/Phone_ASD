"""End-to-end pipeline test against ``scripts/mock_device.py``.

Verifies, with no physical device attached:

* the dummy byte, 64-byte device name and 12-byte stream header are parsed in
  the right order (exactly the bug class that hardware would otherwise hit);
* framed H.264 packets are read and really decoded into JPEG;
* control messages travel client -> device and are understood device-side;
* ``DeviceMessage`` (clipboard) travels device -> client.

Run:  python tests\\test_pipeline_mock.py
"""

from __future__ import annotations

import io
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from engine import control  # noqa: E402
from engine.encoder import H264ToJpeg  # noqa: E402
from engine.scrcpy import ScrcpyServer  # noqa: E402
from scripts.mock_device import MockScrcpyServer  # noqa: E402

FAILURES: list[str] = []


def expect(name: str, condition: bool, detail: object = "") -> None:
    if condition:
        print(f"  ok   {name}")
    else:
        FAILURES.append(name)
        print(f"  FAIL {name}  {detail}")


def test_stream_pipeline() -> None:
    mock = MockScrcpyServer(video_port=0, control_port=0, frames=120, fps=30)
    mock.start()
    print(f"  mock video={mock.video_port} control={mock.control_port}")

    server = ScrcpyServer(
        "mock-serial",
        video_port=mock.video_port,
        control_port=mock.control_port,
        external=True,
    )
    device_messages: list[dict] = []
    try:
        server.start()
        server.connect(timeout=10)

        expect(
            "device name terbaca setelah dummy byte",
            server.device_name == "Mock Pixel",
            server.device_name,
        )
        expect("codec id == h264", server.codec_id == "h264", server.codec_id)
        expect(
            "stream meta 720x1280",
            (server.width, server.height) == (720, 1280),
            f"{server.width}x{server.height}",
        )
        expect(
            "flag session meta == 0x80000000",
            server.session_flags == 0x80000000,
            hex(server.session_flags),
        )
        expect("client_resized False", server.client_resized is False, server.client_resized)

        encoder = H264ToJpeg(preview_width=360, quality=70, target_fps=60)
        frames = 0
        last_jpeg: bytes | None = None
        deadline = time.time() + 30
        while frames < 10 and time.time() < deadline:
            is_session, _config, keyframe, _pts, payload = server.read_packet()
            if is_session:
                encoder.drop_codec()
                continue
            jpeg = encoder.feed(payload, keyframe)
            if jpeg is not None:
                frames += 1
                last_jpeg = jpeg
        expect(">= 10 frame ter-decode jadi JPEG", frames >= 10, f"dapat {frames}")

        if last_jpeg:
            expect("JPEG SOI marker", last_jpeg[:2] == b"\xff\xd8", last_jpeg[:4].hex())
            image = Image.open(io.BytesIO(last_jpeg))
            expect(
                "JPEG di-downscale ke 360x640",
                (image.width, image.height) == (360, 640),
                f"{image.width}x{image.height}",
            )
        else:
            expect("JPEG tersedia", False)

        server.start_control_reader(device_messages.append)
        server.send_control(control.inject_touch(control.ACTION_DOWN, 100, 200, 720, 1280))
        server.send_control(
            control.inject_keycode(control.KEY_ACTION_DOWN, control.KEYCODE["HOME"])
        )
        expect(
            "mock menerima 2 control message",
            mock.wait_for_messages(2, 6.0),
            len(mock.received),
        )
        types = [message["type"] for message in mock.received[:2]]
        expect(
            "urutan tipe control message",
            types == [control.TYPE_INJECT_TOUCH_EVENT, control.TYPE_INJECT_KEYCODE],
            types,
        )
        if len(mock.received) >= 2:
            expect(
                "touch x/y == 100/200",
                (mock.received[0]["x"], mock.received[0]["y"]) == (100, 200),
                mock.received[0],
            )
            expect("keycode HOME == 3", mock.received[1]["keycode"] == 3, mock.received[1])

        deadline = time.time() + 6
        while not device_messages and time.time() < deadline:
            time.sleep(0.05)
        expect(
            "clipboard dari device sampai ke client",
            any(message.get("type") == "clipboard" for message in device_messages),
            device_messages,
        )
        if device_messages:
            print("       ", device_messages[0])

        # Regression: the control reader must survive an idle period longer
        # than the connect timeout (it used to die with TimeoutError).
        time.sleep(3.0)
        expect(
            "control reader tetap hidup setelah idle 3 s",
            server._reader_thread is not None and server._reader_thread.is_alive(),
            server.last_control_error,
        )
    finally:
        server.stop()
        mock.stop()

    if mock.error:
        expect("mock tanpa error", False, mock.error)
    else:
        expect("mock tanpa error (disconnect client itu wajar)", True)


def test_input_mapping() -> None:
    from engine.session import MirrorSession

    session = MirrorSession()
    session.device_size = (1080, 1920)

    for action, payload in (
        ("tap", {"x": 0.5, "y": 0.5}),
        ("swipe", {"x1": 0.1, "y1": 0.5, "x2": 0.9, "y2": 0.5, "ms": 100}),
        ("swipe_left", {}),
        ("swipe_right", {}),
        ("swipe_up", {}),
        ("swipe_down", {}),
        ("home", {}),
        ("back", {}),
        ("recent", {}),
        ("wake", {}),
        ("screen_off", {}),
        ("screen_on", {}),
        ("rotate", {}),
        ("text", {"text": "halo dunia"}),
        ("key", {"keycode": "ENTER"}),
    ):
        batch = session._control_messages(action, payload)
        messages = control.parse_stream(batch)
        expect(f"input mapping '{action}' -> {len(batch)} B", len(messages) >= 1)

    tap = control.parse_stream(session._control_messages("tap", {"x": 0.5, "y": 0.5}))
    expect("tap tengah -> 540,960", (tap[0]["x"], tap[0]["y"]) == (540, 960), tap[0])
    expect(
        "tap = DOWN lalu UP",
        [message["action"] for message in tap] == [0, 1],
        [message["action"] for message in tap],
    )

    swipe = control.parse_stream(
        session._control_messages(
            "swipe", {"x1": 0.1, "y1": 0.5, "x2": 0.9, "y2": 0.5, "ms": 100}
        )
    )
    expect(
        "swipe = DOWN, MOVE..., UP",
        swipe[0]["action"] == 0
        and swipe[-1]["action"] == 1
        and all(message["action"] == 2 for message in swipe[1:-1]),
        [message["action"] for message in swipe],
    )
    expect("swipe mulai di x=108", swipe[0]["x"] == 108, swipe[0]["x"])
    expect("swipe berakhir di x=972", swipe[-1]["x"] == 972, swipe[-1]["x"])

    text = control.parse_stream(session._control_messages("text", {"text": "halo dunia"}))
    expect("text terkirim utuh", text[0]["text"] == "halo dunia", text[0])

    back = control.parse_stream(session._control_messages("back", {}))
    expect(
        "back pakai BACK_OR_SCREEN_ON",
        back[0]["type"] == control.TYPE_BACK_OR_SCREEN_ON,
        back[0],
    )


def main() -> int:
    print("test_stream_pipeline (mock device)")
    test_stream_pipeline()
    print("\ntest_input_mapping (tanpa device)")
    test_input_mapping()

    print()
    if FAILURES:
        print(f"HASIL: {len(FAILURES)} GAGAL -> {', '.join(FAILURES)}")
        return 1
    print("HASIL: pipeline mock + input mapping LULUS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

