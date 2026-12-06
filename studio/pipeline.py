"""Compile a supported Studio project and preview exactly what its BIN decodes."""

import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import zlib

import numpy as np

from tools import build_patrol_pack as packer

try:
    import cv2
except ImportError:
    cv2 = None

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "firmware/output/studio"
FIRMWARE = ROOT / "firmware/images/patrol-128mhz.hex"
ACTION_NAMES = {0: "rest", 1: "walk", 5: "gesture"}


def _preview_frames(blob, directory, route, palette, events):
    total = 0
    node = 0
    previous = None
    for clip in route:
        node_id, action = divmod(clip, 8)
        if node_id != node or action not in ACTION_NAMES:
            raise ValueError(f"预览路线无法从当前站位播放片段 {clip}")
        _, count, table, _ = packer.CLIP.unpack_from(blob, directory + clip * packer.CLIP.size)
        if not 2 <= count <= 1024:
            raise ValueError(f"片段 {clip} 的帧数超出固件范围")
        events.append({"action": ACTION_NAMES[action], "clip": clip, "start": total, "frames": count - 1})
        offset, flags = packer.FRAME.unpack_from(blob, table)
        if flags != packer.KEY | 57_600:
            raise ValueError(f"片段 {clip} 缺少完整起始画面")
        pixels = np.frombuffer(blob, np.uint8, 57_600, offset).reshape(240, 240).copy()
        if previous is not None and not np.array_equal(previous, pixels):
            raise ValueError(f"片段 {clip} 的起始画面与上一段结尾不一致")
        for frame in range(1, count):
            offset, size = packer.FRAME.unpack_from(blob, table + frame * packer.FRAME.size)
            if size:
                packer.decode_delta(blob[offset:offset + size], pixels)
            yield palette[pixels]
        total += count - 1
        previous = pixels
        if action == 1:
            node ^= 1


def _write_opencv_preview(path, frames, events):
    video = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"VP90"), 40, (240, 240))
    if not video.isOpened():
        raise RuntimeError("缺少支持 VP9/WebM 的 OpenCV 视频编码器")

    try:
        for frame in frames:
            video.write(frame)
    finally:
        video.release()

    cap = cv2.VideoCapture(str(path))
    pts = []
    try:
        if cap.get(cv2.CAP_PROP_FPS) != 40:
            raise ValueError("视频未以 40 FPS 编码")
        while cap.grab():
            pts.append(cap.get(cv2.CAP_PROP_POS_MSEC))
    finally:
        cap.release()
    if len(pts) != sum(event["frames"] for event in events) or not np.allclose(np.diff(pts), 25):
        raise ValueError("视频帧数或 25 ms 时间戳间隔校验失败")


def write_preview(package, route):
    blob = package.read_bytes()
    header = packer.HEADER.unpack_from(blob)
    if header[:7] != (b"EYJADLT1", 3, 240, 240, 40, 6, 16):
        raise ValueError("预览器只能读取本原型生成的 v3 外闪包")
    _, _, width, height, _, _, _, colors, palette_offset, directory, length, crc, *_ = header
    if length != len(blob) or crc != zlib.crc32(blob[64:]):
        raise ValueError("外闪包大小或 CRC32 校验失败")
    palette = np.frombuffer(blob, "<u2", count=colors, offset=palette_offset)
    rgb = packer.expanded_rgb(palette).astype(np.uint8)
    events = []
    path = package.with_name("preview.webm")
    if cv2 is None:
        from .preview_webm import write_vp8_webm

        frames = _preview_frames(blob, directory, route, rgb, events)
        with TemporaryDirectory(prefix="preview-", dir=path.parent) as folder:
            preview = Path(folder) / path.name
            with preview.open("wb") as stream:
                write_vp8_webm(stream, frames, (width, height))
            preview.replace(path)
    else:
        bgr = rgb[:, ::-1].copy()
        frames = _preview_frames(blob, directory, route, bgr, events)
        _write_opencv_preview(path, frames, events)
    total = sum(event["frames"] for event in events)
    return {"frames": total, "fps": 40, "seconds": total / 40, "events": events}


def make_scene(preset, options, assets, sequences, transforms):
    if preset == "ikaros":
        from .ikaros import make_ikaros

        return make_ikaros(options, assets, transforms)
    from .sequences import make_sequences

    return make_sequences(options, sequences, assets, transforms)


def bake_scene(stage, scene):
    motion = {}
    for clip, count in sorted(scene.clips.items()):
        if not 1 <= count < 1024:
            raise ValueError(f"片段 {clip} 有 {count} 帧，支持范围为 1–1023 帧")
        spans = []
        max_slip = None
        with (stage / f"{clip}.rgb").open("wb") as stream:
            for tick in range(count + 1):
                pixels, meta = scene.frame(clip, tick)
                if pixels.shape != (240, 240, 3) or pixels.dtype != np.uint8:
                    raise ValueError(f"片段 {clip} 需要 240 × 240 RGB888")
                stream.write(pixels.tobytes())
                if tick == 0:
                    continue
                phase = meta.get("phase") or ACTION_NAMES[clip % 8]
                if not spans or spans[-1]["phase"] != phase:
                    spans.append({"phase": phase, "start": tick - 1, "frames": 0})
                spans[-1]["frames"] += 1
                slip = meta.get("max_slip_px")
                if slip is not None:
                    max_slip = max(max_slip or 0.0, float(slip))
        motion[clip] = {"phases": spans, "max_slip_px": max_slip}
    return motion


def export(destination, preset, options, assets=None, sequences=None, progress=print, *, transforms=None):
    # Keep compatibility with this workspace's existing wheel cache.
    wheel_cache = ROOT.parent / "GD32E230-LaoWang/.tools/patrol-lz4"
    if wheel_cache.is_dir() and str(wheel_cache) not in sys.path:
        sys.path.append(str(wheel_cache))

    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="frames-", dir=destination) as folder:
        stage = Path(folder)
        progress("正在渲染 240 × 240 动作")
        scene = make_scene(preset, options, assets or {}, sequences, transforms or {})
        motion = bake_scene(stage, scene)
        package = destination / "pet.bin"
        progress("正在压缩外闪素材并逐帧验证")
        packer.build(stage, package, release=True, clip_ids=scene.clips)

    progress("正在从外闪包解码 40 FPS 预览")
    timeline = write_preview(package, scene.route)
    packing = json.loads(package.with_suffix(".json").read_text(encoding="utf8"))
    wire = packing["lcd_spi_wire_estimate"]
    report = {
        "preset": preset,
        "options": options,
        "transforms": transforms or {},
        "replaced_parts": sorted(assets or {}),
        "imported_zip": sequences is not None,
        "player": FIRMWARE.name,
        "sha256": hashlib.sha256(package.read_bytes()).hexdigest(),
        "packing": packing,
        "motion": motion,
        **timeline,
    }
    package.with_suffix(".json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    return {"bytes": packing["bytes"], "crc32": packing["crc32_payload"],
            "max_wire_us": wire["max_us"], "max_wire_bytes": wire["max_bytes"],
            "flash_address": packing["flash_address"], "firmware": FIRMWARE.name,
            "motion": motion, **timeline}
