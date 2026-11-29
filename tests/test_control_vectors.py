"""Byte-exact tests for the scrcpy control protocol.

The ``EXACT`` vectors below are copied verbatim from scrcpy's own client test
suite (``app/tests/test_control_msg_serialize.c``). A pass here means our
serializer emits exactly the bytes scrcpy itself emits.

Run:  python tests\\test_control_vectors.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine import control as c  # noqa: E402

FAILURES: list[str] = []


def check(name: str, produced: bytes, expected: bytes) -> None:
    if produced == expected:
        print(f"  ok   {name}  ({len(produced)} B)")
        return
    FAILURES.append(name)
    print(f"  FAIL {name}")
    print(f"       expected {expected.hex(' ')}")
    print(f"       produced {produced.hex(' ')}")


def check_size(name: str, produced: bytes, size: int) -> None:
    if len(produced) == size:
        print(f"  ok   {name}  ({size} B)")
        return
    FAILURES.append(name)
    print(f"  FAIL {name}: expected {size} B, got {len(produced)} B")


def check_equal(name: str, produced, expected) -> None:
    if produced == expected:
        print(f"  ok   {name}")
        return
    FAILURES.append(name)
    print(f"  FAIL {name}: expected {expected!r}, got {produced!r}")


# --- exact vectors from scrcpy's test suite --------------------------------


def test_inject_keycode() -> None:
    produced = c.inject_keycode(
        action=c.KEY_ACTION_UP,
        keycode=c.KEYCODE["ENTER"],
        repeat=5,
        meta_state=0x41,
    )
    expected = bytes(
        [
            0x00,  # TYPE_INJECT_KEYCODE
            0x01,  # ACTION_UP
            0x00, 0x00, 0x00, 0x42,  # AKEYCODE_ENTER
            0x00, 0x00, 0x00, 0x05,  # repeat
            0x00, 0x00, 0x00, 0x41,  # META_SHIFT_ON | META_SHIFT_LEFT_ON
        ]
    )
    check("inject_keycode", produced, expected)
    check_size("inject_keycode size == 14", produced, 14)


def test_inject_text() -> None:
    produced = c.inject_text("hello, world!")
    expected = bytes([0x01, 0x00, 0x00, 0x00, 0x0D]) + b"hello, world!"
    check("inject_text", produced, expected)
    check_size("inject_text size == 18", produced, 18)


def test_inject_text_long() -> None:
    produced = c.inject_text("a" * c.INJECT_TEXT_MAX_LENGTH)
    check_size(
        "inject_text_long size == 5 + 300", produced, 5 + c.INJECT_TEXT_MAX_LENGTH
    )
    check_equal(
        "inject_text_long header",
        produced[:5],
        bytes([0x01, 0x00, 0x00, 0x01, 0x2C]),
    )


def test_inject_touch_event() -> None:
    produced = c.inject_touch(
        action=c.ACTION_DOWN,
        x=100,
        y=200,
        screen_width=1080,
        screen_height=1920,
        pointer_id=0x1234567887654321,
        pressure=1.0,
        action_button=c.BUTTON_PRIMARY,
        buttons=c.BUTTON_PRIMARY,
    )
    expected = bytes(
        [
            0x02,  # TYPE_INJECT_TOUCH_EVENT
            0x00,  # ACTION_DOWN
            0x12, 0x34, 0x56, 0x78, 0x87, 0x65, 0x43, 0x21,  # pointer id
            0x00, 0x00, 0x00, 0x64,  # x = 100
            0x00, 0x00, 0x00, 0xC8,  # y = 200
            0x04, 0x38,  # width = 1080
            0x07, 0x80,  # height = 1920
            0xFF, 0xFF,  # pressure 1.0
            0x00, 0x00, 0x00, 0x01,  # action button
            0x00, 0x00, 0x00, 0x01,  # buttons
        ]
    )
    check("inject_touch_event", produced, expected)
    check_size("inject_touch_event size == 32", produced, 32)


# --- type-only / length-only checks ----------------------------------------


def test_resize_display() -> None:
    produced = c.resize_display(1920, 1080)
    expected = bytes([0x15, 1920 >> 8, 1920 & 0xFF, 1080 >> 8, 1080 & 0xFF])
    check("resize_display", produced, expected)
    check_size("resize_display size == 5", produced, 5)


def test_scan_file() -> None:
    produced = c.scan_file("/sdcard/Download")
    expected = bytes([0x16, 0x00, 0x00, 0x00, 0x10]) + b"/sdcard/Download"
    check("scan_file", produced, expected)
    check_size("scan_file size == 21", produced, 21)


def test_simple_messages() -> None:
    check("rotate_device", c.rotate_device(), bytes([0x0B]))
    check("collapse_panels", c.collapse_panels(), bytes([0x07]))
    check(
        "expand_notification_panel",
        c.empty(c.TYPE_EXPAND_NOTIFICATION_PANEL),
        bytes([0x05]),
    )
    check("set_display_power(false)", c.set_display_power(False), bytes([0x0A, 0x00]))
    check("set_display_power(true)", c.set_display_power(True), bytes([0x0A, 0x01]))
    check(
        "back_or_screen_on(DOWN)", c.back_or_screen_on(c.ACTION_DOWN), bytes([0x04, 0x00])
    )
    check("get_clipboard", c.get_clipboard(), bytes([0x08, 0x00]))
    check("uhid_destroy", c.uhid_destroy(3), bytes([0x0E, 0x00, 0x03]))


def test_scroll_size() -> None:
    produced = c.inject_scroll(
        x=100,
        y=200,
        screen_width=1080,
        screen_height=1920,
        hscroll=0.0,
        vscroll=1.0,
        buttons=0,
    )
    check_size("inject_scroll size == 21", produced, 21)
    # header: type(1) x(4) y(4) w(2) h(2) hscroll(2) -> vscroll sits at 15..16
    # vscroll 1.0 inside [-16, 16] -> round(1/16 * 32767) = 2048 = 0x0800
    check("inject_scroll vscroll encoding", produced[15:17], bytes([0x08, 0x00]))
    check_equal("inject_scroll buttons", produced[17:21], bytes(4))


def test_set_clipboard_size() -> None:
    produced = c.set_clipboard("halo", sequence=7, paste=True)
    # type(1) + sequence(8) + paste(1) + length(4) + 4 utf-8 bytes = 18
    check_size("set_clipboard size == 14 + 4", produced, 14 + 4)
    check(
        "set_clipboard header",
        produced[:9],
        bytes([0x09]) + (7).to_bytes(8, "big"),
    )
    check_equal("set_clipboard paste flag", produced[9], 1)


def test_keycode_lookup() -> None:
    check_equal("keycode_of HOME", c.keycode_of("HOME"), 3)
    check_equal("keycode_of KEYCODE_APP_SWITCH", c.keycode_of("KEYCODE_APP_SWITCH"), 187)
    check_equal("keycode_of int", c.keycode_of(26), 26)


# --- round trip through our own decoder ------------------------------------


def test_round_trip() -> None:
    cases: list[tuple[str, bytes, dict]] = [
        (
            "keycode",
            c.inject_keycode(c.KEY_ACTION_DOWN, c.KEYCODE["HOME"]),
            {"action": 0, "keycode": 3, "repeat": 0, "meta_state": 0},
        ),
        (
            "touch",
            c.inject_touch(c.ACTION_DOWN, 540, 960, 1080, 1920),
            {
                "action": 0,
                "pointer_id": c.POINTER_ID_MOUSE,
                "x": 540,
                "y": 960,
                "screen_width": 1080,
                "screen_height": 1920,
                "action_button": 1,
                "buttons": 1,
            },
        ),
        ("text", c.inject_text("hai"), {"text": "hai"}),
        ("display_power", c.set_display_power(True), {"on": True}),
        ("resize", c.resize_display(1080, 1920), {"width": 1080, "height": 1920}),
        ("scroll", c.inject_scroll(10, 20, 1080, 1920, vscroll=1.0), {"x": 10, "y": 20}),
    ]
    for name, payload, expected_fields in cases:
        message, consumed = c.parse_message(payload)
        check_equal(f"round_trip {name} consumed", consumed, len(payload))
        for key, value in expected_fields.items():
            check_equal(f"round_trip {name}.{key}", message[key], value)

    stream = c.rotate_device() + c.rotate_device() + c.collapse_panels()
    check_equal("round_trip stream length", len(c.parse_stream(stream)), 3)


def main() -> int:
    tests = [
        test_inject_keycode,
        test_inject_text,
        test_inject_text_long,
        test_inject_touch_event,
        test_resize_display,
        test_scan_file,
        test_simple_messages,
        test_scroll_size,
        test_set_clipboard_size,
        test_keycode_lookup,
        test_round_trip,
    ]
    for test in tests:
        print(f"\n{test.__name__}")
        test()

    print()
    if FAILURES:
        print(f"HASIL: {len(FAILURES)} GAGAL -> {', '.join(FAILURES)}")
        return 1
    print(f"HASIL: semua {len(tests)} grup tes LULUS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

