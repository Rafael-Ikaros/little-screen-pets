"""Build, decode and verify EYJADLT1 v4 linear video packs for the 240×240 player."""

import argparse
from collections.abc import Callable, Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile
import zlib

import numpy as np
from PIL import Image, ImageColor, ImageOps

if __package__:
    from . import build_patrol_pack as v3
else:
    import build_patrol_pack as v3


MAGIC = b"EYJADLT1"
VERSION = 4
KEY = v3.KEY
PALETTE = 0x40000000
COMPRESSED_KEY = 0x20000000
FRAME_FLAGS = KEY | PALETTE | COMPRESSED_KEY
LOOP_SEAMLESS = 1
PALETTE_BYTES = 512
CLIP_OFFSET = v3.HEADER.size + PALETTE_BYTES
MAX_CLIPS = 18
SIDE = v3.SIDE
BATCH_PIXELS = SIDE * v3.BATCH_ROWS
STORED_BYTES = v3.MAX_BATCH + v3.MAX_BATCH // 255 + 16
KEY_PIXELS = SIDE * SIDE
LCD_SPI_HZ = 32_000_000
LIMIT = v3.LIMIT
TICK_US = 1_000_000
SCENE_CUT_MEAN_RGB = 30
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mov", ".mkv"}
IMAGE_EXTENSIONS = {".gif", ".webp", ".apng", ".png"}
Progress = Callable[[str], None]


class VideoCapacityError(ValueError):
    """The selected video cannot fit in the target NOR or the v4 duration field."""


@dataclass(frozen=True)
class DecodedVideoPack:
    fps: int
    frame_count: int
    frames: Iterator[np.ndarray]


@dataclass(frozen=True)
class _Pack:
    data: bytes
    fps: int
    flags: int
    colors: int
    clips: list[tuple[int, int]]
    data_start: int
    payload_crc: int


@dataclass
class _Frame:
    rgb565: np.ndarray
    palette: bytes
    clip: int
    index: int
    kind: str
    length: int
    lcd_bytes: int


def _progress(progress: Progress | None, message: str, index: int = 0) -> None:
    if progress is not None and index % 32 == 0:
        progress(message)


def _duration_us(frames: int, fps: int) -> int:
    return frames * TICK_US // fps


def _as_rgb(frame: _Frame) -> np.ndarray:
    return v3.expanded_rgb(frame.rgb565).astype(np.uint8)


def _read_pack(source: Path) -> _Pack:
    with Path(source).open("rb") as stream:
        data = stream.read(LIMIT + 1)
    if not v3.HEADER.size <= len(data) <= LIMIT:
        raise ValueError("Invalid v4 package size")
    (magic, version, width, height, fps, rows, count, colors, palette_offset,
     clip_offset, size, crc, flags, reserved1, reserved2) = v3.HEADER.unpack_from(data)
    if (
        (magic, version, width, height, rows) != (MAGIC, VERSION, SIDE, SIDE, v3.BATCH_ROWS)
        or not 1 <= fps <= 60 or not 1 <= count <= MAX_CLIPS
        or not 1 <= colors <= 256 or palette_offset != v3.HEADER.size
        or clip_offset != CLIP_OFFSET or size != len(data)
        or flags & ~LOOP_SEAMLESS or reserved1 or reserved2
    ):
        raise ValueError("Invalid v4 header")
    if zlib.crc32(memoryview(data)[v3.HEADER.size:]) != crc:
        raise ValueError("Invalid v4 payload CRC32")

    directory_end = CLIP_OFFSET + count * v3.CLIP.size
    if directory_end > size:
        raise ValueError("Truncated v4 clip directory")
    clips = {}
    table_ranges = []
    data_start = directory_end
    for slot in range(count):
        clip_id, frames, table, duration = v3.CLIP.unpack_from(
            data, CLIP_OFFSET + slot * v3.CLIP.size
        )
        end = table + frames * v3.FRAME.size
        if (clip_id >= count or clip_id in clips or frames < 2
                or not directory_end <= table < end <= size
                or duration != _duration_field(frames, fps)):
            raise ValueError(f"Invalid v4 clip directory entry {slot}")
        clips[clip_id] = (table, frames)
        table_ranges.append((table, end))
        data_start = max(data_start, end)
    previous_end = directory_end
    for table, end in sorted(table_ranges):
        if table < previous_end:
            raise ValueError("Overlapping v4 frame tables")
        previous_end = end
    return _Pack(data, fps, flags, colors, [clips[i] for i in range(count)], data_start, crc)


def _decode_batches(payload: memoryview, *, key: bool):
    if len(payload) < v3.LENGTHS.size:
        raise ValueError("Truncated batch table")
    cursor = v3.LENGTHS.size
    for batch, entry in enumerate(v3.LENGTHS.unpack_from(payload)):
        if not entry and not key:
            continue
        length = entry & (v3.COMPRESSED - 1)
        compressed = bool(entry & v3.COMPRESSED)
        if not 1 <= length <= STORED_BYTES or cursor + length > len(payload):
            raise ValueError("Invalid stored batch length")
        block = payload[cursor:cursor + length]
        cursor += length
        if compressed:
            block = v3.decode_lz4_block(block)
        if key and len(block) != BATCH_PIXELS:
            raise ValueError("Key batch does not decode to 1,440 indices")
        if not key and not v3.BATCH_ROWS <= len(block) <= v3.MAX_BATCH:
            raise ValueError("Invalid decoded delta batch length")
        yield batch * v3.BATCH_ROWS, block
    if cursor != len(payload):
        raise ValueError("Unexpected batch bytes")


def _decode_key(payload: memoryview, compressed: bool) -> np.ndarray:
    if not compressed:
        if len(payload) != KEY_PIXELS:
            raise ValueError("Raw key must contain 57,600 indices")
        return np.frombuffer(payload, dtype=np.uint8).reshape(SIDE, SIDE).copy()

    image = np.empty((SIDE, SIDE), dtype=np.uint8)
    for y, block in _decode_batches(payload, key=True):
        image[y:y + v3.BATCH_ROWS] = np.frombuffer(
            block, dtype=np.uint8
        ).reshape(v3.BATCH_ROWS, SIDE)
    return image


def _decode_delta(payload: memoryview, image: np.ndarray) -> tuple[int, int]:
    pixels = windows = 0
    for y, block in _decode_batches(payload, key=False):
        cursor = 0
        for row in image[y:y + v3.BATCH_ROWS]:
            if cursor == len(block):
                raise ValueError("Missing delta run count")
            count = block[cursor]
            cursor += 1
            previous_end = 0
            for _ in range(count):
                if cursor + 2 > len(block):
                    raise ValueError("Truncated delta run")
                x, length = block[cursor:cursor + 2]
                cursor += 2
                if not length or x < previous_end or x + length > SIDE or cursor + length > len(block):
                    raise ValueError("Invalid delta run")
                row[x:x + length] = np.frombuffer(block[cursor:cursor + length], dtype=np.uint8)
                cursor += length
                previous_end = x + length
                pixels += length
                windows += 1
        if cursor != len(block):
            raise ValueError("Unexpected delta run bytes")
    return pixels, windows


def _decode_frames(pack: _Pack) -> Iterator[_Frame]:
    data = memoryview(pack.data)
    palette = bytes(data[v3.HEADER.size:CLIP_OFFSET])
    colors = pack.colors
    image = None
    first_image = first_palette = None
    for clip, (table, count) in enumerate(pack.clips):
        for index in range(count):
            position = table + index * v3.FRAME.size
            offset, length_flags = v3.FRAME.unpack_from(data, position)
            length = length_flags & ~FRAME_FLAGS
            flags = length_flags & FRAME_FLAGS
            key = bool(flags & KEY)
            try:
                if (index == 0 and not key) or (flags and not key):
                    raise ValueError("Expected a key or unflagged delta/hold")
                if (length != 0 or offset != 0) and not pack.data_start <= offset <= len(data) - length:
                    raise ValueError("Frame payload is out of bounds")
                payload = data[offset:offset + length]
                if flags & PALETTE:
                    if len(payload) < PALETTE_BYTES:
                        raise ValueError("Truncated palette update")
                    palette = bytes(payload[:PALETTE_BYTES])
                    colors = 256
                    payload = payload[PALETTE_BYTES:]
                if key:
                    image = _decode_key(payload, bool(flags & COMPRESSED_KEY))
                    lcd_bytes = 2 * KEY_PIXELS + v3.LCD_WINDOW_BYTES
                    kind = "compressed_key" if flags & COMPRESSED_KEY else "raw_key"
                elif payload:
                    pixels, windows = _decode_delta(payload, image)
                    lcd_bytes = 2 * pixels + v3.LCD_WINDOW_BYTES * windows
                    kind = "delta"
                else:
                    lcd_bytes = 0
                    kind = "hold"
                if colors < 256 and image.max() >= colors:
                    raise ValueError("Frame index is outside the palette")
                rgb565 = np.frombuffer(palette, dtype="<u2")[image]
                if pack.flags & LOOP_SEAMLESS:
                    if clip == index == 0:
                        first_image, first_palette = rgb565.copy(), palette
                    if clip == len(pack.clips) - 1 and index == count - 1:
                        if palette != first_palette or not np.array_equal(rgb565, first_image):
                            raise ValueError("Seamless loop endpoints differ in screen or palette")
            except ValueError as exc:
                raise ValueError(f"Clip {clip}, frame {index}: {exc}") from exc
            yield _Frame(rgb565, palette, clip, index, kind, length, lcd_bytes)


def decode_video_pack(source: Path) -> DecodedVideoPack:
    """Validate metadata and CRC, then lazily decode each RGB888 display frame.

    The one-shot frames iterator includes holds and both loop endpoints. Frame
    layout, payload bounds and seamless endpoints are checked during iteration.
    """
    pack = _read_pack(source)
    return DecodedVideoPack(
        pack.fps, sum(count for _, count in pack.clips),
        (_as_rgb(frame) for frame in _decode_frames(pack)),
    )


def verify_video_pack(source: Path, *, progress: Progress | None = None) -> dict:
    """Independently validate an entire v4 BIN and report size and LCD wire time."""
    return _verify(_read_pack(source), progress=progress)


def _verify(
    pack: _Pack, *, expected: BinaryIO | None = None,
    reference: np.ndarray | None = None, progress: Progress | None = None,
) -> dict:
    frame_count = sum(count for _, count in pack.clips)
    frame_period_us = TICK_US / pack.fps
    counts = dict.fromkeys(("compressed_key", "raw_key", "delta", "hold"), 0)
    stored_payload = len(pack.data) - pack.data_start
    total_payload = largest_payload = max_lcd = 0
    square_error = 0
    frame_rmse_total = 0.0
    over_budget = []
    for index, frame in enumerate(_decode_frames(pack)):
        _progress(progress, f"Verifying frame {index + 1}/{frame_count}", index)
        counts[frame.kind] += 1
        total_payload += frame.length
        largest_payload = max(largest_payload, frame.length)
        max_lcd = max(max_lcd, frame.lcd_bytes)
        wire_us = frame.lcd_bytes * 8_000_000 / LCD_SPI_HZ
        if wire_us > frame_period_us:
            over_budget.append({
                "frame": index, "clip": frame.clip, "clip_frame": frame.index,
                "time_sec": index / pack.fps, "wire_us": wire_us,
            })
        if expected is not None:
            target = np.frombuffer(expected.read(2 * KEY_PIXELS), dtype="<u2")
            if not np.array_equal(frame.rgb565.ravel(), target):
                raise ValueError(f"Round-trip mismatch at clip {frame.clip}, frame {frame.index}")
        if reference is not None:
            error = _as_rgb(frame).astype(np.int32) - reference[index]
            frame_error = int(np.square(error).sum(dtype=np.int64))
            square_error += frame_error
            frame_rmse_total += math.sqrt(frame_error / (3 * KEY_PIXELS))
    report = {
        "format": MAGIC.decode("ascii"), "version": VERSION,
        "fps": pack.fps, "frames": frame_count, "frame_count": frame_count,
        "clip_count": len(pack.clips), "duration_sec": frame_count / pack.fps,
        "duration_us": _duration_us(frame_count, pack.fps),
        "seamless": bool(pack.flags & LOOP_SEAMLESS),
        "flash_address": f"0x{v3.FLASH_OFFSET:08X}", "flash_capacity_bytes": LIMIT,
        "bytes": len(pack.data), "flash_bytes_free": LIMIT - len(pack.data),
        "crc32": f"{zlib.crc32(pack.data):08X}",
        "crc32_payload": f"{pack.payload_crc:08X}",
        "frame_types": counts, "stored_payload_bytes": stored_payload,
        "mean_frame_bytes": total_payload / frame_count, "max_frame_bytes": largest_payload,
        "lcd_spi_hz": LCD_SPI_HZ, "frame_budget_us": frame_period_us,
        "max_wire_us": max_lcd * 8_000_000 / LCD_SPI_HZ,
        "over_budget_frames": len(over_budget), "over_budget_positions": over_budget,
    }
    if reference is not None:
        report["rmse"] = math.sqrt(square_error / (frame_count * KEY_PIXELS * 3))
        report["mean_frame_rmse"] = frame_rmse_total / frame_count
        report["rmse_basis"] = "RGB888 decoded vs normalized source at each encoded time"
    return report


def _duration_field(frames: int, fps: int) -> int:
    duration = _duration_us(frames, fps)
    return duration if duration <= 0xFFFFFFFF else 0


def _sequence_sort(name: str) -> tuple:
    parts = re.split(r"(\d+)", name.casefold())
    return tuple(int(part) if index % 2 else part for index, part in enumerate(parts)), name


def _fit_frame(
    frame: Image.Image, fit: str, dx: float, dy: float, scale: float, background: tuple,
) -> Image.Image:
    frame = ImageOps.exif_transpose(frame).convert("RGBA")
    width, height = frame.size
    factor = (max if fit == "cover" else min)(SIDE / width, SIDE / height) * scale
    if not math.isfinite(factor) or factor <= 0 or not math.isfinite(1 / factor):
        raise ValueError("Scale is outside the supported range")
    # Work in the fixed LCD canvas even for large zooms or pixel offsets.
    left = (SIDE - width * factor) / 2 + dx
    top = (SIDE - height * factor) / 2 + dy
    if factor != 1 or left != 0 or top != 0 or frame.size != (SIDE, SIDE):
        frame = frame.transform(
            (SIDE, SIDE), Image.Transform.AFFINE,
            (1 / factor, 0, -left / factor, 0, 1 / factor, -top / factor),
            Image.Resampling.BICUBIC,
        )
    return Image.alpha_composite(Image.new("RGBA", (SIDE, SIDE), background), frame).convert("RGB")


def _png_sequence(source: Path) -> Iterator[Image.Image]:
    if source.is_dir():
        entries = (p for p in source.iterdir() if p.is_file() and p.suffix.lower() == ".png")
        for path in sorted(entries, key=lambda p: _sequence_sort(p.name)):
            with Image.open(path, formats=["PNG"]) as frame:
                yield frame
        return

    with ZipFile(source) as archive:
        entries = [
            item for item in archive.infolist()
            if not item.is_dir() and item.filename.lower().endswith(".png")
            and "__MACOSX" not in item.filename.split("/")
        ]
        for entry in sorted(entries, key=lambda item: _sequence_sort(item.filename)):
            with archive.open(entry) as stream, Image.open(stream, formats=["PNG"]) as frame:
                yield frame


def _animated_frames(source: Path, timing: dict) -> Iterator[tuple[float, float, Image.Image]]:
    timestamp = 0.0
    with Image.open(source) as image:
        start = int(image.info.get("default_image", False))
        for index in range(start, image.n_frames):
            image.seek(index)
            image.load()
            duration_ms = image.info.get("duration")
            if not duration_ms or duration_ms < 0:
                duration_ms = 100
                timing["missing_duration_frames"] = timing.get("missing_duration_frames", 0) + 1
            duration = float(duration_ms) / 1000
            yield timestamp, duration, image.convert("RGBA")
            timestamp += duration


def _ffmpeg_frames(
    source: Path, ffmpeg: str, ffprobe: str, progress: Progress | None,
) -> Iterator[tuple[float, float | None, Image.Image]]:
    command = [
        ffprobe, "-v", "error", "-select_streams", "v:0", "-show_frames", "-show_streams",
        "-show_entries",
        "stream=width,height,duration,time_base:stream_side_data=rotation:"
        "frame=best_effort_timestamp,duration,pkt_duration",
        "-of", "json", str(source),
    ]
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as proc:
        try:
            while True:
                try:
                    metadata, diagnostic = proc.communicate(timeout=0.5 if progress else None)
                    break
                except subprocess.TimeoutExpired:
                    _progress(progress, "Reading container timestamps")
        finally:
            if proc.poll() is None:
                proc.kill()
        if proc.returncode:
            raise ValueError(f"ffprobe failed: {diagnostic.decode(errors='replace').strip()}")
    result = json.loads(metadata)
    if not result.get("streams") or not result.get("frames"):
        raise ValueError("No video frames found in container")
    video = result["streams"][0]
    width, height = video["width"], video["height"]
    time_base = Fraction(video["time_base"])
    rotation = next((s["rotation"] for s in video.get("side_data_list", ()) if "rotation" in s), 0)
    if round(float(rotation)) % 180 == 90:
        width, height = height, width

    # Keep decoded presentation order and pair every raw image with its probed PTS.
    with TemporaryFile() as errors, subprocess.Popen(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(source), "-map",
         "0:v:0", "-an", "-sn", "-vsync", "0", "-pix_fmt", "rgba", "-f", "rawvideo", "pipe:1"],
        stdout=subprocess.PIPE, stderr=errors, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as proc:
        try:
            origin = None
            frames = result["frames"]
            frame_bytes = width * height * 4
            for index, frame in enumerate(frames):
                raw = proc.stdout.read(frame_bytes)
                if len(raw) != frame_bytes:
                    raise ValueError("ffmpeg returned an incomplete raw frame")
                if "best_effort_timestamp" not in frame:
                    raise ValueError("ffprobe did not provide a presentation timestamp")
                pts = int(frame["best_effort_timestamp"])
                if origin is None:
                    origin = pts
                timestamp = float((pts - origin) * time_base)
                frame_ticks = frame.get("duration") or frame.get("pkt_duration")
                duration = float(int(frame_ticks) * time_base) if frame_ticks not in (None, "N/A") else None
                if not duration and index == len(frames) - 1 and video.get("duration") not in (None, "N/A"):
                    duration = max(0, float(video["duration"]) - timestamp)
                yield timestamp, float(duration) if duration else None, Image.frombytes("RGBA", (width, height), raw)
            if proc.stdout.read(1) or proc.wait():
                errors.seek(0)
                diagnostic = errors.read().decode(errors="replace").strip()
                raise ValueError(f"ffmpeg output did not match the probed frame timeline. {diagnostic}")
        finally:
            if proc.poll() is None:
                proc.kill()


def _cv2_frames(source: Path, timing: dict) -> Iterator[tuple[float, float | None, Image.Image]]:
    try:
        import cv2
    except ImportError as exc:
        raise ValueError(
            "Video containers require FFmpeg with ffprobe or OpenCV (cv2). "
            "Studio can also extract the frames in a browser."
        ) from exc

    capture = cv2.VideoCapture(str(source))
    try:
        if not capture.isOpened():
            raise ValueError(f"OpenCV could not open {source.name}")
        nominal = capture.get(cv2.CAP_PROP_FPS)
        interval = 1 / nominal if math.isfinite(nominal) and nominal > 0 else None
        origin = previous = 0.0
        index = 0
        while True:
            ok, frame = capture.read()
            if not ok:
                if index == 0:
                    raise ValueError(f"OpenCV found no decodable frames in {source.name}")
                break
            position = capture.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if index == 0 and math.isfinite(position):
                origin = position
            timestamp = position - origin
            if not math.isfinite(timestamp) or (index > 0 and timestamp <= previous):
                if interval is None:
                    raise ValueError("OpenCV provided neither frame timestamps nor a usable FPS")
                timing["timestamp_fallback_frames"] = timing.get("timestamp_fallback_frames", 0) + 1
                timestamp = previous + interval if index else 0.0
            yield timestamp, interval, Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            previous = timestamp
            index += 1
    finally:
        capture.release()


def _sample_timed(
    source_frames: Iterator[tuple[float, float | None, Image.Image]], fps: int,
    start: float, end: float | None, timing: dict, progress: Progress | None,
) -> Iterator[Image.Image]:
    # Sampling uses the image visible at each tick of the half-open trim.
    next_tick = 0
    pts = last_interval = 0.0
    duration = None
    image = None
    tail_policy = "sampled_at_pts"
    with closing(source_frames):
        for index, (timestamp, frame_duration, frame) in enumerate(source_frames):
            _progress(progress, f"Decoding source frame {index + 1}", index)
            if not math.isfinite(timestamp) or timestamp < pts:
                raise ValueError("Source presentation timestamps are not monotonic")
            picked = False
            while image is not None:
                time = start + next_tick / fps
                if time >= timestamp - 1e-9 or (end is not None and time >= end - 1e-9):
                    break
                yield image
                next_tick += 1
                picked = True
            if end is not None and timestamp >= end - 1e-9:
                # The endpoint itself is excluded, but preserve the final image visible inside the trim.
                if image is not None and not picked and max(start, pts) < end - 1e-9:
                    yield image
                    tail_policy = "preserved_in_extra_slot"
                timing.update(sampling="presentation_timestamps", trimmed_at_end=True,
                              final_selected_frame_policy=tail_policy)
                return
            last_interval = timestamp - pts or last_interval
            pts, duration, image = timestamp, frame_duration, frame
        if image is None:
            raise ValueError("No frames in video source")
        source_end = pts + (duration or last_interval or 1 / fps)
        last_tick = source_end if end is None else min(end, source_end)
        picked = False
        while start + next_tick / fps < last_tick - 1e-9:
            yield image
            next_tick += 1
            picked = True
        if not picked and max(start, pts) < last_tick - 1e-9:
            yield image
            tail_policy = "preserved_in_extra_slot"
    timing.update(
        sampling="presentation_timestamps", source_duration_sec=source_end,
        final_selected_frame_policy=tail_policy,
    )


def _array_frames(source: Iterable[np.ndarray]) -> Iterator[Image.Image]:
    for frame in source:
        frame = np.asarray(frame)
        if frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError("Frame iterators must yield H × W × 3 uint8 RGB arrays")
        yield Image.fromarray(frame)


def _source_frames(
    source: Path | Iterable[np.ndarray], fps: int, start: float, end: float | None,
    timing: dict, progress: Progress | None,
) -> Iterator[Image.Image]:
    if isinstance(source, (Path, str)):
        source = Path(source).resolve()
        if not source.exists():
            raise ValueError(f"Source does not exist: {source}")
        extension = source.suffix.lower()
        if source.is_dir() or extension == ".zip":
            sequence = _png_sequence(source)
            timing["decoder"] = "png_directory" if source.is_dir() else "png_zip"
        elif extension in IMAGE_EXTENSIONS:
            timing["decoder"] = "pillow_animation"
            yield from _sample_timed(_animated_frames(source, timing), fps, start, end, timing, progress)
            return
        elif extension in VIDEO_EXTENSIONS:
            ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
            if ffmpeg and ffprobe:
                timed = _ffmpeg_frames(source, ffmpeg, ffprobe, progress)
                timing["decoder"] = "ffmpeg"
            else:
                timed = _cv2_frames(source, timing)
                timing["decoder"] = "opencv"
            yield from _sample_timed(timed, fps, start, end, timing, progress)
            return
        else:
            raise ValueError("Expected a PNG directory/ZIP, GIF, WebP, APNG, MP4, WebM, MOV or MKV")
    else:
        timing["decoder"] = "rgb888_iterable"
        sequence = _array_frames(source)

    # Frame i in a discrete sequence already occupies time i/fps: no resampling.
    timing["sampling"] = "one_frame_per_image"
    with closing(sequence):
        for index, image in enumerate(sequence):
            _progress(progress, f"Decoding source frame {index + 1}", index)
            if end is not None and index / fps >= end - 1e-9:
                timing["trimmed_at_end"] = True
                return
            if index / fps >= start - 1e-9:
                yield image


def _check_capacity(size: int, frame: int, fps: int, threshold: int) -> None:
    if size > LIMIT:
        options = "shorten the clip or lower FPS"
        if threshold < 4:
            options += " or increase the delta threshold (0–4)"
        raise VideoCapacityError(
            f"Video exceeds NOR capacity ({size:,} > {LIMIT:,} bytes) at "
            f"frame {frame} ({frame / fps:.3f} s, zero-based); {options}."
        )


def _scene_ranges(frames: np.ndarray, mode: str, progress: Progress | None) -> list[int]:
    _progress(progress, f"Analyzing scenes ({mode})")
    cuts = [0]
    if mode == "adaptive":
        previous = frames[0, ::4, ::4].astype(np.int16)
        for index in range(1, len(frames)):
            _progress(progress, f"Analyzing scene at frame {index + 1}/{len(frames)}", index)
            current = frames[index, ::4, ::4].astype(np.int16)
            if np.abs(current - previous).mean() >= SCENE_CUT_MEAN_RGB:
                cuts.append(index)
            previous = current
    return cuts + [len(frames)]


def _palette_for_scene(frames: np.ndarray, start: int, end: int, progress: Progress | None):
    def chunks():
        for offset in range(start, end, 32):
            _progress(progress, f"Analyzing palette for frames {offset + 1}–{min(offset + 32, end)}")
            yield frames[offset:min(offset + 32, end)]

    palette, lookup, _ = v3.build_palette(chunks())
    return palette.astype("<u2").tobytes().ljust(PALETTE_BYTES, b"\0"), lookup, len(palette)


def _compression():
    try:
        from lz4 import block
    except ImportError:
        compress, backend = v3.lz4_encoder()
    else:
        def compress(raw):
            return block.compress(raw, mode="high_compression", compression=12, store_size=False)

        backend = "python-lz4 HC12"
    return lru_cache(maxsize=512)(compress), backend


def _encode_key(current: np.ndarray, compress) -> tuple[bytes, int]:
    lengths = []
    blocks = []
    raw = current.tobytes()
    for start in range(0, len(raw), BATCH_PIXELS):
        batch = raw[start:start + BATCH_PIXELS]
        packed = compress(batch)
        if packed and len(batch) - len(packed) >= v3.MIN_LZ4_SAVING:
            lengths.append(v3.COMPRESSED | len(packed))
            blocks.append(packed)
        else:
            lengths.append(len(batch))
            blocks.append(batch)
    if v3.LENGTHS.size + sum(map(len, blocks)) < len(raw):
        return v3.LENGTHS.pack(*lengths) + b"".join(blocks), KEY | COMPRESSED_KEY
    return raw, KEY


def _choose_frame(
    target: np.ndarray, indices: np.ndarray, previous: np.ndarray, compress, fps: int,
) -> tuple[bytes, int, np.ndarray]:
    delta = v3.encode_delta(indices, previous, compress, bridge=2)
    if not delta:
        return delta, 0, indices

    key, flags = _encode_key(target, compress)
    test_image = previous.copy()
    pixels, windows, *_ = v3.decode_delta(delta, test_image)
    delta_wire = 2 * pixels + v3.LCD_WINDOW_BYTES * windows
    key_wire = 2 * KEY_PIXELS + v3.LCD_WINDOW_BYTES
    budget = LCD_SPI_HZ / (8 * fps)

    def rank(wire, size):
        return (wire > budget, size if wire <= budget else wire, wire if wire <= budget else size)

    if rank(key_wire, len(key)) < rank(delta_wire, len(delta)):
        return key, flags, target
    return delta, 0, indices


def _spool_rgb(
    stream: BinaryIO, source: Path | Iterable[np.ndarray], fps: int, fit: str, dx: float,
    dy: float, scale: float, background: tuple, start_sec: float, end_sec: float | None,
    threshold: int, timing: dict, progress: Progress | None,
) -> int:
    _progress(progress, "Decoding video source")
    frames = _source_frames(source, fps, start_sec, end_sec, timing, progress)
    count = 0
    with closing(frames):
        for image in frames:
            _progress(progress, f"Preparing output frame {count + 1}", count)
            minimum = CLIP_OFFSET + v3.CLIP.size + (count + 1) * v3.FRAME.size
            _check_capacity(minimum, count, fps, threshold)
            normalized = _fit_frame(image, fit, dx, dy, scale, background)
            stream.write(normalized.tobytes())
            count += 1
    if count < 2:
        raise ValueError("A v4 clip needs at least two frames. Use a longer selection or a higher FPS.")
    return count


def _encode(
    frames: np.ndarray, mode: str, fps: int, threshold: int, seamless: bool,
    expected: BinaryIO, progress: Progress | None,
) -> tuple[bytearray, dict]:
    count = len(frames)
    cuts = _scene_ranges(frames, mode, progress)
    same_endpoints = seamless and np.array_equal(frames[0], frames[-1])
    header_palette, first_lookup, initial_colors = _palette_for_scene(frames, cuts[0], cuts[1], progress)
    frame_table = CLIP_OFFSET + v3.CLIP.size
    pack = bytearray(frame_table + count * v3.FRAME.size)
    pack[v3.HEADER.size:CLIP_OFFSET] = header_palette
    v3.CLIP.pack_into(pack, CLIP_OFFSET, 0, count, frame_table, _duration_field(count, fps))
    stored = {}
    compress, backend = _compression()
    active_palette = header_palette
    previous = previous_rgb = None
    warnings = []
    _progress(progress, "Encoding video frames")
    for scene, (start, end) in enumerate(zip(cuts, cuts[1:])):
        if scene == 0:
            palette, lookup = header_palette, first_lookup
        else:
            palette, lookup, _ = _palette_for_scene(frames, start, end, progress)
        for index in range(start, end):
            _progress(progress, f"Encoding frame {index + 1}/{count}", index)
            rgb = frames[index]
            closing_loop = same_endpoints and index == count - 1
            frame_palette = header_palette if closing_loop else palette
            frame_lookup = first_lookup if closing_loop else lookup
            update_palette = frame_palette != active_palette or (index == 0 and mode == "adaptive")
            force_key = index == start or update_palette

            if not force_key and not closing_loop and np.array_equal(rgb, frames[index - 1]):
                payload, flags, displayed = b"", 0, previous
            else:
                target = frame_lookup[v3.rgb565(rgb)]
                if force_key:
                    payload, flags = _encode_key(target, compress)
                    displayed = target
                else:
                    indices = target
                    if threshold and not closing_loop:
                        difference = np.abs(rgb.astype(np.int16) - previous_rgb)
                        quiet = (difference <= threshold).all(axis=-1)
                        indices = np.where(quiet, previous, target)
                    payload, flags, displayed = _choose_frame(target, indices, previous, compress, fps)

            if update_palette:
                payload = frame_palette + payload
                flags |= PALETTE
                active_palette = frame_palette

            position = stored.get(payload, len(pack)) if payload else 0
            if payload and payload not in stored:
                _check_capacity(len(pack) + len(payload), index, fps, threshold)
                stored[payload] = position
                pack.extend(payload)
            v3.FRAME.pack_into(pack, frame_table + index * v3.FRAME.size, position, len(payload) | flags)

            if threshold:
                if flags & KEY:
                    previous_rgb = rgb.copy()
                elif payload:
                    changed = displayed != previous
                    previous_rgb[changed] = rgb[changed]
            previous = displayed
            expected.write(np.frombuffer(active_palette, dtype="<u2")[displayed].tobytes())

    if same_endpoints:
        loop = "seamless_hold_first_slot"
    else:
        loop = "redraw_first_slot"
        if seamless:
            warnings.append(
                "Seamless loop was disabled because the normalized first and last frames "
                "differ. The complete sequence is retained and frame 0 is redrawn on wrap."
            )
    colors = 256 if mode == "adaptive" else initial_colors
    crc = zlib.crc32(memoryview(pack)[v3.HEADER.size:])
    v3.HEADER.pack_into(
        pack, 0, MAGIC, VERSION, SIDE, SIDE, fps, v3.BATCH_ROWS, 1, colors,
        v3.HEADER.size, CLIP_OFFSET, len(pack), crc, LOOP_SEAMLESS if same_endpoints else 0, 0, 0,
    )
    return pack, {
        "palette_mode": mode, "scenes": len(cuts) - 1, "scene_start_frames": cuts[:-1],
        "delta_threshold": threshold, "compression": backend,
        "loop": loop, "seamless_requested": seamless, "warnings": warnings,
    }


def build_video_pack(
    source: Path | Iterable[np.ndarray], output: Path, *, fps: int = 24, fit: str = "cover",
    dx: float = 0, dy: float = 0, scale: float = 1.0, background: str = "#000000",
    start_sec: float = 0.0, end_sec: float | None = None, palette_mode: str = "adaptive",
    delta_threshold: int = 0, seamless: bool = False, progress: Progress | None = None,
) -> dict:
    """Write one verified v4 BIN and return a JSON-ready report.

    For preprocessed browser PNGs pass the supplied FPS and default crop/time
    parameters. A progress callback may raise to cancel before publication.
    """
    if not isinstance(fps, int) or isinstance(fps, bool) or not 1 <= fps <= 60:
        raise ValueError("FPS must be an integer from 1 to 60")
    if (not isinstance(delta_threshold, int) or isinstance(delta_threshold, bool)
            or not 0 <= delta_threshold <= 4):
        raise ValueError("Delta threshold must be an integer from 0 to 4")
    if fit not in ("cover", "contain") or palette_mode not in ("adaptive", "global"):
        raise ValueError("Expected cover/contain fit and adaptive/global palette")
    if not all(map(math.isfinite, (dx, dy, scale, start_sec))) or scale <= 0 or start_sec < 0:
        raise ValueError("Expected finite offsets, positive scale and a nonnegative start time")
    if end_sec is not None and (not math.isfinite(end_sec) or end_sec <= start_sec):
        raise ValueError("End time must be later than start time")
    color = ImageColor.getcolor(background, "RGB") + (255,)
    output = Path(output)
    if isinstance(source, (Path, str)) and Path(source).resolve() == output.resolve():
        raise ValueError("The video BIN cannot overwrite its input")
    output.parent.mkdir(parents=True, exist_ok=True)
    timing = {"start_sec": start_sec, "end_sec": end_sec}
    with TemporaryDirectory(prefix=".video-pack-", dir=output.parent) as directory:
        scratch = Path(directory)
        rgb_path = scratch / "source.rgb"
        with rgb_path.open("wb") as stream:
            count = _spool_rgb(
                stream, source, fps, fit, dx, dy, scale, color, start_sec, end_sec,
                delta_threshold, timing, progress,
            )
        reference = np.memmap(rgb_path, mode="r", dtype=np.uint8, shape=(count, SIDE, SIDE, 3))
        staged = scratch / "video.bin"
        try:
            with (scratch / "target.rgb565").open("w+b") as expected:
                pack, metadata = _encode(reference, palette_mode, fps, delta_threshold, seamless, expected, progress)
                staged.write_bytes(pack)
                del pack
                expected.seek(0)
                _progress(progress, "Verifying video BIN")
                report = _verify(
                    _read_pack(staged), expected=expected, reference=reference, progress=progress,
                )
        finally:
            # Explicitly release the disk mapping before TemporaryDirectory removes it on Windows.
            reference._mmap.close()
        report.update(metadata, source_timing=timing)
        if timing.get("final_selected_frame_policy") == "preserved_in_extra_slot":
            report["warnings"].append(
                "The final selected image fell between FPS ticks and was preserved in one extra slot."
            )
        if report["over_budget_frames"]:
            report["warnings"].append(
                "Some frames exceed the LCD SPI wire budget. Reduce FPS or simplify motion; "
                "a nonzero delta threshold can suppress small changes."
            )
        _progress(progress, "Video BIN verified")
        staged.replace(output)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Input video, animation, PNG directory or PNG ZIP")
    parser.add_argument("output", type=Path, nargs="?", help="Output BIN (default video.bin)")
    parser.add_argument("-o", "--output", type=Path, dest="output_option")
    parser.add_argument("--fps", type=int, default=24)
    parser.add_argument("--fit", choices=("cover", "contain"), default="cover")
    parser.add_argument("--dx", type=float, default=0)
    parser.add_argument("--dy", type=float, default=0)
    parser.add_argument("--scale", type=float, default=1)
    parser.add_argument("--background", default="#000000")
    parser.add_argument("--start-sec", "--start", type=float, default=0)
    parser.add_argument("--end-sec", "--end", type=float)
    parser.add_argument("--palette-mode", choices=("adaptive", "global"), default="adaptive")
    parser.add_argument("--delta-threshold", type=int, default=0)
    parser.add_argument("--seamless", action="store_true")
    parser.add_argument("--report", type=Path, help="Write the JSON report to this path")
    parser.add_argument("--progress", action="store_true", help="Print progress messages to stderr")
    parser.add_argument("--verify", action="store_true", help="Verify an existing v4 BIN")
    parser.add_argument("--decode-dir", type=Path, help="With --verify, also write the decoded PNG sequence")
    args = parser.parse_args(argv)
    if args.output is not None and args.output_option is not None:
        parser.error("Specify the output path only once")
    if args.decode_dir is not None and not args.verify:
        parser.error("--decode-dir requires --verify")

    progress = None
    if args.progress:
        import sys

        def progress(message: str) -> None:
            print(message, file=sys.stderr, flush=True)

    try:
        if args.verify:
            report = verify_video_pack(args.source, progress=progress)
            if args.decode_dir is not None:
                args.decode_dir.mkdir(parents=True, exist_ok=True)
                for index, rgb in enumerate(decode_video_pack(args.source).frames):
                    Image.fromarray(rgb).save(args.decode_dir / f"{index:08d}.png")
        else:
            report = build_video_pack(
                args.source, args.output_option or args.output or Path("video.bin"),
                fps=args.fps, fit=args.fit, dx=args.dx, dy=args.dy, scale=args.scale,
                background=args.background, start_sec=args.start_sec, end_sec=args.end_sec,
                palette_mode=args.palette_mode, delta_threshold=args.delta_threshold,
                seamless=args.seamless, progress=progress,
            )
        body = json.dumps(report, ensure_ascii=True, indent=2)
        if args.report is not None:
            args.report.write_text(body + "\n", encoding="utf-8")
        else:
            print(body)
    except (ValueError, OSError, BadZipFile) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
