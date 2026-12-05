"""Bake the local Ikaros patrol into 40 Hz RGB888 streams for the v3 packer."""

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
    from ikaros_patrol_actor import Actor, SOURCE, STANCE, STEP_PX
    from preview_ikaros_patrol import FPS, TICKS, background, ease, scene
finally:
    sys.path.pop(0)


_CROPS = {
    "body": ((0, 0, 664, 887), 2.0),
    "far_leg": ((930, 394, 1160, 856), 3.0),
    "near_leg": ((680, 394, 925, 856), 3.0),
    "wing": ((1220, 156, 1760, 840), 2.5),
}
_ANCHOR_X = (89., 137.)
_NEUTRAL_BREATH = .5
_OPENING_REST = 30
# Quiet dwell after arrival, measured at the left and right anchors in the
# approved patrol preview. The optional wingbeat is a separate action.
_ARRIVAL_REST = (61, 49)
_TURN_BEFORE = 16
_TURN_AFTER = 8
_OPTION_LIMITS = {
    "walk_speed": (.6, 1.4),
    "stride": (.75, 1.15),
    "wing": (0., 1.3),
    "wing_timing": (.7, 1.4),
}


def default_texture(slot: str) -> bytes:
    """Return the straight-alpha PNG crop in this slot's rig coordinates."""
    box, _ = _CROPS[slot]
    output = BytesIO()
    with Image.open(SOURCE) as sheet:
        sheet.crop(box).save(output, format="PNG")
    return output.getvalue()


def _texture(slot, data):
    (left, top, right, bottom), sigma = _CROPS[slot]
    with Image.open(BytesIO(data), formats=("PNG",)) as image:
        # Normalize the full canvas, preserving the transparent margins and thus
        # the position of the joints and roots within the crop.
        size = (right - left, bottom - top)
        rgba = image.convert("RGBA").resize(size, Image.Resampling.LANCZOS)
    art = np.asarray(rgba, dtype=np.float32) / 255
    art[..., :3] *= art[..., 3:]
    return cv2.GaussianBlur(art, (0, 0), sigma, borderType=cv2.BORDER_CONSTANT)


class _StudioActor(Actor):
    def __init__(self, assets, wing_scale):
        super().__init__()
        parts = {slot: _texture(slot, assets[slot]) for slot in _CROPS if slot in assets}
        self.body = parts.get("body", self.body)
        self.legs = (parts.get("far_leg", self.legs[0]), parts.get("near_leg", self.legs[1]))
        self.wing = parts.get("wing", self.wing)
        self.wing_scale = wing_scale
        self.sole_targets = None

    def _feather(self, point, scale, amount, spread, facing=1):
        return super()._feather(point, scale, amount * self.wing_scale, spread, facing)

    def _foot(self, index, phase, strength, pelvis_y):
        leg, (x, y) = super()._foot(index, phase, strength, pelvis_y)
        if self.sole_targets is None:
            return leg, (x, y)
        target_x, target_y = self.sole_targets[index]
        if target_y is None:
            target_y = y
        if abs(target_x - x) < 1e-6 and abs(target_y - y) < 1e-6:
            return leg, (x, y)

        # Keep the skinned hip attached. Pass the correction through the knee
        # and ankle; the whole boot follows the target near the ground.
        weight = np.interp(self.y[:, :1], (pelvis_y + 4, 183., target_y - 9, target_y - 3),
                           (0., .32, .82, 1.)).astype(np.float32)
        leg = cv2.remap(leg, self.x - weight * (target_x - x),
                        self.y - weight * (target_y - y), cv2.INTER_LINEAR)
        return leg, (target_x, target_y)

    def posed(self, *, soles=None, **pose):
        self.sole_targets = soles
        try:
            return self.render(**pose)
        finally:
            self.sole_targets = None


def _walk_keys(actor, stride):
    # Every half cycle changes support. At its end the outgoing sole remains
    # at its previous world X, so its two local positions determine body travel.
    # With resting poses at either end, each interior key contributes STEP_PX
    # times its stride weight. Share any short final step across two keys.
    distance = _ANCHOR_X[1] - _ANCHOR_X[0]
    budget = distance / STEP_PX
    full = math.ceil(budget / stride) - 2
    tail = (budget - full * stride) / 2
    weights = [0., *([stride] * full), tail, tail, 0.]
    rest = np.array([actor._foot(i, 0., 0., 164.)[1][0] for i in range(2)])
    step = np.array([[actor._foot(i, phase, 1., 164.)[1][0] for i in range(2)]
                     for phase in (0., .5)]) - rest
    x = 0.
    previous = rest
    for index, weight in enumerate(weights):
        local = rest + step[index % 2] * weight
        if index:
            support = actor.support((index - 1) * .5)
            x += previous[support] - local[support]
        yield x, local + x, weight
        previous = local


def _brake(t):
    # Constant pace through the first two thirds, then brake to zero.
    brake_start = 2 / 3
    braking = max(0., (t - brake_start) / (1 - brake_start))
    return (t - (1 - brake_start) * braking ** 2 / 2) / ((1 + brake_start) / 2)


def _walk(actor, stride, speed):
    keys = list(_walk_keys(actor, stride))
    overlap = (STANCE - .5) * 2
    distance = _ANCHOR_X[1] - _ANCHOR_X[0]
    duration = 2.5 * TICKS / speed
    ticks = [round(x / distance * duration) for x, _, _ in keys]
    for index, ((x0, feet0, w0), (x1, feet1, w1)) in enumerate(zip(keys, keys[1:])):
        support = actor.support(index * .5)
        swing = 1 - support
        count = ticks[index + 1] - ticks[index]
        for tick in range(1, count + 1):
            t = tick / count
            progress = t
            if index == 0:
                progress = 1 - _brake(1 - t)
            if index == len(keys) - 2:
                progress = _brake(t)
            x = x0 + (x1 - x0) * progress
            foot = feet0.copy()
            foot[swing] += (feet1[swing] - feet0[swing]) * ease((t - overlap) / (1 - overlap))
            strength = min(1., w0 + (w1 - w0) * ease(t))
            yield x, (index + t) * .5, strength, tuple((fx - x, None) for fx in foot)


def _rest(actor, heading, ticks):
    """Use the original patrol's breathing track at a fixed facing."""
    for tick in range(ticks):
        t = tick / (ticks - 1)
        breath = _NEUTRAL_BREATH + .43 * math.sin(2 * math.pi * t) * math.sin(math.pi * t) ** 2
        yield actor.render(heading=heading, breath=breath)

def build_ikaros(stage: Path, options: dict, assets: dict[str, bytes]) -> dict:
    """Write numbered clips to an existing stage and return their preview route.

    Replacement PNGs should use the full template canvas (width × height):
    body 664×887, far_leg 230×462, near_leg 245×462, wing 540×684.
    Keep the right-facing orientation, transparent margins and the anatomical
    landmarks of default_texture(slot) when painting or scaling a replacement.
    A larger wing_timing value gives a shorter wingbeat.
    """
    settings = {}
    for name, (low, high) in _OPTION_LIMITS.items():
        value = float(options.get(name, 1.))
        if not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f"{name} must be between {low} and {high}")
        settings[name] = value

    actor = _StudioActor(assets, settings["wing"])
    back = background()
    walk = list(_walk(actor, settings["stride"], settings["walk_speed"]))

    @lru_cache(maxsize=2)
    def neutral(heading):
        return actor.render(heading=heading, breath=_NEUTRAL_BREATH)

    def render(x, pose):
        return scene(back, pose[0], x, pose[1])[..., ::-1].tobytes()

    anchors = [render(x, neutral(heading)) for x, heading in zip(_ANCHOR_X, (1, -1))]
    clip_ids = []
    for node, (x, heading) in enumerate(zip(_ANCHOR_X, (1, -1))):
        base_id = node * 8
        anchor = anchors[node]
        end_node = 1 - node
        end_x = _ANCHOR_X[end_node]
        with (stage / f"{base_id}.rgb").open("wb") as stream:
            # The starting key synchronizes clips. Playback presents each
            # following frame, including the neutral opening pose.
            stream.write(anchor)
            for pose in _rest(actor, heading, _OPENING_REST if node == 0 else FPS - 1):
                stream.write(render(x, pose))
        clip_ids.extend((base_id, base_id + 1))

        if settings["wing"]:
            with (stage / f"{base_id + 5}.rgb").open("wb") as stream:
                stream.write(anchor)
                ticks = round(1.3 * FPS / settings["wing_timing"])
                for tick in range(1, ticks):
                    pose = actor.render(heading=heading, wing=tick / ticks, breath=_NEUTRAL_BREATH)
                    stream.write(render(x, pose))
                stream.write(anchor)
            clip_ids.append(base_id + 5)

        with (stage / f"{base_id + 1}.rgb").open("wb") as stream:
            stream.write(anchor)
            for dx, phase, strength, soles in walk[:-1]:
                pose = actor.posed(soles=soles, phase=phase, strength=strength,
                                    heading=heading, breath=_NEUTRAL_BREATH)
                stream.write(render(x + heading * dx, pose))
            for pose in _rest(actor, heading, _ARRIVAL_REST[end_node]):
                stream.write(render(end_x, pose))
            for pose in _rest(actor, heading, _TURN_BEFORE):
                stream.write(render(end_x, pose))
            for pose in _rest(actor, -heading, _TURN_AFTER):
                stream.write(render(end_x, pose))
    route = [0, 1, 9]
    if settings["wing"]:
        route.append(5)
    return {"clip_ids": sorted(clip_ids), "route": route}
