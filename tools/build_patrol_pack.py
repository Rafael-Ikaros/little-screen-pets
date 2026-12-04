"""Build and verify the EYJADLT1 v3 patrol pack from sixteen RGB888 streams."""
import argparse
import ctypes
import ctypes.util
import json
from pathlib import Path
import struct
import sys
import zlib

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "firmware/output/patrol-frames"
OUTPUT = ROOT / "assets/eyja/patrol/patrol.bin"
SIDE = 240
BATCH_ROWS = 6
MAX_BATCH = 1620
COMPRESSED = 0x8000
MIN_LZ4_SAVING = 8
CLIPS = 16
RELEASE_IDS = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 14)
FRAME_US = 25_000
KEY = 0x80000000
FLASH_OFFSET = 0x10000
LIMIT = 16 * 1024 * 1024 - FLASH_OFFSET
BRIDGE = 8
LCD_WINDOW_BYTES = 11
HEADER = struct.Struct("<8s14I")
CLIP = struct.Struct("<4I")
FRAME = struct.Struct("<2I")
LENGTHS = struct.Struct("<40H")
COLOR_WEIGHTS = np.array([2, 4, 1], dtype=np.int32)


def read_clips(source, active_ids):
    clips = {}
    for action in sorted(active_ids):
        path = source / f"{action}.rgb"
        count, remainder = divmod(path.stat().st_size, SIDE * SIDE * 3)
        if remainder or count < 2 or (count - 1) * FRAME_US > 0xFFFFFFFF:
            raise ValueError(f"{path}: invalid RGB888 stream length")
        rgb = np.memmap(path, mode="r", dtype=np.uint8, shape=(count, SIDE, SIDE, 3))
        clips[action] = rgb
    return clips


def rgb565(rgb):
    return ((rgb[..., 0].astype(np.uint16) >> 3) << 11 |
            (rgb[..., 1].astype(np.uint16) >> 2) << 5 |
            (rgb[..., 2].astype(np.uint16) >> 3))


def expanded_rgb(colors):
    r, g, b = colors >> 11, (colors >> 5) & 63, colors & 31
    return np.stack(((r << 3) | (r >> 2), (g << 2) | (g >> 4),
                     (b << 3) | (b >> 2)), axis=-1).astype(np.int32)


def build_palette(clips):
    histogram = np.zeros(65536, dtype=np.int64)
    for clip in clips:
        for start in range(0, len(clip), 32):
            histogram += np.bincount(rgb565(clip[start:start + 32]).ravel(), minlength=65536)
    colors = np.flatnonzero(histogram).astype(np.uint16)
    rgb = expanded_rgb(colors)
    weights = histogram[colors]

    def split_info(indices):
        spread = np.ptp(rgb[indices], axis=0)
        scores = spread ** 2 * COLOR_WEIGHTS
        axis = int(scores.argmax())
        return int(scores[axis]) * int(weights[indices].sum()), axis, indices

    if len(colors) <= 256:
        palette = colors
    else:
        # Split the boxes with the largest weighted color spread at their population median.
        boxes = [split_info(np.arange(len(colors)))]
        while len(boxes) < 256:
            box = max(range(len(boxes)), key=lambda i: boxes[i][0])
            _, axis, indices = boxes.pop(box)
            order = indices[np.argsort(rgb[indices, axis], kind="stable")]
            population = np.cumsum(weights[order])
            cut = int(np.searchsorted(population, (population[-1] + 1) // 2)) + 1
            cut = min(cut, len(order) - 1)
            boxes.extend((split_info(order[:cut]), split_info(order[cut:])))
        representatives = []
        for _, _, indices in boxes:
            center = np.average(rgb[indices], axis=0, weights=weights[indices])
            distances = (rgb[indices] - center) ** 2 @ COLOR_WEIGHTS
            representatives.append(colors[indices[distances.argmin()]])
        palette = np.unique(np.asarray(representatives, dtype=np.uint16))

    lookup = np.zeros(65536, dtype=np.uint8)
    palette_rgb = expanded_rgb(palette)
    total_error = 0
    for start in range(0, len(colors), 1024):
        difference = rgb[start:start + 1024, None] - palette_rgb
        errors = difference ** 2 @ COLOR_WEIGHTS
        nearest = errors.argmin(axis=1)
        stop = start + len(nearest)
        lookup[colors[start:stop]] = nearest
        total_error += int(weights[start:stop] @ errors[np.arange(len(nearest)), nearest])
    rmse = (total_error / (histogram.sum() * COLOR_WEIGHTS.sum())) ** 0.5
    return palette, lookup, float(rmse)


def row_runs(edges, bridge):
    runs = []
    for start, stop in zip(edges[::2], edges[1::2]):
        start, stop = int(start), int(stop)
        if runs and start - runs[-1][1] <= bridge:
            runs[-1] = (runs[-1][0], stop)
        else:
            runs.append((start, stop))
    return runs


def encode_lz4_block(raw):
    """Greedy LZ4 block encoder for hosts without a native library."""
    def emit_length(extra):
        while extra >= 255:
            block.append(255)
            extra -= 255
        block.append(extra)

    block = bytearray()
    positions = {}
    anchor = cursor = 0
    # LZ4 requires five trailing literals and the last match to start at
    # least twelve bytes before the end of the uncompressed block.
    while cursor <= len(raw) - 12:
        word = raw[cursor:cursor + 4]
        match = positions.get(word)
        positions[word] = cursor
        if match is None:
            cursor += 1
            continue
        length = 4
        while cursor + length < len(raw) - 5 and raw[match + length] == raw[cursor + length]:
            length += 1
        literals = cursor - anchor
        match_code = length - 4
        block.append(min(literals, 15) << 4 | min(match_code, 15))
        if literals >= 15:
            emit_length(literals - 15)
        block.extend(raw[anchor:cursor])
        block.extend(struct.pack("<H", cursor - match))
        if match_code >= 15:
            emit_length(match_code - 15)
        cursor += length
        anchor = cursor

    literals = len(raw) - anchor
    block.append(min(literals, 15) << 4)
    if literals >= 15:
        emit_length(literals - 15)
    block.extend(raw[anchor:])
    return bytes(block)


def lz4_encoder():
    try:
        from lz4 import block
    except ImportError:
        pass
    else:
        return lambda raw: block.compress(raw, store_size=False), "python-lz4"

    library = ctypes.util.find_library("lz4")
    if library:
        try:
            compress = ctypes.CDLL(library).LZ4_compress_default
        except (OSError, AttributeError):
            pass
        else:
            compress.argtypes = (ctypes.c_char_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int)
            compress.restype = ctypes.c_int
            buffer = ctypes.create_string_buffer(MAX_BATCH)

            def native(raw):
                size = compress(raw, buffer, len(raw), len(buffer))
                return buffer.raw[:size]

            return native, "liblz4"
    return encode_lz4_block, "python-fallback"


def decode_lz4_block(block):
    cursor = 0
    output = bytearray()

    def read_length(length):
        nonlocal cursor
        if length == 15:
            while cursor < len(block):
                extra = block[cursor]
                cursor += 1
                length += extra
                if extra < 255:
                    return length
            raise ValueError("Truncated LZ4 length")
        return length

    while cursor < len(block):
        token = block[cursor]
        cursor += 1
        literals = read_length(token >> 4)
        if cursor + literals > len(block) or len(output) + literals > MAX_BATCH:
            raise ValueError("Invalid LZ4 literals")
        output.extend(block[cursor:cursor + literals])
        cursor += literals
        if cursor == len(block):
            return output
        if cursor + 2 > len(block):
            raise ValueError("Truncated LZ4 offset")
        offset, = struct.unpack_from("<H", block, cursor)
        cursor += 2
        length = read_length(token & 15) + 4
        if not 1 <= offset <= len(output) or len(output) + length > MAX_BATCH:
            raise ValueError("Invalid LZ4 match")
        # Repeat the source bytes when an overlapping match references its own output.
        match = output[-offset:]
        output.extend((match * ((length + offset - 1) // offset))[:length])
    raise ValueError("Missing final LZ4 sequence")


def encode_delta(current, previous, compress=None, bridge=BRIDGE):
    changed = current != previous
    if not changed.any():
        return b""
    transitions = np.diff(changed, axis=1, prepend=False, append=False)
    blocks = []
    lengths = []
    for start in range(0, SIDE, BATCH_ROWS):
        batch = transitions[start:start + BATCH_ROWS]
        if not batch.any():
            lengths.append(0)
            continue
        rows = [row_runs(np.flatnonzero(row), bridge) for row in batch]
        costs = [sum(2 + right - left for left, right in row) for row in rows]
        size = BATCH_ROWS + sum(costs)
        if size > MAX_BATCH:
            # Collapse the rows that save the most payload first. Six single
            # spans always fit, even when each covers the full 240 pixels.
            savings = [cost - (2 + row[-1][1] - row[0][0]) if row else 0
                       for row, cost in zip(rows, costs)]
            for y in sorted(range(BATCH_ROWS), key=savings.__getitem__, reverse=True):
                if size <= MAX_BATCH:
                    break
                rows[y] = [(rows[y][0][0], rows[y][-1][1])]
                size -= savings[y]
        block = bytearray()
        for y, row in enumerate(rows, start):
            block.append(len(row))
            for left, right in row:
                block.extend((left, right - left))
                block.extend(current[y, left:right].tobytes())
        if len(block) != size or size > MAX_BATCH:
            raise AssertionError("Invalid encoded batch size")
        packed = compress(bytes(block)) if compress and size > MIN_LZ4_SAVING else b""
        if packed and size - len(packed) >= MIN_LZ4_SAVING:
            lengths.append(COMPRESSED | len(packed))
            blocks.append(packed)
        else:
            lengths.append(size)
            blocks.append(block)
    return LENGTHS.pack(*lengths) + b"".join(blocks)


def decode_delta(payload, image):
    if not payload:
        return 0, 0, 0, 0, 0
    cursor = LENGTHS.size
    pixels = windows = largest_batch = compressed = saved = 0
    for batch, entry in enumerate(LENGTHS.unpack_from(payload)):
        if not entry:
            continue
        size = entry & (COMPRESSED - 1)
        if not 1 <= size <= MAX_BATCH or cursor + size > len(payload):
            raise ValueError("Invalid stored batch length")
        block = payload[cursor:cursor + size]
        cursor += size
        if entry & COMPRESSED:
            block = decode_lz4_block(block)
            if len(block) - size < MIN_LZ4_SAVING:
                raise ValueError("Compressed batch savings below threshold")
            compressed += 1
            saved += len(block) - size
        if not BATCH_ROWS <= len(block) <= MAX_BATCH:
            raise ValueError("Invalid decoded batch length")
        largest_batch = max(largest_batch, len(block))
        position = 0
        for y in range(batch * BATCH_ROWS, (batch + 1) * BATCH_ROWS):
            if position >= len(block):
                raise ValueError("Missing run count")
            count = block[position]
            position += 1
            previous_end = 0
            for _ in range(count):
                if position + 2 > len(block):
                    raise ValueError("Truncated run header")
                x, length = block[position:position + 2]
                position += 2
                if not length or x < previous_end or x + length > SIDE or position + length > len(block):
                    raise ValueError("Invalid run")
                image[y, x:x + length] = np.frombuffer(block[position:position + length], dtype=np.uint8)
                position += length
                previous_end = x + length
                pixels += length
                windows += 1
        if position != len(block):
            raise ValueError("Unexpected batch bytes")
    if cursor != len(payload):
        raise ValueError("Unexpected delta bytes")
    return pixels, windows, largest_batch, compressed, saved


def verify_pack(pack, clips, lookup, lcd_spi_hz):
    (magic, version, width, height, fps, rows, count, colors, palette_offset,
     clip_offset, size, crc, *reserved) = HEADER.unpack_from(pack)
    if ((magic, version, width, height, fps, rows, count) !=
            (b"EYJADLT1", 3, SIDE, SIDE, 40, BATCH_ROWS, CLIPS) or
            not 1 <= colors <= 256 or (palette_offset, clip_offset, size) !=
            (64, 576, len(pack)) or any(reserved) or zlib.crc32(pack[64:]) != crc):
        raise ValueError("Invalid patrol header")

    def wire_us(wire_bytes):
        return round(wire_bytes * 8_000_000 / lcd_spi_hz, 1)

    reports = []
    table_end = clip_offset + CLIPS * CLIP.size
    data_start = table_end + sum(len(clip) * FRAME.size for clip in clips.values())
    seen = set()
    for action in range(CLIPS):
        clip = clips.get(action)
        node, gesture = divmod(action, 8)
        end_node = 1 - node if gesture == 1 else node
        clip_id, count, table_offset, duration = CLIP.unpack_from(pack, clip_offset + action * CLIP.size)
        if clip is None:
            if (clip_id, count, table_offset, duration) != (action, 0, 0, 0):
                raise ValueError(f"Invalid directory for omitted clip {action}")
            continue
        if (clip_id, count, table_offset, duration) != (action, len(clip), table_end, (len(clip) - 1) * FRAME_US):
            raise ValueError(f"Invalid directory for clip {action}")
        table_end += count * FRAME.size
        worst_bytes = largest_batch = holds = stored = compressed_batches = compression_saved = 0
        for frame_id, rgb in enumerate(clip):
            offset, flags = FRAME.unpack_from(pack, table_offset + frame_id * FRAME.size)
            is_key = bool(flags & KEY)
            length = flags & ~KEY
            if ((frame_id == 0) != is_key or not data_start <= offset <= len(pack) - length
                    or (is_key and length != SIDE * SIDE)):
                raise ValueError(f"Invalid frame directory for clip {action}, frame {frame_id}")
            payload = memoryview(pack)[offset:offset + length]
            first_use = length and (offset, length) not in seen
            if first_use:
                seen.add((offset, length))
                stored += length
            if is_key:
                image = np.frombuffer(payload, dtype=np.uint8).reshape(SIDE, SIDE).copy()
            else:
                pixels, windows, batch_size, compressed, saved = decode_delta(payload, image)
                compressed_batches += compressed
                if first_use:
                    compression_saved += saved
                worst_bytes = max(worst_bytes, 2 * pixels + LCD_WINDOW_BYTES * windows)
                largest_batch = max(largest_batch, batch_size)
                holds += not length
            if image.max() >= colors or not np.array_equal(image, lookup[rgb565(rgb)]):
                raise ValueError(f"Round-trip mismatch at clip {action}, frame {frame_id}")
        reports.append({"clip": action, "start_node": node, "end_node": end_node,
                        "frames": count, "duration_us": duration, "hold_frames": holds,
                        "bytes": CLIP.size + count * FRAME.size + stored,
                        "max_batch_bytes": largest_batch,
                        "compressed_batches": compressed_batches,
                        "unique_batch_compression_bytes_saved": compression_saved,
                        "max_delta_lcd_wire_bytes": worst_bytes,
                        "max_delta_lcd_wire_us": wire_us(worst_bytes)})
    return reports


def release_encoder():
    local = ROOT / ".tools/patrol-lz4"
    if local.is_dir():
        sys.path.insert(0, str(local))
    try:
        from lz4 import block, __version__
    except ImportError as exc:
        raise ValueError("Release requires python-lz4==4.4.5") from exc
    finally:
        if local.is_dir():
            sys.path.pop(0)
    if __version__ != "4.4.5":
        raise ValueError("Release requires python-lz4==4.4.5")

    def compress(raw):
        return block.compress(raw, mode="high_compression", compression=12, store_size=False)

    return compress, "python-lz4 4.4.5 HC12"


def build(source=SOURCE, output=OUTPUT, lcd_spi_hz=18_000_000, compact=False,
          *, release=False, include=(), clip_ids=None):
    if release:
        active_ids = set(RELEASE_IDS if clip_ids is None else clip_ids).union(include)
        lcd_spi_hz = 32_000_000
        compact = True
        bridge = 2
        compress, backend = release_encoder()
    else:
        active_ids = range(CLIPS)
        bridge = BRIDGE
        compress, backend = lz4_encoder() if compact else (None, None)
    clips = read_clips(source, active_ids)
    anchors = [clips[action][0] for action in (0, 8)]
    for action, clip in clips.items():
        node, gesture = divmod(action, 8)
        end_node = 1 - node if gesture == 1 else node
        if not np.array_equal(clip[0], anchors[node]) or not np.array_equal(clip[-1], anchors[end_node]):
            raise ValueError(f"Clip {action}: source endpoints differ from nodes {node} and {end_node}")

    palette, lookup, rmse = build_palette(clips.values())
    clip_table = 64 + 512
    frame_table = clip_table + CLIPS * CLIP.size
    pack = bytearray(frame_table + sum(len(clip) * FRAME.size for clip in clips.values()))
    pack[64:64 + palette.nbytes] = palette.astype("<u2").tobytes()
    stored = {}
    saved = 0
    for action in range(CLIPS):
        directory = clip_table + action * CLIP.size
        clip = clips.get(action)
        if clip is None:
            CLIP.pack_into(pack, directory, action, 0, 0, 0)
            continue
        CLIP.pack_into(pack, directory,
                       action, len(clip), frame_table, (len(clip) - 1) * FRAME_US)
        previous = None
        for rgb in clip:
            current = lookup[rgb565(rgb)]
            payload = current.tobytes() if previous is None else encode_delta(current, previous, compress, bridge)
            offset = stored.get(payload, len(pack))
            if payload:
                if payload in stored:
                    saved += len(payload)
                else:
                    stored[payload] = offset
                    pack.extend(payload)
                    if len(pack) > LIMIT:
                        raise ValueError(f"Pack exceeds {LIMIT:,} bytes at clip {action}")
            FRAME.pack_into(pack, frame_table, offset, len(payload) | (KEY if previous is None else 0))
            frame_table += FRAME.size
            previous = current
    crc = zlib.crc32(pack[64:])
    HEADER.pack_into(pack, 0, b"EYJADLT1", 3, SIDE, SIDE, 40, BATCH_ROWS, CLIPS,
                     len(palette), 64, clip_table, len(pack), crc, 0, 0, 0)
    reports = verify_pack(pack, clips, lookup, lcd_spi_hz)
    worst = max(reports, key=lambda clip: clip["max_delta_lcd_wire_bytes"])
    report = {
        "format": "EYJADLT1", "version": 3, "flash_address": f"0x{FLASH_OFFSET:08X}",
        "bytes": len(pack), "flash_bytes_free": LIMIT - len(pack),
        "crc32_payload": f"{crc:08X}", "fps": 40, "batch_rows": BATCH_ROWS,
        "batch_compression": {
            "encoder": backend, "min_saving_bytes": MIN_LZ4_SAVING if compact else None,
            "compressed_batches": sum(clip["compressed_batches"] for clip in reports),
            "unique_batch_compression_bytes_saved": sum(
                clip["unique_batch_compression_bytes_saved"] for clip in reports),
        },
        "palette_colors": len(palette), "rgb565_weighted_rmse": round(rmse, 3),
        "active_clip_ids": list(clips),
        "omitted_clip_ids": [action for action in range(CLIPS) if action not in clips],
        "bridge_gap_pixels": bridge, "shared_payload_bytes_saved": saved,
        "roundtrip_checked_frames": sum(clip["frames"] for clip in reports),
        "max_batch_bytes": max(clip["max_batch_bytes"] for clip in reports),
        "lcd_spi_wire_estimate": {
            "clock_hz": lcd_spi_hz, "window_bytes": LCD_WINDOW_BYTES,
            "scope": "delta and hold frames, excluding keys, flash reads and software overhead",
            "worst_clip": worst["clip"], "max_bytes": worst["max_delta_lcd_wire_bytes"],
            "max_us": worst["max_delta_lcd_wire_us"],
        },
        "clips": reports,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(pack)
    summary = json.dumps(report, indent=2)
    output.with_suffix(".json").write_text(summary + "\n", encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=SOURCE, help="directory of numbered RGB888 streams")
    parser.add_argument("--output", type=Path, default=OUTPUT, help="output pack path")
    parser.add_argument("--lcd-spi-hz", type=int, choices=(18_000_000, 24_000_000, 32_000_000),
                        default=18_000_000, help="clock used for the LCD wire-time estimate")
    parser.add_argument("--compact", action="store_true", help="use LZ4 blocks where they save at least 8 bytes")
    parser.add_argument("--release", action="store_true", help="sparse 32 MHz release using LZ4 HC12")
    parser.add_argument("--include", type=int, choices=range(CLIPS), action="append", default=[],
                        help="add a clip to the sparse release (repeatable)")
    args = parser.parse_args()
    if args.include and not args.release:
        parser.error("--include requires --release")
    build(args.input, args.output, args.lcd_spi_hz, args.compact,
          release=args.release, include=args.include)
