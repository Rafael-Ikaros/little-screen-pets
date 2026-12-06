"""Render the local Ikaros patrol for the Studio stage and v3 packer."""

from functools import lru_cache
from io import BytesIO
import math
from pathlib import Path
import sys

import cv2
import numpy as np
from PIL import Image


_TOOLS = Path(__file__).resolve().parents[2] / "GD32E230-LaoWang" / "tools"
sys.path.insert(0, str(_TOOLS))
try:
    from ikaros_patrol_actor import (
        Actor, FLOOR, LEG_X, LEG_Y, SIZE, SOURCE, STANCE, STEP_PX,
        _SWING_LIFT, _SWING_PROGRESS,
    )
    from preview_ikaros_patrol import FLOOR_OFFSET, FPS, TICKS, background, ease, scene, steps
finally:
    sys.path.pop(0)


_CROPS = {
    "body": (0, 0, 664, 887),
    "ahoge": (402, 0, 664, 72),
    "far_leg": (930, 394, 1160, 856),
    "near_leg": (680, 394, 925, 856),
    "wing": (1220, 156, 1760, 840),
}
_LEGS = ("far_leg", "near_leg")
_HIP_X = (116., 126.)
_AHOGE_ROOT = (407., 72.)
_STATIONS = (89., 137.)
_OPENING_REST = 30
_RIGHT_REST = FPS - 1
_GROUND = FLOOR + FLOOR_OFFSET
_NEUTRAL = .5
_IDENTITY = (0., 0., 1., 0., True)
_LIMITS = {
    "walk_speed": (1., .6, 1.4),
    "stride": (1., .75, 1.15),
    "wing": (1., 0., 1.3),
    "wing_timing": (1., .7, 1.4),
    "left_x": (_STATIONS[0], 0., SIZE - 1.),
    "right_x": (_STATIONS[1], 0., SIZE - 1.),
    "left_dwell": (61, 0, 960),
    "right_dwell": (49, 0, 960),
    "turn_before": (16, 0, 960),
    "turn_after": (8, 0, 960),
}


@lru_cache(maxsize=1)
def _base():
    return Actor(), background()


@lru_cache(maxsize=len(_CROPS) + 1)
def default_texture(slot: str) -> bytes:
    """Return an editable, straight-alpha PNG template in slot coordinates."""
    output = BytesIO()
    if slot == "background":
        _, back = _base()
        Image.fromarray(back[..., ::-1]).save(output, format="PNG")
    else:
        with Image.open(SOURCE) as sheet:
            part = sheet.convert("RGBA").crop(_CROPS[slot])
        if slot == "body":
            part.paste((0, 0, 0, 0), _CROPS["ahoge"])
        part.save(output, format="PNG")
    return output.getvalue()


@lru_cache(maxsize=12)
def _texture(slot, data):
    if slot == "background":
        size = (SIZE, SIZE)
    else:
        left, top, right, bottom = _CROPS[slot]
        size = (right - left, bottom - top)
    with Image.open(BytesIO(data), formats=("PNG",)) as image:
        rgba = image.convert("RGBA")
        ratio = min(size[0] / rgba.width, size[1] / rgba.height)
        width = max(1, round(rgba.width * ratio))
        height = max(1, round(rgba.height * ratio))
        resized = rgba.resize((width, height), Image.Resampling.LANCZOS)
    template = Image.new("RGBA", size)
    template.paste(resized, ((size[0] - width) // 2, (size[1] - height) // 2))
    art = np.asarray(template, dtype=np.float32) / 255
    art[..., :3] *= art[..., 3:]
    return art


@lru_cache(maxsize=1)
def _split_body():
    # Recover the portion of the original filtered cel that comes from the
    # ahoge crop. Subtract it to keep the original artwork outside that crop.
    actor, _ = _base()
    with Image.open(SOURCE) as sheet:
        rgba = np.asarray(sheet.convert("RGBA").crop(_CROPS["body"]), dtype=np.float32) / 255
    _, labels, stats, _ = cv2.connectedComponentsWithStats(
        (rgba[..., 3] >= .5).astype(np.uint8), connectivity=8)
    main = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])
    halo = cv2.dilate((labels == main).astype(np.uint8), np.ones((7, 7), np.uint8))
    rgba[..., :3] *= rgba[..., 3:]
    left, top, right, bottom = _CROPS["ahoge"]
    hair = np.zeros_like(rgba)
    hair[top:bottom, left:right] = rgba[top:bottom, left:right] * halo[top:bottom, left:right, None]
    hair = cv2.GaussianBlur(hair, (0, 0), 2., borderType=cv2.BORDER_CONSTANT)
    return np.maximum(actor.body - hair, 0.), hair


def _affine(pivot, transform, x_sign=1):
    # Screen axes within an unmirrored cel: +x is right, +rotation is clockwise.
    dx, dy, scale, rotation, _ = transform
    mat = cv2.getRotationMatrix2D(pivot, -x_sign * rotation, scale)
    mat[:, 2] += (x_sign * dx, dy)
    return mat


def _point(mat, point):
    x, y = mat[:, :2] @ point + mat[:, 2]
    return float(x), float(y)


def _warp(art, mat):
    return cv2.warpAffine(art, mat, (SIZE, SIZE), flags=cv2.INTER_LINEAR)


def _over(front, back):
    return front + back * (1 - front[..., 3:])


def _drop(phase, strength):
    return strength * (1.7 + .9 * math.cos(4 * math.pi * phase))


def _body_geometry(drop, breath):
    sy = .171 + .0018 * breath
    hair_root = (120. + .168 * (_AHOGE_ROOT[0] - 375.),
                 169.5 + drop + sy * (_AHOGE_ROOT[1] - 800.))
    return sy, hair_root


def _step(phase, index):
    """Source ankle/sole trajectories, shared by planning and the edited IK."""
    cycle = (phase + index * .5) % 1
    travel = STEP_PX * STANCE
    if cycle < STANCE:
        u = cycle / STANCE
        return travel * (1 - 2 * u), 0., 2.6 * ease(max(0., (u - .70) / .30))
    u = (cycle - STANCE) / (1 - STANCE)
    tangent = -2 * STEP_PX * (1 - STANCE)
    stride = travel * (2 * ease(u) - 1) + tangent * (2*u**3 - 3*u*u + u)
    lift = float(np.interp(u, _SWING_PROGRESS, _SWING_LIFT))
    return stride, lift, 2.6 * (1 - ease(min(u / .45, 1.)))


def _sole(index, phase, strength, stride_scale):
    stride, lift, push = _step(phase, index)
    x = (117., 129.)[index] + strength * stride * stride_scale
    return x, FLOOR - strength * lift, strength * push


def _path(samples, stride_scale, heading):
    previous = None
    offset = 0.
    for phase, strength, incoming in samples:
        feet = tuple(_sole(i, phase, strength, stride_scale)[0] for i in range(2))
        if heading < 0:
            feet = tuple(SIZE - 1 - x for x in feet)
        if previous is not None:
            offset += previous[incoming] - feet[incoming]
        yield offset, phase, strength, incoming
        previous = feet


@lru_cache(maxsize=32)
def _walk(distance, stride, speed):
    if distance == _STATIONS[1] - _STATIONS[0] and stride == speed == 1.:
        # Preserve the original clock, including both still endpoint poses.
        # Use the support foot that bore weight across each sampled interval.
        samples = [(phase, strength, Actor.support((phase - .5 / TICKS) % 1))
                   for phase, strength in steps(2)]
        stride_scale = 1.
    else:
        # End on a collected pose. Put each handover on a sample even after
        # retiming, then fit the horizontal stride to the station distance.
        budget = distance / (stride * STEP_PX)
        cycles = max(1, math.ceil((budget + 1) / 2))
        duration = TICKS * cycles
        if cycles == 1:
            weights = [1.] * 3
        else:
            full = 2 * cycles - 3
            tail = (budget - full) / 2
            weights = [tail, tail, *([1.] * full), tail, tail]
        ticks = 0.
        clock = [0]
        for half in range(len(weights) - 1):
            outer = half == 0 or half == len(weights) - 2
            rate = max(.2, weights[half]) if outer else 1.
            ticks += TICKS / 2 * rate / speed
            clock.append(round(ticks))
        samples = [(0., 0., None)]
        for half in range(2 * cycles):
            count = clock[half + 1] - clock[half]
            for i in range(1, count + 1):
                ratio = i / count
                time = (half + ratio) * TICKS / 2
                phase = (time % TICKS) / TICKS
                strength = ease(time / (TICKS * .48)) * ease((duration - time) / (TICKS * .48))
                strength *= weights[half] + (weights[half + 1] - weights[half]) * ease(ratio)
                samples.append((phase, strength, half % 2))
        stride_scale = distance / list(_path(samples, 1., 1))[-1][0]
    paths = tuple(tuple(_path(samples, stride_scale, heading)) for heading in (1, -1))
    if stride_scale != 1.:
        # Eliminate accumulated floating-point error at the destination key.
        paths = tuple((*path[:-1], (heading * distance, *path[-1][1:]))
                      for heading, path in zip((1, -1), paths))
    return paths, stride_scale


class _Rig(Actor):
    """Retain the source actor's native rendering and apply per-slot edits."""

    def __init__(self, actor, art, transforms, stride_scale, wing, center, facing, foreground_edits):
        self.x, self.y = actor.x, actor.y
        self.body, self.hair, self.legs, self.wing = art
        self.transforms = transforms
        self.stride_scale = stride_scale
        self.wing_strength = wing
        self.foreground_edits = foreground_edits
        self.offset = ((center - 120.) * facing, FLOOR_OFFSET)

    def _place(self, art, slot, pivot, parent=None, *, x_sign=1):
        edit = self.transforms[slot]
        if not edit[4]:
            return np.zeros_like(art)
        if self.foreground_edits:
            if parent is None:
                mat = _affine(pivot, edit, x_sign)
            else:
                child = _affine(_point(parent, pivot), edit)
                mat = child[:, :2] @ parent
                mat[:, 2] += child[:, 2]
            mat[:, 2] += self.offset
            return _warp(art, mat)
        return art

    def _draw_body(self, phase, strength, drop, breath):
        pivot = (120., 169.5 + drop)
        body = self._place(super()._draw_body(phase, strength, drop, breath), "body", pivot)
        if self.hair is None or not self.transforms["ahoge"][4]:
            return body
        sy, root = _body_geometry(drop, breath)
        left, top, _, _ = _CROPS["ahoge"]
        if self.hair.shape == self.body.shape:
            left = top = 0
        x = (self.x - 120.) / .168 + (375. - left)
        y = (self.y - 169.5 - drop) / sy + (800. - top)
        hair = cv2.remap(self.hair, x.astype(np.float32, copy=False),
                         y.astype(np.float32, copy=False), cv2.INTER_LINEAR)
        body_mat = _affine(pivot, self.transforms["body"])
        return _over(self._place(hair, "ahoge", root, parent=body_mat), body)

    def _feather(self, point, scale, amount, spread, facing=1):
        # The source stroke can be a NumPy float64 scalar, which would
        # promote the source actor's float32 remap grids under NumPy 2.
        layer = super()._feather(point, scale, float(amount * self.wing_strength), spread, facing)
        return self._place(layer, "wing", point, x_sign=facing)

    def _foot(self, index, phase, strength, pelvis_y):
        if self.stride_scale == 1. or not strength:
            layer, contact = super()._foot(index, phase, strength, pelvis_y)
        else:
            layer, contact = self._stride_foot(index, phase, strength, pelvis_y)
        pivot = (_HIP_X[index], pelvis_y)
        return self._place(layer, _LEGS[index], pivot), contact

    def _stride_foot(self, index, phase, strength, pelvis_y):
        # Use the source two-link IK with a scaled horizontal sole trajectory.
        # The sole target enters before skinning, so no second warp is needed.
        hip_x = _HIP_X[index]
        sole_x, sole_y, push = _sole(index, phase, strength, self.stride_scale)
        ankle_x = sole_x - 4.2
        ankle_y = sole_y - 8.0 - push
        dx, dy = ankle_x - hip_x, ankle_y - pelvis_y
        distance = math.hypot(dx, dy)
        along = (19.5 ** 2 - 17.5 ** 2 + distance ** 2) / (2 * distance)
        bend = math.sqrt(max(0., 19.5 ** 2 - along ** 2))
        ik_x = hip_x + (along * dx + bend * dy) / distance
        ik_y = pelvis_y + (along * dy - bend * dx) / distance
        rest_knee_x = hip_x - .5
        knee_x = rest_knee_x + strength * (ik_x - rest_knee_x)
        knee_y = 184. + strength * (ik_y - 184.)

        dst_y = (pelvis_y - 3.4, pelvis_y, knee_y, ankle_y, sole_y, sole_y + 2.)
        dst_x = (hip_x, hip_x, knee_x, ankle_x, sole_x, sole_x)
        y = self.y[:, 0]
        into_y = np.interp(y, dst_y, LEG_Y, left=-20, right=900)[:, None] - LEG_Y[0]
        source_x = np.interp(y, dst_y, LEG_X[index])[:, None]
        target_x = np.interp(y, dst_y, dst_x)[:, None]
        width = np.interp(y, (pelvis_y, knee_y, ankle_y, sole_y),
                          (.103, .098, .095, .092))[:, None]
        into_x = source_x + (self.x - target_x) / width
        layer = cv2.remap(self.legs[index], into_x.astype(np.float32),
                          np.broadcast_to(into_y, self.x.shape).astype(np.float32), cv2.INTER_LINEAR)
        return layer, (sole_x, sole_y)


def _breath(t):
    return _NEUTRAL + .43 * math.sin(2 * math.pi * t) * math.sin(math.pi * t) ** 2


def _hold(frames, amplitude):
    for tick in range(1, frames + 1):
        t = tick / frames
        yield _NEUTRAL + amplitude * math.sin(math.pi * t) ** 2


def _composite_edited(back, sprite, feet):
    yy, xx = np.ogrid[:SIZE, :SIZE]
    shadow = np.zeros((SIZE, SIZE), np.float32)
    for x, y in feet:
        lift = max(0., _GROUND - y)
        shadow += (.18 / (1 + .16 * lift)) * np.exp(
            -((xx - x) / (7 + .25 * lift)) ** 2 - ((yy - _GROUND) / 1.65) ** 2)
    alpha = sprite[..., 3:4].astype(np.float32) / 255
    base = back * (1 - shadow[..., None])
    return np.uint8(np.clip(base * (1 - alpha) + sprite[..., 2::-1] * alpha, 0, 255) + .49)


class _Ikaros:
    def __init__(self, settings, assets, transforms):
        self.settings = settings
        self.stations = (settings["left_x"], settings["right_x"])
        if self.stations[0] >= self.stations[1]:
            raise ValueError("left_x must be less than right_x")
        self.transforms = transforms
        self.actor, back = _base()
        self.foreground_edits = any(transforms[slot] != _IDENTITY for slot in _CROPS)
        self._set_art(assets, back)
        self.paths, self.stride_scale = _walk(self.stations[1] - self.stations[0],
                                             settings["stride"], settings["walk_speed"])
        self.timelines = self._timeline()
        self.clips = {clip: len(timeline) - 1 for clip, timeline in self.timelines.items()}
        if max(self.clips.values()) > 1023:
            raise ValueError("A clip exceeds 1023 displayed frames; shorten the dwell or patrol")
        self.route = [0, 1, 8, 13, 9, 5] if settings["wing"] else [0, 1, 8, 9]
        self.slip = tuple(self._measure_slip(node) for node in (0, 1))

    def _set_art(self, assets, back):
        replacements = {slot: _texture(slot, data) for slot, data in assets.items()}
        hair, body = None, self.actor.body
        if "body" in replacements or "ahoge" in replacements or self.transforms["ahoge"] != _IDENTITY:
            body, hair = _split_body()
        self.art = (
            replacements.get("body", body), replacements.get("ahoge", hair),
            tuple(replacements.get(slot, art) for slot, art in zip(_LEGS, self.actor.legs)),
            replacements.get("wing", self.actor.wing),
        )
        edit = self.transforms["background"]
        if edit == _IDENTITY and "background" not in replacements:
            self.back = back
            return
        matte = np.array([34., 26., 22.], np.float32)
        if not edit[4]:
            self.back = np.broadcast_to(matte.astype(np.uint8), back.shape)
            return
        art = replacements.get("background")
        if art is None:
            art = np.dstack((back[..., ::-1] / np.float32(255), np.ones(back.shape[:2], np.float32)))
        if edit != _IDENTITY:
            art = _warp(art, _affine((120., 120.), edit))
        self.back = np.rint(art[..., 2::-1] * 255 + matte * (1 - art[..., 3:])).astype(np.uint8)

    def _timeline(self):
        timelines = {}
        s = self.settings
        for node, facing in enumerate((1, -1)):
            x, end = self.stations[node], self.stations[1 - node]
            base = node * 8

            def hold_at(center, heading, motion, breaths):
                return [(center, heading, 0., 0., 0., breath, motion) for breath in breaths]

            anchor = (x, facing, 0., 0., 0., _NEUTRAL, "rest")
            frames = _OPENING_REST if node == 0 else _RIGHT_REST
            timelines[base] = [anchor, *hold_at(x, facing, "rest",
                                              (_breath(t / frames) for t in range(1, frames + 1)))]
            walk = [(x + dx, facing, phase, strength, 0., _NEUTRAL, "walk")
                    for dx, phase, strength, _ in self.paths[node]]
            dwell = s["right_dwell"] if node == 0 else s["left_dwell"]
            walk.extend(hold_at(end, facing, "arrival", (_breath(t / dwell) for t in range(1, dwell + 1))))
            walk.extend(hold_at(end, facing, "pre_turn", _hold(s["turn_before"], .06)))
            settle = max(1, s["turn_after"])
            walk.extend(hold_at(end, -facing, "turn",
                                (_NEUTRAL - .045 * (1 - t / settle) ** 2 for t in range(1, settle + 1))))
            timelines[base + 1] = [anchor, *walk]
            if s["wing"]:
                frames = round(1.3 * FPS / s["wing_timing"])
                timelines[base + 5] = [anchor, *((x, facing, 0., 0., t / frames,
                                                  _breath(t / frames), "gesture")
                                                 for t in range(1, frames + 1))]
        return timelines

    def _to_screen(self, point, x, facing):
        px, py = point
        return (px if facing == 1 else SIZE - 1 - px) + (x - 120.), py + FLOOR_OFFSET

    def _contacts(self, x, facing, phase, strength, native=None):
        pelvis_y = 164. + _drop(phase, strength)
        feet = []
        for i, slot in enumerate(_LEGS):
            if native is None:
                local = _sole(i, phase, strength, self.stride_scale)[:2]
            else:
                fx, fy = native[i]
                # Actor.render already mirrors its native contacts.
                local = (fx if facing == 1 else SIZE - 1 - fx, fy)
            hip = (_HIP_X[i], pelvis_y)
            foot = _point(_affine(hip, self.transforms[slot]), local)
            feet.append(self._to_screen(foot, x, facing))
        return feet

    def _measure_slip(self, node):
        x = self.stations[node]
        heading = (1, -1)[node]
        previous = None
        slip = 0.
        for dx, phase, strength, incoming in self.paths[node]:
            contacts = self._contacts(x + dx, heading, phase, strength)
            if previous is not None:
                slip = max(slip, math.dist(contacts[incoming], previous[incoming]))
            previous = contacts
        return slip

    def frame(self, clip_id, tick):
        timeline = self.timelines[clip_id]
        if not 0 <= tick < len(timeline):
            raise IndexError(f"Frame {tick} is outside clip {clip_id}")
        x, facing, phase, strength, flap, breath, motion = timeline[tick]
        rig = _Rig(self.actor, self.art, self.transforms, self.stride_scale, self.settings["wing"],
                   x, facing, self.foreground_edits)
        rgba, native = rig.render(phase, strength, facing, flap, breath)
        feet = self._contacts(x, facing, phase, strength, native)
        if self.foreground_edits:
            screen_feet = [foot for foot, slot in zip(feet, _LEGS)
                           if self.transforms[slot][4]]
            pixels = _composite_edited(self.back, rgba, screen_feet)
        else:
            pixels = scene(self.back, rgba, x, native)

        drop = _drop(phase, strength)
        body = (120., 169.5 + drop)
        _, hair_root = _body_geometry(drop, breath)
        hair = _point(_affine(body, self.transforms["body"]), hair_root)
        background_pivot = (120., 120.)
        local_pivots = {
            "body": body, "ahoge": hair,
            **{slot: (hip_x, 164. + drop) for slot, hip_x in zip(_LEGS, _HIP_X)},
            "wing": (103., 115. + drop),
        }
        pivots = {
            "background": list(_point(_affine(background_pivot, self.transforms["background"]), background_pivot)),
            **{slot: list(self._to_screen(_point(_affine(pivot, self.transforms[slot]), pivot), x, facing))
               for slot, pivot in local_pivots.items()},
        }
        node = clip_id // 8
        return np.ascontiguousarray(pixels[..., ::-1]), {
            "x": x, "ground_y": _GROUND, "stations": list(self.stations),
            "feet": [list(foot) for foot in feet], "support": Actor.support(phase) if motion == "walk" else None,
            "pivots": pivots, "max_slip_px": self.slip[node] if clip_id % 8 == 1 else None,
            "facing": facing, "phase": motion,
        }


def make_ikaros(options, assets, transforms):
    """Create a frame-addressable 240×240 Ikaros scene at 40 FPS."""
    settings = {}
    for name, (default, low, high) in _LIMITS.items():
        value = float(options.get(name, default))
        if not low <= value <= high or (isinstance(default, int) and not value.is_integer()):
            raise ValueError(f"{name} must be between {low} and {high} in its original units")
        settings[name] = type(default)(value)
    edits = {}
    for slot in (*_CROPS, "background"):
        edit = transforms.get(slot, {})
        dx, dy, scale, rotation = (float(edit.get(name, default)) for name, default in
                                   zip(("dx", "dy", "scale", "rotation"), _IDENTITY))
        if not all(map(math.isfinite, (dx, dy, scale, rotation))) or scale <= 0:
            raise ValueError(f"Invalid transform for {slot}")
        edits[slot] = (dx, dy, scale, rotation, edit.get("visible", True))
    return _Ikaros(settings, assets, edits)
