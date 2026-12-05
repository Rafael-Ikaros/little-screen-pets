"""Import a ZIP of transparent PNG frames into the Studio v3 patrol clips.

Put consecutively numbered PNGs (for example, ``idle/0001.png`` or
``walk/frame_0001.png``) directly in ``idle/``, ``walk/`` and optionally
``gesture/`` at the ZIP root. Sample at 40 FPS. Export the same full canvas for
every frame, with the same origin and ground line. Draw the pet facing right
and keep idle, gesture and walk in place. The first idle frame is the canonical
standing pose. For smooth joins, author the gesture to start and end in this
pose and the walk to depart from and return to it. Studio adds travel, pauses
at the far station and flips the pose. The return trip is mirrored.

For a walk with travel already baked in, optional ``info.json`` at the ZIP root
can specify ``origin_x`` (horizontal registration point in source-canvas pixels,
default canvas center) and ``walk_travel`` (positive rightward displacement in
source-canvas pixels). The first walk frame must use the idle registration and
the last must be at the authored destination. Positions are mirrored about the
screen center and composited over a fixed Studio background.
"""

import io
import json
import re
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

from PIL import Image, ImageOps


SIDE = 240
MAX_RECORDS = 1024
BACKGROUND = (22, 26, 34, 255)
TURN_HOLD = 6
DEFAULT_TRAVEL = 40
ACTIONS = ("idle", "walk", "gesture")
EYJA_SOURCE = (
    Path(__file__).resolve().parents[2]
    / "GD32E230-LaoWang/Project/output/ark-walk-frames.rgba"
)


def build_eyja_sequence_zip(source: Path | None = None) -> bytes:
    """Export the authorized local Eyja review frames as an editable Studio ZIP."""
    source = EYJA_SOURCE if source is None else source
    canvas = (480, 480)
    frame_bytes = canvas[0] * canvas[1] * 4
    try:
        raw = source.open("rb")
    except FileNotFoundError as exc:
        raise ValueError(f"Local Eyja sample frames are missing: {source}. Upload a PNG ZIP.") from exc

    result = io.BytesIO()
    with raw, ZipFile(result, "w", ZIP_DEFLATED) as archive:
        if raw.seek(0, io.SEEK_END) != 132 * frame_bytes:
            raise ValueError(f"Expected 132 premultiplied 480x480 Eyja frames in {source}")
        raw.seek(0)
        # ark-bake.cjs starts Move at 16, returns to Relax at 92 and stops
        # applying root motion after frame 100. The foot span shifts 188 px.
        archive.writestr("info.json", json.dumps({"origin_x": 168, "walk_travel": 188}))
        for index in range(101):
            frame = Image.frombytes("RGBa", canvas, raw.read(frame_bytes)).convert("RGBA")
            png = io.BytesIO()
            frame.save(png, format="PNG")
            name = f"idle/{index:04}.png" if index < 16 else f"walk/{index - 16:04}.png"
            archive.writestr(name, png.getvalue())
    return result.getvalue()


def _members(archive: ZipFile) -> dict[str, list[ZipInfo]]:
    numbered: dict[str, dict[int, ZipInfo]] = {action: {} for action in ACTIONS}
    limits = {"idle": MAX_RECORDS - 1, "walk": MAX_RECORDS - TURN_HOLD - 2,
              "gesture": MAX_RECORDS - 2}
    for entry in archive.infolist():
        folder, _, name = entry.filename.partition("/")
        if folder not in numbered or "/" in name or not name.lower().endswith(".png"):
            continue
        match = re.search(r"([0-9]+)\.png$", name, re.IGNORECASE)
        if match is None:
            raise ValueError(f"{entry.filename}: PNG filename must end with a frame number")
        index = int(match[1])
        if index in numbered[folder]:
            raise ValueError(f"{entry.filename}: duplicate frame number {index} in {folder}/")
        numbered[folder][index] = entry

    members = {}
    for action, frames in numbered.items():
        if not frames:
            if action == "gesture":
                continue
            raise ValueError(f"The ZIP must contain numbered PNGs in {action}/ at its root")
        indices = sorted(frames)
        if len(indices) > limits[action]:
            raise ValueError(f"{action}/ supports at most {limits[action]} PNG frames")
        if indices[-1] - indices[0] + 1 != len(indices):
            raise ValueError(f"{action}/ frame numbers must be consecutive")
        members[action] = [frames[index] for index in indices]
    return members


def _png(archive: ZipFile, entry: ZipInfo) -> Image.Image:
    try:
        with archive.open(entry) as stream, Image.open(stream, formats=["PNG"]) as png:
            if getattr(png, "is_animated", False):
                raise ValueError(f"{entry.filename}: export each frame as a separate PNG")
            if "A" not in png.getbands() and "transparency" not in png.info:
                raise ValueError(f"{entry.filename}: PNG must include transparency")
            return png.convert("RGBA")
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError(f"{entry.filename}: cannot read PNG frame") from exc


def _layout(archive: ZipFile, canvas: tuple[int, int]) -> tuple[tuple[int, int], int, int, bool]:
    width, height = canvas
    try:
        config = json.loads(archive.read("info.json"))
    except KeyError:
        config = {}
    except (ValueError, UnicodeError) as exc:
        raise ValueError("info.json must contain a JSON object") from exc
    if not isinstance(config, dict):
        raise ValueError("info.json must contain a JSON object")

    origin = config.get("origin_x", width / 2)
    authored_travel = config.get("walk_travel", 0)
    if type(origin) not in (int, float) or not 0 <= origin <= width:
        raise ValueError("info.json origin_x must be within the source canvas")
    if "walk_travel" in config and (
        type(authored_travel) not in (int, float) or not 0 < authored_travel <= width - origin
    ):
        raise ValueError("info.json walk_travel must be positive and stay within the source canvas")

    if authored_travel:
        scale = min(SIDE / width, SIDE / height)
    else:
        scale = min((SIDE - DEFAULT_TRAVEL) / (2 * max(origin, width - origin)), SIDE / height)
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    travel = max(1, round(authored_travel * size[0] / width)) if authored_travel else DEFAULT_TRAVEL
    left = round((SIDE - travel) / 2 - origin * size[0] / width)
    return size, left, travel, bool(authored_travel)


def _emit_clips(archive: ZipFile, output: Path) -> dict[str, list[int]]:
    members = _members(archive)
    standing = _png(archive, members["idle"][0])
    if standing.getbbox() is None:
        raise ValueError("The first idle frame must show the standing pose")
    canvas = standing.size
    size, left, travel, baked_walk = _layout(archive, canvas)
    if baked_walk and len(members["walk"]) < 2:
        raise ValueError("A walk with baked travel must contain at least two frames")

    backdrop = Image.new("RGBA", (SIDE, SIDE), BACKGROUND)
    top = (SIDE - size[1]) // 2

    def render(frame: Image.Image, dx: int, name: str) -> tuple[bytes, bytes]:
        if frame.size != canvas:
            raise ValueError(f"{name}: all frames must use the same full canvas ({canvas[0]}x{canvas[1]})")
        sprite = frame.resize(size, Image.Resampling.LANCZOS)
        x = left + dx
        visible = sprite.getbbox()
        if visible and (visible[0] + x < 0 or visible[2] + x > SIDE):
            raise ValueError(f"{name}: the visible sprite would extend outside the screen")
        layer = Image.new("RGBA", backdrop.size)
        layer.paste(sprite, (x, top))
        rgb = Image.alpha_composite(backdrop, layer).convert("RGB")
        return rgb.tobytes(), ImageOps.mirror(rgb).tobytes()

    anchor = render(standing, 0, members["idle"][0].filename)
    settled = render(standing, travel, members["idle"][0].filename)
    clip_ids = []
    for action, clip_id in (("idle", 0), ("walk", 1), ("gesture", 5)):
        if action not in members:
            continue
        clip_ids.extend((clip_id, clip_id + 8))
        with ExitStack() as stack:
            forward, mirrored = (
                stack.enter_context((output / f"{index}.rgb").open("wb"))
                for index in (clip_id, clip_id + 8)
            )

            def write(pair: tuple[bytes, bytes]) -> None:
                forward.write(pair[0])
                mirrored.write(pair[1])

            write(anchor)
            frames = members[action]
            start = 1 if action == "idle" else 0
            for tick in range(start, len(frames)):
                dx = 0
                if action == "walk" and not baked_walk:
                    t = tick / (len(frames) - 1) if len(frames) > 1 else 0.5
                    dx = round(travel * t * t * (3 - 2 * t))
                entry = frames[tick]
                write(render(_png(archive, entry), dx, entry.filename))
            if action == "walk":
                for _ in range(TURN_HOLD):
                    write(settled)
                write((anchor[1], anchor[0]))
            else:
                write(anchor)

    route = [0, 5, 1, 8, 13, 9] if "gesture" in members else [0, 1, 8, 9]
    return {"clip_ids": sorted(clip_ids), "route": route}


def build_sequences(stage: Path, sequence_zip: bytes | None) -> dict[str, list[int]]:
    """Write numbered 240x240 RGB888 streams into an existing stage directory.

    Pass ``None`` to exercise the same ZIP importer with the local Eyja sample.
    """
    if sequence_zip is None:
        sequence_zip = build_eyja_sequence_zip()
    try:
        with ZipFile(io.BytesIO(sequence_zip)) as archive, TemporaryDirectory(dir=stage) as temp:
            output = Path(temp)
            result = _emit_clips(archive, output)
            for clip_id in result["clip_ids"]:
                name = f"{clip_id}.rgb"
                (output / name).replace(stage / name)
            if 5 not in result["clip_ids"]:
                for clip_id in (5, 13):
                    (stage / f"{clip_id}.rgb").unlink(missing_ok=True)
    except (BadZipFile, NotImplementedError, RuntimeError) as exc:
        raise ValueError(f"Cannot read the PNG sequence ZIP: {exc}") from exc
    return result
