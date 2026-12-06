"""Render editable PNG sequences to 40 FPS Studio patrol clips.

A ZIP contains idle/, walk/ and optionally gesture/, directly or inside one
folder. Numbered PNGs share a transparent canvas, a ground line and a right-facing
orientation. Numbers give playback order, so gaps do not add time. The first
idle frame is the canonical standing pose for both stations.

Optional info.json alongside the action folders can specify the source frame rate
(source_fps), horizontal registration point (origin_x, defaults to canvas center)
and baked rightward displacement (walk_travel, in source-canvas pixels).
Otherwise Studio adds the patrol displacement to an in-place walk.
"""

import io
import json
import math
import re
from functools import lru_cache
from pathlib import Path
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

import numpy as np
from PIL import Image, ImageColor, ImageOps

from .demo_sequence import build_demo_sequence_zip


SIDE = 240
FPS = 40
MAX_RECORDS = 1024
BACKGROUND = (22, 26, 34)
TURN_HOLD = 6
DEFAULT_TRAVEL = 40
ACTIONS = {"idle": 0, "walk": 1, "gesture": 5}
EYJA_SOURCE = (
    Path(__file__).resolve().parents[2]
    / "GD32E230-LaoWang/Project/output/ark-walk-frames.rgba"
)
EYJA_CANVAS = (480, 480)
EYJA_FRAME_BYTES = math.prod(EYJA_CANVAS) * 4
EYJA_SOURCE_BYTES = 132 * EYJA_FRAME_BYTES


def local_eyja_source() -> Path | None:
    try:
        if EYJA_SOURCE.is_file() and EYJA_SOURCE.stat().st_size == EYJA_SOURCE_BYTES:
            return EYJA_SOURCE
    except OSError:
        pass
    return None


def build_eyja_sequence_zip(source: Path | None = None) -> bytes:
    """Export the authorized local Eyja review frames as an editable Studio ZIP."""
    source = EYJA_SOURCE if source is None else source
    try:
        raw = source.open("rb")
    except FileNotFoundError as exc:
        raise ValueError(f"Local Eyja sample frames are missing: {source}. Upload a PNG ZIP.") from exc

    result = io.BytesIO()
    with raw, ZipFile(result, "w", ZIP_DEFLATED) as archive:
        if raw.seek(0, io.SEEK_END) != EYJA_SOURCE_BYTES:
            raise ValueError(f"Expected 132 premultiplied 480x480 Eyja frames in {source}")
        raw.seek(0)
        # ark-bake.cjs starts Move at 16, returns to Relax at 92 and stops
        # applying root motion after frame 100. The foot span shifts 188 px.
        archive.writestr("info.json", json.dumps({"origin_x": 168, "walk_travel": 188}))
        for index in range(101):
            frame = Image.frombytes("RGBa", EYJA_CANVAS, raw.read(EYJA_FRAME_BYTES)).convert("RGBA")
            png = io.BytesIO()
            frame.save(png, format="PNG")
            name = f"idle/{index:04}.png" if index < 16 else f"walk/{index - 16:04}.png"
            archive.writestr(name, png.getvalue())
    return result.getvalue()


@lru_cache(maxsize=1)
def local_eyja_sequence_zip(source: Path) -> bytes:
    return build_eyja_sequence_zip(source)


def _members(archive: ZipFile) -> tuple[str, dict[str, list[ZipInfo]]]:
    roots = {}
    for entry in archive.infolist():
        parts = entry.filename.split("/")
        if (
            len(parts) not in (2, 3)
            or parts[0] == "__MACOSX"
            or parts[-2].lower() not in ACTIONS
            or not parts[-1].lower().endswith(".png")
            or parts[-1].startswith(".")
        ):
            continue
        prefix = parts[0] + "/" if len(parts) == 3 else ""
        action, name = parts[-2].lower(), parts[-1]
        match = re.search(r"([0-9]+)\.png$", name, re.IGNORECASE)
        if match is None:
            raise ValueError(f"{entry.filename}: PNG filename must end with a frame number")
        frames = roots.setdefault(prefix, {}).setdefault(action, {})
        index = int(match[1])
        if index in frames:
            raise ValueError(f"{entry.filename}: duplicate frame number {index} in {action}/")
        frames[index] = entry

    if len(roots) != 1:
        raise ValueError("The ZIP must contain one set of idle/ and walk/ folders")
    prefix, actions = next(iter(roots.items()))
    if not {"idle", "walk"} <= actions.keys():
        raise ValueError("The ZIP must contain numbered PNGs in idle/ and walk/")
    return prefix, {
        action: [frames[index] for index in sorted(frames)]
        for action, frames in actions.items()
    }


def _png(stream, name: str, require_alpha: bool = True) -> Image.Image:
    try:
        with Image.open(stream, formats=["PNG"]) as png:
            if getattr(png, "is_animated", False):
                raise ValueError(f"{name}: export each frame as a separate PNG")
            if require_alpha and "A" not in png.getbands() and "transparency" not in png.info:
                raise ValueError(f"{name}: PNG must include transparency")
            return png.convert("RGBA")
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError(f"{name}: cannot read PNG") from exc


def _read_frame(archive, entry):
    try:
        with archive.open(entry) as stream:
            return _png(stream, entry.filename)
    except (BadZipFile, NotImplementedError, RuntimeError) as exc:
        raise ValueError(f"{entry.filename}: cannot read ZIP entry: {exc}") from exc


def _config(archive, prefix):
    try:
        config = json.loads(archive.read(prefix + "info.json"))
    except KeyError:
        return {}
    except (ValueError, UnicodeError) as exc:
        raise ValueError("info.json must contain a JSON object") from exc
    if not isinstance(config, dict):
        raise ValueError("info.json must contain a JSON object")
    return config


def _value(options, key, default):
    value = options.get(key)
    return default if value is None else value


def _positive(value, key):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{key} must be a positive number")
    return value


def _hold(options, key, default):
    value = _value(options, key, default)
    if type(value) not in (int, float) or not 0 <= value < MAX_RECORDS or int(value) != value:
        raise ValueError(f"{key} must be a nonnegative frame count")
    return int(value)


def _background(options, assets, transform):
    color = _value(options, "background_color", BACKGROUND)
    if isinstance(color, str):
        color = ImageColor.getcolor(color, "RGB")
    canvas = Image.new("RGBA", (SIDE, SIDE), color)
    replacement = assets.get("background")
    if replacement is not None and transform.get("visible", True):
        image = _png(io.BytesIO(replacement), "background", require_alpha=False)
        factor = max(SIDE / image.width, SIDE / image.height) * _positive(
            transform.get("scale", 1), "background scale",
        )
        _place(
            canvas, image, (image.width / 2, image.height / 2),
            (SIDE / 2 + transform.get("dx", 0), SIDE / 2 + transform.get("dy", 0)),
            transform.get("rotation", 0), factor,
        )
    return canvas


def _place(canvas, image, pivot, target, rotation, scale=1):
    if not rotation and scale == 1:
        canvas.alpha_composite(image, tuple(round(t - p) for t, p in zip(target, pivot)))
        return
    # Invert a clockwise display-space rotation about the pivot for Pillow.
    angle = math.radians(rotation)
    cos, sin = math.cos(angle) / scale, math.sin(angle) / scale
    px, py = pivot
    tx, ty = target
    layer = image.transform(
        canvas.size, Image.Transform.AFFINE,
        (cos, sin, px - cos * tx - sin * ty, -sin, cos, py + sin * tx - cos * ty),
        Image.Resampling.BICUBIC,
    )
    canvas.alpha_composite(layer)


class SequenceScene:
    def __init__(self, archive, options, assets, transforms):
        self._archive = archive
        prefix, self._members = _members(archive)
        config = _config(archive, prefix)
        self._standing = _read_frame(archive, self._members["idle"][0])
        if self._standing.getbbox() is None:
            raise ValueError("The first idle frame must show the standing pose")
        width, height = self._standing.size
        origin = config.get("origin_x", width / 2)
        authored_travel = config.get("walk_travel", 0)
        if type(origin) not in (int, float) or not 0 <= origin <= width:
            raise ValueError("info.json origin_x must be within the source canvas")
        if "walk_travel" in config and (
            type(authored_travel) not in (int, float) or not 0 < authored_travel <= width - origin
        ):
            raise ValueError("info.json walk_travel must be positive and stay within the source canvas")
        if authored_travel and len(self._members["walk"]) < 2:
            raise ValueError("A walk with baked travel must contain at least two frames")

        travel = _value(options, "travel", None)
        if travel is not None and (type(travel) not in (int, float) or not 0 <= travel < SIDE):
            raise ValueError("travel must be at least zero and smaller than the screen width")
        if authored_travel:
            scale = min(SIDE / width, SIDE / height)
        else:
            scale = min((SIDE - DEFAULT_TRAVEL) / (2 * max(origin, width - origin)), SIDE / height)
        scale *= _positive(_value(options, "scale", 1), "scale")
        base_size = (max(1, round(width * scale)), max(1, round(height * scale)))
        self._baked_travel = authored_travel * base_size[0] / width
        default_travel = max(1, round(self._baked_travel)) if authored_travel else DEFAULT_TRAVEL
        self._travel = default_travel if travel is None else travel
        if self._travel >= SIDE:
            raise ValueError("The scaled walk exceeds the screen width; set travel or reduce scale")
        self._left = (SIDE - self._travel) / 2
        self._right = SIDE - self._left

        base_standing = self._standing.resize(base_size, Image.Resampling.LANCZOS)
        bounds = base_standing.getbbox()
        if bounds is None:
            raise ValueError("The standing pose is too small at this scale")
        self._ground = _value(options, "ground_y", (SIDE - base_size[1]) // 2 + bounds[3])
        if type(self._ground) not in (int, float) or not math.isfinite(self._ground):
            raise ValueError("ground_y must be finite")
        self._body = transforms.get("body", {})
        body_scale = _positive(self._body.get("scale", 1), "body scale")
        self._size = tuple(max(1, round(side * body_scale)) for side in base_size)
        self._origin = origin * self._size[0] / width
        self._foot_y = bounds[3] * self._size[1] / base_size[1]
        self._body_ratio = self._size[0] / base_size[0]
        self._sprite = lru_cache(maxsize=32)(self._load_sprite)

        self._before = _hold(options, "turn_before", TURN_HOLD)
        self._after = _hold(options, "turn_after", 0)
        source_fps = _positive(_value(options, "source_fps", config.get("source_fps", FPS)), "source_fps")
        play_speed = _positive(_value(options, "play_speed", 1), "play_speed")
        self._source_per_tick = source_fps * play_speed / FPS
        if not 0 < self._source_per_tick < math.inf:
            raise ValueError("source_fps and play_speed must give a finite positive playback rate")
        self._sampled = {}
        self.clips = {}
        for action, members in self._members.items():
            action_id = ACTIONS[action]
            duration = len(members) / self._source_per_tick
            extra = self._before + 1 + self._after if action == "walk" else int(action == "gesture")
            if duration >= MAX_RECORDS or max(1, round(duration)) + extra >= MAX_RECORDS:
                raise ValueError(f"{action}/ exceeds {MAX_RECORDS - 1} displayed frames at this rate")
            count = max(1, round(duration))
            self._sampled[action_id] = count
            self.clips[action_id] = self.clips[action_id + 8] = count + extra
        self.route = [0, 5, 1, 8, 13, 9] if 5 in self.clips else [0, 1, 8, 9]

        self._bg = transforms.get("background", {})
        self._backdrop = _background(options, assets, self._bg)

    def _load_sprite(self, action, index):
        if action == "idle" and index == 0:
            frame = self._standing
        else:
            entry = self._members[action][index]
            frame = _read_frame(self._archive, entry)
            if frame.size != self._standing.size:
                width, height = self._standing.size
                raise ValueError(f"{entry.filename}: all frames must use the same full canvas ({width}x{height})")
        return frame.resize(self._size, Image.Resampling.LANCZOS)

    def _pose(self, action_id, tick):
        """Return source action/index, registration X, facing, and phase at the left station."""
        count = self._sampled[action_id]
        if tick == 0:
            return "idle", 0, self._left, 1, "rest"
        if action_id == 1:
            if tick > count + self._before:
                phase = "turn" if tick == count + self._before + 1 else "rest"
                return "idle", 0, self._right, -1, phase
            if tick > count:
                return "idle", 0, self._right, 1, "pre_turn"
            members = self._members["walk"]
            index = math.floor((tick - 1) * self._source_per_tick)
            if self._baked_travel:
                # The authored destination pose must meet the standing turn pose.
                if tick == count:
                    index = len(members) - 1
                progress = index / (len(members) - 1)
            else:
                t = (tick - 1) / (count - 1) if count > 1 else (0.5 if len(members) == 1 else 1)
                progress = t * t * (3 - 2 * t)
            return "walk", index, self._left + self._travel * progress, 1, "arrival" if tick == count else "walk"
        if tick == self.clips[action_id]:
            return "idle", 0, self._left, 1, "rest"
        if action_id == 0:
            # Rotate the idle loop so that the sync key is also its last pose.
            return "idle", math.floor(tick * self._source_per_tick), self._left, 1, "rest"
        return "gesture", math.floor((tick - 1) * self._source_per_tick), self._left, 1, "gesture"

    def frame(self, clip_id, tick) -> tuple[np.ndarray, dict]:
        if clip_id not in self.clips or not 0 <= tick <= self.clips[clip_id]:
            raise ValueError(f"Unknown sequence clip or tick: {clip_id}, {tick}")
        station, action_id = divmod(clip_id, 8)
        action, index, x, facing, phase = self._pose(action_id, tick)
        if station:
            x, facing = SIDE - x, -facing

        body_x = x + facing * self._body.get("dx", 0)
        body_y = self._ground + self._body.get("dy", 0)
        origin = self._origin
        if action == "walk" and self._baked_travel:
            progress = index / (len(self._members["walk"]) - 1)
            origin += self._baked_travel * self._body_ratio * progress
            if self._travel == round(self._baked_travel) and self._body_ratio == 1:
                # Keep the original Eyja positions, including its baked easing.
                body_x += facing * (self._baked_travel - self._travel) * progress

        image = self._backdrop.copy()
        if self._body.get("visible", True):
            sprite = self._sprite(action, index)
            if facing == -1:
                sprite = ImageOps.mirror(sprite)
                origin = sprite.width - origin
            _place(image, sprite, (origin, self._foot_y), (body_x, body_y),
                   facing * self._body.get("rotation", 0))

        return np.array(image.convert("RGB")), {
            "x": x,
            "ground_y": self._ground,
            "stations": [self._left, self._right],
            "feet": [],
            "support": None,
            "pivots": {
                "body": [body_x, body_y],
                "background": [SIDE / 2 + self._bg.get("dx", 0), SIDE / 2 + self._bg.get("dy", 0)],
            },
            "max_slip_px": None,
            "facing": facing,
            "phase": phase,
        }


def make_sequences(options, source_zip_bytes_or_None, assets, transforms) -> SequenceScene:
    """Open the imported ZIP, local Eyja sample, or built-in demo."""
    source = source_zip_bytes_or_None
    if source is None:
        native = local_eyja_source()
        source = local_eyja_sequence_zip(native) if native else build_demo_sequence_zip()
    try:
        archive = ZipFile(io.BytesIO(source))
    except BadZipFile as exc:
        raise ValueError(f"Cannot read the PNG sequence ZIP: {exc}") from exc
    try:
        return SequenceScene(archive, options, assets or {}, transforms or {})
    except (BadZipFile, NotImplementedError, RuntimeError) as exc:
        archive.close()
        raise ValueError(f"Cannot read the PNG sequence ZIP: {exc}") from exc
