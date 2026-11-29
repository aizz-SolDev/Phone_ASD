"""Video elementary-stream -> JPEG transcoding for the WebView preview.

The Android path delivers a framed H.264 stream from scrcpy; the iOS/AirPlay
path delivers a raw Annex-B elementary stream that may be **H.264 or H.265
(HEVC)**. Either way the bytes are fed to PyAV, downscaled to the requested
preview width and emitted as JPEG frames the browser blits onto a canvas.
"""

from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass, field

import av
from PIL import Image

#: Annex-B NAL units start with this.
START_CODE = b"\x00\x00\x01"
#: NAL types that identify the codec: SPS/PPS/IDR for H.264, VPS/SPS/PPS for HEVC.
H264_NAL_TYPES = (0x67, 0x68, 0x65, 0x41, 0x61, 0x27, 0x28)
HEVC_NAL_TYPES = (0x40, 0x42, 0x44, 0x26, 0x02)


def detect_codec(data: bytes) -> str | None:
    """Guess ``"h264"`` / ``"hevc"`` from the first Annex-B NAL, or ``None``.

    Needed because an iPhone mirroring over AirPlay normally sends HEVC while
    scrcpy sends H.264, and the two decoders are not interchangeable.
    """
    index = data.find(START_CODE)
    while index != -1 and index + 3 < len(data):
        nal = data[index + 3]
        if nal in H264_NAL_TYPES:
            return "h264"
        if nal in HEVC_NAL_TYPES:
            return "hevc"
        index = data.find(START_CODE, index + 3)
    return None


@dataclass
class EncoderStats:
    frames_in: int = 0
    frames_out: int = 0
    dropped: int = 0
    decoder_ms: float = 0.0
    encode_ms: float = 0.0
    started_at: float = field(default_factory=time.time)

    @property
    def fps(self) -> float:
        elapsed = max(time.time() - self.started_at, 0.001)
        return self.frames_out / elapsed

    def to_dict(self, preview_width: int, quality: int) -> dict:
        return {
            "frames_in": self.frames_in,
            "frames_out": self.frames_out,
            "dropped": self.dropped,
            "decoder_ms": round(self.decoder_ms, 2),
            "encode_ms": round(self.encode_ms, 2),
            "fps": round(self.fps, 1),
            "preview_width": preview_width,
            "quality": quality,
        }


class H264ToJpeg:
    """Thread-safe elementary-stream decoder + JPEG encoder.

    Despite the historical name the codec is configurable (``h264`` or
    ``hevc``): scrcpy sends H.264, an iPhone over AirPlay usually sends HEVC.
    """

    def __init__(
        self,
        preview_width: int = 720,
        quality: int = 70,
        target_fps: int = 60,
        codec: str = "h264",
    ) -> None:
        self.codec_name = codec
        self.preview_width = max(preview_width, 160)
        self.quality = min(max(quality, 10), 95)
        self.target_fps = max(target_fps, 1)
        self.stats = EncoderStats()
        self._codec: av.CodecContext | None = None
        self._last_emit = 0.0
        self._min_interval = 1.0 / self.target_fps
        self._lock = threading.Lock()
        self.last_dimensions: tuple[int, int] = (0, 0)

    # -- configuration -------------------------------------------------------

    def configure(
        self,
        preview_width: int | None = None,
        quality: int | None = None,
        target_fps: int | None = None,
    ) -> None:
        with self._lock:
            if preview_width is not None:
                self.preview_width = max(int(preview_width), 160)
            if quality is not None:
                self.quality = min(max(int(quality), 10), 95)
            if target_fps is not None:
                self.target_fps = max(int(target_fps), 1)
                self._min_interval = 1.0 / self.target_fps

    def drop_codec(self) -> None:
        """Drop decoder state only (e.g. when a new stream session starts)."""
        with self._lock:
            self._codec = None

    def reset(self) -> None:
        """Drop decoder state and statistics (call after a stream restart)."""
        self.drop_codec()
        self.stats = EncoderStats()
        self._last_emit = 0.0

    # -- codec ---------------------------------------------------------------

    def _ensure_codec(self) -> av.CodecContext:
        if self._codec is None:
            codec = av.CodecContext.create(self.codec_name, "r")
            codec.thread_type = "AUTO"
            self._codec = codec
        return self._codec

    def feed(self, payload: bytes, keyframe: bool = False) -> bytes | None:
        """Decode one packet and return a JPEG frame (or ``None``).

        ``payload`` must be one Annex-B access unit as received from scrcpy.
        """
        with self._lock:
            codec = self._ensure_codec()
            self.stats.frames_in += 1

            decode_start = time.perf_counter()
            try:
                packets = codec.parse(payload)
            except av.error.FFmpegError:
                self._codec = None
                return None

            frames = []
            for packet in packets:
                try:
                    frames.extend(codec.decode(packet))
                except av.error.FFmpegError:
                    self._codec = None
                    return None
            self.stats.decoder_ms = (time.perf_counter() - decode_start) * 1000

            if not frames:
                return None

            now = time.time()
            if now - self._last_emit < self._min_interval:
                self.stats.dropped += len(frames)
                return None
            self._last_emit = now

            encode_start = time.perf_counter()
            frame = frames[-1]
            self.last_dimensions = (frame.width, frame.height)
            image = frame.to_image()
            if image.width > self.preview_width:
                ratio = self.preview_width / image.width
                image = image.resize(
                    (self.preview_width, max(int(image.height * ratio), 1)),
                    Image.Resampling.BILINEAR,
                )
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=self.quality, optimize=False)
            self.stats.encode_ms = (time.perf_counter() - encode_start) * 1000
            self.stats.frames_out += 1
            return buffer.getvalue()
