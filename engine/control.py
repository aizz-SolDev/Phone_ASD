"""scrcpy control protocol (client -> device).

Byte layouts are taken verbatim from scrcpy's own sources:

* ``app/tests/test_control_msg_serialize.c`` (client-side test vectors)
* ``server/src/main/java/com/genymobile/scrcpy/control/ControlMessageReader.java``

Message reference (raw sizes, no padding)::

    INJECT_KEYCODE    14 B   type, action u8, keycode i32, repeat i32, metaState i32
    INJECT_TEXT       5+n B  type, length i32, utf8 bytes
    INJECT_TOUCH      32 B   type, action u8, pointerId i64, x i32, y i32,
                             screenWidth u16, screenHeight u16, pressure u16,
                             actionButton i32, buttons i32
    INJECT_SCROLL     21 B   type, x i32, y i32, screenWidth u16, screenHeight u16,
                             hScroll i16, vScroll i16, buttons i32
    BACK_OR_SCREEN_ON  2 B   type, action u8
    GET_CLIPBOARD      2 B   type, copyKey u8
    SET_CLIPBOARD     14+n B type, sequence i64, paste u8, length i32, utf8 bytes
    SET_DISPLAY_POWER  2 B   type, on u8
    <empty message>    1 B   type only
    UHID_DESTROY       3 B   type, id u16
    RESIZE_DISPLAY     5 B   type, width u16, height u16

Device -> client messages are documented in ``DeviceMessage``::

    CLIPBOARD      type, length i32, utf8 bytes
    ACK_CLIPBOARD  type, sequence i64
    UHID_OUTPUT    type, id u16, length u16, data
"""

from __future__ import annotations

import struct
from typing import BinaryIO

# --- control message types (must match ControlMessage.java) -----------------

TYPE_INJECT_KEYCODE = 0
TYPE_INJECT_TEXT = 1
TYPE_INJECT_TOUCH_EVENT = 2
TYPE_INJECT_SCROLL_EVENT = 3
TYPE_BACK_OR_SCREEN_ON = 4
TYPE_EXPAND_NOTIFICATION_PANEL = 5
TYPE_EXPAND_SETTINGS_PANEL = 6
TYPE_COLLAPSE_PANELS = 7
TYPE_GET_CLIPBOARD = 8
TYPE_SET_CLIPBOARD = 9
TYPE_SET_DISPLAY_POWER = 10
TYPE_ROTATE_DEVICE = 11
TYPE_UHID_CREATE = 12
TYPE_UHID_INPUT = 13
TYPE_UHID_DESTROY = 14
TYPE_OPEN_HARD_KEYBOARD_SETTINGS = 15
TYPE_START_APP = 16
TYPE_RESET_VIDEO = 17
TYPE_CAMERA_SET_TORCH = 18
TYPE_CAMERA_ZOOM_IN = 19
TYPE_CAMERA_ZOOM_OUT = 20
TYPE_RESIZE_DISPLAY = 21
TYPE_SCAN_FILE = 22

EMPTY_MESSAGE_TYPES = frozenset(
    {
        TYPE_EXPAND_NOTIFICATION_PANEL,
        TYPE_EXPAND_SETTINGS_PANEL,
        TYPE_COLLAPSE_PANELS,
        TYPE_ROTATE_DEVICE,
        TYPE_OPEN_HARD_KEYBOARD_SETTINGS,
        TYPE_RESET_VIDEO,
        TYPE_CAMERA_ZOOM_IN,
        TYPE_CAMERA_ZOOM_OUT,
    }
)

# --- device -> client message types ----------------------------------------

DEVICE_TYPE_CLIPBOARD = 0
DEVICE_TYPE_ACK_CLIPBOARD = 1
DEVICE_TYPE_UHID_OUTPUT = 2

# --- Android constants we actually use -------------------------------------

ACTION_DOWN = 0
ACTION_UP = 1
ACTION_MOVE = 2
ACTION_CANCEL = 3

BUTTON_PRIMARY = 1
BUTTON_SECONDARY = 2

KEY_ACTION_DOWN = 0
KEY_ACTION_UP = 1

KEYCODE = {
    "HOME": 3,
    "BACK": 4,
    "CALL": 5,
    "ENDCALL": 6,
    "VOLUME_UP": 24,
    "VOLUME_DOWN": 25,
    "POWER": 26,
    "CAMERA": 27,
    "ENTER": 66,
    "DEL": 67,
    "MENU": 82,
    "MEDIA_PLAY_PAUSE": 85,
    "MEDIA_STOP": 86,
    "MEDIA_NEXT": 87,
    "MEDIA_PREVIOUS": 88,
    "APP_SWITCH": 187,
    "WAKEUP": 224,
    "SLEEP": 223,
}

COPY_KEY_NONE = 0
COPY_KEY_COPY = 1
COPY_KEY_CUT = 2

INJECT_TEXT_MAX_LENGTH = 300

# pointer id used to inject a virtual mouse; the device ignores its value
POINTER_ID_MOUSE = -2
POINTER_ID_VIRTUAL_MOUSE = -1


# --- fixed point helpers ----------------------------------------------------


def to_u16_fixed(value: float) -> int:
    """Float 0..1 -> unsigned 16-bit fixed point (1.0 -> 0xFFFF)."""
    clamped = min(max(value, 0.0), 1.0)
    return int(round(clamped * 0xFFFF)) & 0xFFFF


def from_u16_fixed(raw: int) -> float:
    return (raw & 0xFFFF) / 0xFFFF


def to_i16_fixed_scroll(value: float) -> int:
    """Scroll amount in [-16, 16] -> signed 16-bit fixed point.

    ``ControlMessageReader`` decodes with ``i16FixedPointToFloat(v) * 16``,
    i.e. the wire range [-32767, 32767] maps back to [-16, 16].
    """
    clamped = min(max(value, -16.0), 16.0)
    return int(round(clamped / 16.0 * 32767.0))


def from_i16_fixed_scroll(raw: int) -> float:
    return struct.unpack(">h", struct.pack(">H", raw & 0xFFFF))[0] / 32767.0 * 16.0


# --- client -> device builders ---------------------------------------------


def inject_keycode(
    action: int, keycode: int, repeat: int = 0, meta_state: int = 0
) -> bytes:
    """14 bytes. Test vector: action=UP, keycode=ENTER(0x42), repeat=5, meta=0x41."""
    return struct.pack(
        ">BBiii", TYPE_INJECT_KEYCODE, action & 0xFF, keycode, repeat, meta_state
    )


def inject_text(text: str) -> bytes:
    """5 + n bytes: type, length u32, utf-8 payload (max 300 bytes)."""
    data = text.encode("utf-8")[:INJECT_TEXT_MAX_LENGTH]
    return struct.pack(">BI", TYPE_INJECT_TEXT, len(data)) + data


def inject_touch(
    action: int,
    x: int,
    y: int,
    screen_width: int,
    screen_height: int,
    pointer_id: int = POINTER_ID_MOUSE,
    pressure: float = 1.0,
    action_button: int = BUTTON_PRIMARY,
    buttons: int = BUTTON_PRIMARY,
) -> bytes:
    """32 bytes: type, action u8, pointerId i64, x i32, y i32, w u16, h u16,
    pressure u16, actionButton i32, buttons i32."""
    return struct.pack(
        ">BBqiiHHHii",
        TYPE_INJECT_TOUCH_EVENT,
        action & 0xFF,
        pointer_id,
        int(x),
        int(y),
        screen_width & 0xFFFF,
        screen_height & 0xFFFF,
        to_u16_fixed(pressure),
        action_button,
        buttons,
    )


def inject_scroll(
    x: int,
    y: int,
    screen_width: int,
    screen_height: int,
    hscroll: float = 0.0,
    vscroll: float = 0.0,
    buttons: int = 0,
) -> bytes:
    """21 bytes: type, x i32, y i32, w u16, h u16, hscroll i16, vscroll i16,
    buttons i32. Scroll values are in the [-16, 16] range."""
    return struct.pack(
        ">BiiHHhhI",
        TYPE_INJECT_SCROLL_EVENT,
        int(x),
        int(y),
        screen_width & 0xFFFF,
        screen_height & 0xFFFF,
        to_i16_fixed_scroll(hscroll),
        to_i16_fixed_scroll(vscroll),
        buttons,
    )


def back_or_screen_on(action: int = ACTION_DOWN) -> bytes:
    """2 bytes; used by the on-screen Back button and to wake the screen."""
    return struct.pack(">BB", TYPE_BACK_OR_SCREEN_ON, action & 0xFF)


def get_clipboard(copy_key: int = COPY_KEY_NONE) -> bytes:
    return struct.pack(">BB", TYPE_GET_CLIPBOARD, copy_key & 0xFF)


def set_clipboard(text: str, sequence: int = 0, paste: bool = False) -> bytes:
    data = text.encode("utf-8")
    return (
        struct.pack(">BQBI", TYPE_SET_CLIPBOARD, sequence, 1 if paste else 0, len(data))
        + data
    )


def set_display_power(on: bool) -> bytes:
    """2 bytes: turns the device screen off/on while keeping mirroring alive."""
    return struct.pack(">BB", TYPE_SET_DISPLAY_POWER, 1 if on else 0)


def empty(message_type: int) -> bytes:
    if message_type not in EMPTY_MESSAGE_TYPES:
        raise ValueError(f"bukan tipe empty message: {message_type}")
    return bytes([message_type])


def rotate_device() -> bytes:
    return empty(TYPE_ROTATE_DEVICE)


def collapse_panels() -> bytes:
    return empty(TYPE_COLLAPSE_PANELS)


def resize_display(width: int, height: int) -> bytes:
    return struct.pack(">BHH", TYPE_RESIZE_DISPLAY, width & 0xFFFF, height & 0xFFFF)


def uhid_destroy(uid: int) -> bytes:
    return struct.pack(">BH", TYPE_UHID_DESTROY, uid & 0xFFFF)


def uhid_input(uid: int, data: bytes) -> bytes:
    return struct.pack(">BHH", TYPE_UHID_INPUT, uid & 0xFFFF, len(data)) + data


def start_app(name: str) -> bytes:
    data = name.encode("utf-8")[:255]
    return struct.pack(">BB", TYPE_START_APP, len(data)) + data


def scan_file(path: str) -> bytes:
    data = path.encode("utf-8")
    return struct.pack(">BI", TYPE_SCAN_FILE, len(data)) + data


def keycode_of(name_or_code: str | int) -> int:
    """Accept ``"HOME"``, ``"KEYCODE_HOME"`` or a raw integer."""
    if isinstance(name_or_code, int):
        return name_or_code
    key = str(name_or_code).upper().removeprefix("KEYCODE_")
    if key in KEYCODE:
        return KEYCODE[key]
    raise ValueError(f"keycode tidak dikenal: {name_or_code}")


# --- device -> client ------------------------------------------------------


class DeviceMessageReader:
    """Parse ``DeviceMessage`` frames coming back on the control socket.

    Reading this socket is mandatory: when the device clipboard changes the
    server pushes a message, and an unread socket would eventually block it.
    """

    def __init__(self, sock) -> None:
        self._sock = sock

    def _read_exact(self, size: int) -> bytes:
        chunks: list[bytes] = []
        remaining = size
        while remaining > 0:
            chunk = self._sock.recv(remaining)
            if not chunk:
                raise ConnectionError("control socket ditutup device")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def read(self) -> dict | None:
        """Return one decoded message, or ``None`` on a clean close."""
        try:
            head = self._read_exact(1)
        except ConnectionError:
            return None
        msg_type = head[0]

        if msg_type == DEVICE_TYPE_CLIPBOARD:
            length = int.from_bytes(self._read_exact(4), "big")
            text = self._read_exact(length).decode("utf-8", "replace") if length else ""
            return {"type": "clipboard", "text": text}
        if msg_type == DEVICE_TYPE_ACK_CLIPBOARD:
            sequence = int.from_bytes(self._read_exact(8), "big")
            return {"type": "ack_clipboard", "sequence": sequence}
        if msg_type == DEVICE_TYPE_UHID_OUTPUT:
            uid = int.from_bytes(self._read_exact(2), "big")
            length = int.from_bytes(self._read_exact(2), "big")
            data = self._read_exact(length) if length else b""
            return {"type": "uhid_output", "id": uid, "data": data}
        return {"type": "unknown", "raw_type": msg_type}


# --- symmetric decoder (mirror of ControlMessageReader) ---------------------


class IncompleteMessage(ValueError):
    """Raised when a buffer does not yet hold a complete message."""


class _Cursor:
    """Positioned reader over a byte buffer."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def take(self, size: int) -> bytes:
        if self.pos + size > len(self.data):
            raise IncompleteMessage("buffer terlalu pendek")
        chunk = self.data[self.pos : self.pos + size]
        self.pos += size
        return chunk

    def u8(self) -> int:
        return self.take(1)[0]

    def u16(self) -> int:
        return int.from_bytes(self.take(2), "big")

    def i16(self) -> int:
        return struct.unpack(">h", self.take(2))[0]

    def i32(self) -> int:
        return struct.unpack(">i", self.take(4))[0]

    def i64(self) -> int:
        return struct.unpack(">q", self.take(8))[0]

    def u64(self) -> int:
        return int.from_bytes(self.take(8), "big")

    def string(self, size_bytes: int) -> str:
        length = int.from_bytes(self.take(size_bytes), "big")
        return self.take(length).decode("utf-8", "replace") if length else ""


def parse_message(data: bytes) -> tuple[dict, int]:
    """Decode one control message.

    Returns ``(message, consumed_bytes)``. Messages are self-delimiting, so a
    stream can be parsed by looping until the buffer is exhausted.
    """
    cursor = _Cursor(data)
    msg_type = cursor.u8()
    message: dict = {"type": msg_type}

    if msg_type == TYPE_INJECT_KEYCODE:
        message.update(
            action=cursor.u8(),
            keycode=cursor.i32(),
            repeat=cursor.i32(),
            meta_state=cursor.i32(),
        )
    elif msg_type == TYPE_INJECT_TEXT:
        message["text"] = cursor.string(4)
    elif msg_type == TYPE_INJECT_TOUCH_EVENT:
        message.update(
            action=cursor.u8(),
            pointer_id=cursor.i64(),
            x=cursor.i32(),
            y=cursor.i32(),
            screen_width=cursor.u16(),
            screen_height=cursor.u16(),
            pressure=from_u16_fixed(cursor.u16()),
            action_button=cursor.i32(),
            buttons=cursor.i32(),
        )
    elif msg_type == TYPE_INJECT_SCROLL_EVENT:
        message.update(
            x=cursor.i32(),
            y=cursor.i32(),
            screen_width=cursor.u16(),
            screen_height=cursor.u16(),
            hscroll=from_i16_fixed_scroll(cursor.i16()),
            vscroll=from_i16_fixed_scroll(cursor.i16()),
            buttons=cursor.i32(),
        )
    elif msg_type == TYPE_BACK_OR_SCREEN_ON:
        message["action"] = cursor.u8()
    elif msg_type in EMPTY_MESSAGE_TYPES:
        pass
    elif msg_type == TYPE_GET_CLIPBOARD:
        message["copy_key"] = cursor.u8()
    elif msg_type == TYPE_SET_CLIPBOARD:
        message.update(
            sequence=cursor.u64(),
            paste=bool(cursor.u8()),
            text=cursor.string(4),
        )
    elif msg_type == TYPE_SET_DISPLAY_POWER:
        message["on"] = bool(cursor.u8())
    elif msg_type == TYPE_UHID_CREATE:
        message.update(
            id=cursor.u16(),
            vendor_id=cursor.u16(),
            product_id=cursor.u16(),
            name=cursor.string(1),
        )
        length = cursor.u16()
        message["data"] = cursor.take(length)
    elif msg_type == TYPE_UHID_INPUT:
        message["id"] = cursor.u16()
        length = cursor.u16()
        message["data"] = cursor.take(length)
    elif msg_type == TYPE_UHID_DESTROY:
        message["id"] = cursor.u16()
    elif msg_type == TYPE_START_APP:
        message["name"] = cursor.string(1)
    elif msg_type == TYPE_RESIZE_DISPLAY:
        message.update(width=cursor.u16(), height=cursor.u16())
    elif msg_type == TYPE_SCAN_FILE:
        message["path"] = cursor.string(4)
    else:
        raise ValueError(f"tipe pesan tidak dikenal: {msg_type}")

    return message, cursor.pos


def parse_stream(data: bytes) -> list[dict]:
    """Decode a buffer holding zero or more back-to-back messages."""
    messages: list[dict] = []
    offset = 0
    while offset < len(data):
        message, consumed = parse_message(data[offset:])
        messages.append(message)
        offset += consumed
    return messages


