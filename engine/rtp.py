"""RTP depacketization for the iOS 27+ video stream.

pymobiledevice3 hands the iPhone display as an **RTP/HEVC** stream - the same
stream Xcode's device window uses. To feed our decoder we must unwrap RTP and
rebuild Annex-B NAL units:

* RFC 3550 - the RTP header (12 bytes + optional CSRC / extension / padding)
* RFC 7798 - HEVC payloads: single NAL, AP (type 48), FU (type 49), PACI (50)
* RFC 6184 - H.264 payloads: single NAL, STAP-A (24), FU-A (28)

Everything here is pure Python with no dependencies, so ``tests/test_rtp.py``
verifies it by round-tripping NAL units through :class:`RtpPacketizer` back into
:class:`RtpDepacketizer` - including forced fragmentation.
"""

from __future__ import annotations

ANNEX_B_START = b"\x00\x00\x00\x01"
HEVC_NAL_AP = 48
HEVC_NAL_FU = 49
HEVC_NAL_PACI = 50
H264_NAL_STAP_A = 24
H264_NAL_FU_A = 28


def strip_rtp_header(packet: bytes) -> bytes | None:
    """Return the RTP payload, or ``None`` when the packet is malformed."""
    if len(packet) < 12:
        return None
    first = packet[0]
    if first >> 6 != 2:  # RTP version must be 2
        return None
    offset = 12 + (first & 0x0F) * 4  # CSRC list
    if first & 0x10:  # header extension
        if len(packet) < offset + 4:
            return None
        extension_words = int.from_bytes(packet[offset + 2 : offset + 4], "big")
        offset += 4 + extension_words * 4
    if len(packet) < offset:
        return None
    end = len(packet)
    if first & 0x20:  # padding
        padding = packet[-1]
        if 0 < padding <= end - offset:
            end -= padding
    return packet[offset:end]


def split_annex_b(data: bytes) -> list[bytes]:
    """Split an Annex-B buffer into NAL units without start codes."""
    nals: list[bytes] = []
    position = 0
    length = len(data)
    while position < length:
        start = data.find(b"\x00\x00\x01", position)
        if start == -1:
            break
        nal_start = start + 3
        next_start = data.find(b"\x00\x00\x01", nal_start)
        if next_start == -1:
            nal = data[nal_start:]
            position = length
        else:
            # a 4-byte start code has a trailing zero that belongs to the
            # separator, not to the NAL
            nal = data[nal_start : next_start - 1] if data[next_start - 1] == 0 else data[nal_start:next_start]
            position = next_start
        if nal:
            nals.append(nal)
    return nals


def to_annex_b(nals: list[bytes]) -> bytes:
    """Join NAL units back with 4-byte start codes."""
    return b"".join(ANNEX_B_START + nal for nal in nals)


def _hevc_nal_type(payload: bytes) -> int:
    return (payload[0] >> 1) & 0x3F


def _h264_nal_type(payload: bytes) -> int:
    return payload[0] & 0x1F


class RtpDepacketizer:
    """Rebuild NAL units from a stream of RTP packets."""

    def __init__(self, codec: str = "hevc") -> None:
        if codec not in ("hevc", "h264"):
            raise ValueError(f"codec tidak didukung: {codec}")
        self.codec = codec
        self.packets = 0
        self.fragments = 0
        self._buffer: bytearray | None = None

    def push(self, packet: bytes) -> list[bytes]:
        """Feed one RTP packet; get back zero or more complete NAL units."""
        payload = strip_rtp_header(packet)
        if not payload:
            return []
        self.packets += 1
        return self._push_hevc(payload) if self.codec == "hevc" else self._push_h264(payload)

    # -- HEVC (RFC 7798) ----------------------------------------------------
    def _push_hevc(self, payload: bytes) -> list[bytes]:
        nal_type = _hevc_nal_type(payload)
        if nal_type == HEVC_NAL_AP:
            return _hevc_aggregation(payload)
        if nal_type == HEVC_NAL_FU:
            return self._fragment(payload, hevc=True)
        if nal_type == HEVC_NAL_PACI:
            return []  # not used for screen mirroring
        return [bytes(payload)]

    # -- H.264 (RFC 6184) ---------------------------------------------------
    def _push_h264(self, payload: bytes) -> list[bytes]:
        nal_type = _h264_nal_type(payload)
        if nal_type == H264_NAL_STAP_A:
            return _h264_stap_a(payload)
        if nal_type == H264_NAL_FU_A:
            return self._fragment(payload, hevc=False)
        if nal_type in (25, 26, 27):  # STAP-B / MTAP-16 / MTAP-24
            return []
        return [bytes(payload)]

    # -- fragmentation ------------------------------------------------------
    def _fragment(self, payload: bytes, hevc: bool) -> list[bytes]:
        if len(payload) < 3:
            return []
        self.fragments += 1
        if hevc:
            fu_header = payload[2]
            header = bytes([(payload[0] & 0x81) | ((fu_header & 0x3F) << 1), payload[1]])
            body = payload[3:]
        else:
            fu_header = payload[1]
            header = bytes([(payload[0] & 0xE0) | (fu_header & 0x1F)])
            body = payload[2:]

        start = bool(fu_header & 0x80)
        end = bool(fu_header & 0x40)
        if start:
            self._buffer = bytearray(header + body)
        elif self._buffer is not None:
            self._buffer += body
        else:
            return []
        if end and self._buffer is not None:
            nal = bytes(self._buffer)
            self._buffer = None
            return [nal]
        return []


def _hevc_aggregation(payload: bytes) -> list[bytes]:
    nals: list[bytes] = []
    offset = 4  # 2-byte NAL header + 2-byte DONL
    while offset + 2 <= len(payload):
        size = int.from_bytes(payload[offset : offset + 2], "big")
        offset += 2
        nal = payload[offset : offset + size]
        if len(nal) != size:
            break
        nals.append(bytes(nal))
        offset += size
    return nals


def _h264_stap_a(payload: bytes) -> list[bytes]:
    nals: list[bytes] = []
    offset = 1
    while offset + 2 <= len(payload):
        size = int.from_bytes(payload[offset : offset + 2], "big")
        offset += 2
        nal = payload[offset : offset + size]
        if len(nal) != size:
            break
        nals.append(bytes(nal))
        offset += size
    return nals


def build_rtp_header(
    marker: bool, payload_type: int, sequence: int, timestamp: int, ssrc: int
) -> bytes:
    """Minimal 12-byte RTP header (no CSRC, no extension, no padding)."""
    return (
        bytes([0x80, (0x80 if marker else 0) | (payload_type & 0x7F)])
        + sequence.to_bytes(2, "big")
        + (timestamp & 0xFFFFFFFF).to_bytes(4, "big")
        + (ssrc & 0xFFFFFFFF).to_bytes(4, "big")
    )


class RtpPacketizer:
    """Wrap NAL units into RTP packets (mock + round-trip test helper)."""

    def __init__(
        self,
        codec: str = "hevc",
        payload_type: int = 96,
        ssrc: int = 0x5C0D311D,
        mtu: int = 1200,
    ) -> None:
        if codec not in ("hevc", "h264"):
            raise ValueError(f"codec tidak didukung: {codec}")
        self.codec = codec
        self.payload_type = payload_type
        self.ssrc = ssrc
        self.mtu = mtu
        self.sequence = 0

    def _packet(self, marker: bool, timestamp: int, payload: bytes) -> bytes:
        self.sequence = (self.sequence + 1) & 0xFFFF
        return build_rtp_header(
            marker, self.payload_type, self.sequence, timestamp, self.ssrc
        ) + payload

    def packetize(self, annex_b: bytes, timestamp: int = 0) -> list[bytes]:
        packets: list[bytes] = []
        for nal in split_annex_b(annex_b):
            packets.extend(self._packetize_nal(nal, timestamp))
        return packets

    def _packetize_nal(self, nal: bytes, timestamp: int) -> list[bytes]:
        header_len = 2 if self.codec == "hevc" else 1
        if header_len + len(nal) <= self.mtu:
            return [self._packet(True, timestamp, nal)]

        body_limit = max(self.mtu - (header_len + 1), 8)
        chunks = [
            nal[i : i + body_limit] for i in range(header_len, len(nal), body_limit)
        ]
        packets: list[bytes] = []
        for index, chunk in enumerate(chunks):
            first = index == 0
            last = index == len(chunks) - 1
            if self.codec == "hevc":
                nal_type = (nal[0] >> 1) & 0x3F
                indicator = bytes([(nal[0] & 0x81) | (HEVC_NAL_FU << 1), nal[1]])
                fu_header = (0x80 if first else 0) | (0x40 if last else 0) | nal_type
                payload = indicator + bytes([fu_header]) + chunk
            else:
                indicator = bytes([(nal[0] & 0xE0) | H264_NAL_FU_A])
                fu_header = (
                    (0x80 if first else 0) | (0x40 if last else 0) | (nal[0] & 0x1F)
                )
                payload = indicator + bytes([fu_header]) + chunk
            packets.append(self._packet(last, timestamp, payload))
        return packets


