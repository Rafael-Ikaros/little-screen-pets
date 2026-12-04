"""Export a continuous Eyja patrol excerpt with bone-bound Priestess seated legs."""
import argparse
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np
from build_priestess_stockings import LIMB_WIDTHS

from preview_priestess_footwork import (
    FPS, ROOT, RUNTIME, bake, candidate_clips, encode, inspect_video,
    load_rgb, normalized_angle, read_reference,
)
from preview_priestess_leg_bind import bind, load_leg_art, matrices, outsole, pivot, skin_clip

OUT = ROOT / "firmware/output/priestess-proportion-study"


def rows(top, bottom, top_width, bottom_width):
    axis = bottom - top
    normal = np.array([-axis[1], axis[0]]) / np.linalg.norm(axis)
    return np.array([bottom - bottom_width * normal, top - top_width * normal,
                     top + top_width * normal, bottom + bottom_width * normal])


def rig_seat(sample, candidate, neutral, binding, standing, event):
    center, rest_matrices, skins = binding
    current = matrices(sample, center)
    seated = np.clip((216 - sample["originY"]) / 48, 0, 1)
    result = dict(candidate, stance=None, slots=[])
    anchors = []
    feet = []
    for i, (chain, _, sole) in enumerate(skins):
        boot = chain[-1]
        base = standing["slots"][i]
        rest_points = np.array([rest_matrices[b][:2, 2] for b in chain])
        points = np.array([current[b][:2, 2] for b in chain])
        delta = points - rest_points
        rest_quads = [np.reshape(layer["verts"], (4, 2)) for layer in base["layers"]]
        rest_ankle = sole + [-3.6, 5]
        # The reference boot pivot sits behind this drawing's cuff. Fade the
        # upright ankle correction as the case takes the character's weight.
        hip, knee = points[:2] + (rest_quads[0][[1, 2]].mean(0)
                                  - rest_points[0] + [0.6, -4])
        ankle = rest_ankle + delta[2]
        ankle[0] += seated * (rest_points[2, 0] - rest_ankle[0])
        # Clear the front of the equipment case while the shins hang down.
        # Feet already on top of the case during sleep need no clearance.
        hanging = seated * np.clip((knee[1] - ankle[1]) / 22, 0, 1)
        knee += hanging * np.array([7, 5])
        ankle += hanging * np.array([2, 11])
        ul = (knee - hip) / np.linalg.norm(knee - hip)
        ll = (ankle - knee) / np.linalg.norm(ankle - knee)
        angle = normalized_angle(sample["joints"][boot][2] - neutral["joints"][boot][2])
        angle = np.radians(np.clip(angle, -42, 42))
        c, s = np.cos(angle), np.sin(angle)
        rotation = np.array([[c, s], [-s, c]])
        quads = [
            rows(hip - 4 * ul, knee + 5.5 * ul, LIMB_WIDTHS[0]/2, LIMB_WIDTHS[0]/2),
            rows(knee - 5.5 * ll, ankle + 2.5 * ll, LIMB_WIDTHS[1]/2, LIMB_WIDTHS[1]/2),
            (rest_quads[2] - rest_ankle) @ rotation + ankle,
        ]
        # Preserve the exact standing binding at rest and at clip joins.
        motion = max(seated, np.clip(np.max(np.linalg.norm(delta, axis=1)) / 7, 0, 1))
        layers = [dict(layer, verts=((1 - motion) * old + motion * new).ravel().tolist())
                  for layer, old, new in zip(base["layers"], rest_quads, quads)]
        result["slots"].append(dict(base, layers=layers))
        feet.append(((sole - rest_ankle) @ rotation + ankle).tolist())
        anchors.append([hip.tolist(), knee.tolist(), ankle.tolist()])
    result["slots"].extend(candidate["slots"][2:])
    result["feet"] = feet
    floor = min(foot[1] for foot in feet)
    rest_floor = min(skin[-1][1] for skin in skins)
    seat_ground = (sample["originY"] - 216) * .79
    result["ground"] = float((1 - seated) * (floor - rest_floor) + seated * seat_ground)
    if event == "stand":
        result["slots"][:2] = deepcopy(standing["slots"][:2])
        result["ground"] = standing["ground"]
    return result, anchors


def replace_legs(reference, clips, labels, art, *, seated_only=False):
    neutral = reference["frames"][1][0]
    binding = bind(neutral)
    walks = {i: skin_clip(reference["frames"][i], binding, art)[0]
             for i in ((1,) if seated_only else (1,9))}
    standing = walks[1][0]
    steps = {}
    if not seated_only:
        for i, frames in walks.items():
            steps[i] = pivot(frames, art, reference["frames"][i][0])

    # Approach the case, play one sit/swing/rise, then resume the reverse walk.
    sit_clip = 12
    events = labels[sit_clip]
    first_rise = events.index("rise")
    bridge = first_rise - 1  # the original fully awake seated pose before Relax
    swing_end = max(n for n, event in enumerate(events) if event == "swing")
    source = reference["frames"][sit_clip]
    tail, join = source[swing_end], source[bridge]
    if any(tail[key] != join[key] for key in ("x", "heading", "originY")) or join["closure"] != 0:
        raise ValueError("The swing/rise splice must preserve a fully awake seated root")
    face_delta = np.subtract(join["joints"]["F_Face"], tail["joints"]["F_Face"])
    if np.linalg.norm(face_delta[:2] * [.39, .42]) > 1 or abs(face_delta[2]) > 3:
        raise ValueError("The face jumps across the swing/rise splice")
    sit_frames = [n for n, event in enumerate(events)
                  if n and (event in {"sit", "seated", "swing", "rise", "stand"} or n == bridge)]
    spans = [(sit_clip, sit_frames)]
    if not seated_only:
        spans = [(1, range(1, len(walks[1]))), *spans, (9, range(1, len(walks[9])))]
    poses, timeline, audit = [], [], []
    for index, frames in spans:
        for n in frames:
            sample = reference["frames"][index][n]
            event = "seat_join" if index == sit_clip and n == bridge else labels[index][n]
            if index in walks:
                pose = walks[index][n]
                if event == "hold":
                    event = "pivot"
            else:
                pose, anchors = rig_seat(sample, clips[index][n], neutral, binding, standing, event)
                joints = np.array(anchors)
                joints[:, :, 0] = pose["x"] + pose["heading"] * joints[:, :, 0]
                joints[:, :, 1] = 216 + pose["ground"] - joints[:, :, 1]
                soles = [outsole(slot, pose, art).tolist() for slot in pose["slots"][:2]]
                audit.append(dict(frame=len(poses), clip_frame=n, phase=event,
                                  hip_knee_ankle_lcd=joints.tolist(), soles_lcd=soles))
            if (pose["x"], pose["heading"]) != (sample["x"], sample["heading"]):
                raise ValueError(f"Root differs from Eyja at clip {index} frame {n}")
            for slot in pose["slots"][:2]:
                for part in slot["layers"]:
                    quad = np.array(part["verts"]).reshape(4, 2)
                    a, b = quad[1] - quad[0], quad[2] - quad[1]
                    if not np.isfinite(quad).all() or a[0]*b[1] - a[1]*b[0] >= 0:
                        raise ValueError(f"Folded {part['name']} in clip {index} frame {n}")
            poses.append(pose)
            timeline.append((index, n, event))
    return poses, timeline, audit, steps, face_delta.tolist()


def main(runtime, rgb_dir):
    OUT.mkdir(parents=True, exist_ok=True)
    cv2.setNumThreads(1)
    with TemporaryDirectory(dir=OUT) as temp:
        stage = Path(temp)
        reference = read_reference(runtime, stage, leg_matrices=True)
        art = load_leg_art()
        clips, labels, checks = candidate_clips(reference)
        poses, timeline, bindings, pivot_tracks, splice_face_delta = replace_legs(reference, clips, labels, art)
        if rgb_dir is None:
            rgb_dir = stage / "eyja"
            bake(runtime, rgb_dir)
        original = load_rgb(rgb_dir, reference["clips"])
        video = encode(stage, original, poses, timeline, art=art)
        swing = [row for row in bindings if row["phase"] == "swing"]
        ankles = np.array([row["hip_knee_ankle_lcd"] for row in swing])[:, :, 2]
        peak_frames = {}
        for i, side in enumerate(("far", "near")):
            for endpoint, locate in (("left", np.argmin), ("right", np.argmax)):
                peak_frames[swing[locate(ankles[:, i, 0])]["frame"]] = f"{side}_{endpoint}"
        decoded, keyframes = inspect_video(video, timeline, stage, review_seat=True,
                                          extra_seat_keyframes=peak_frames)
        report = dict(fps=FPS, frames=decoded, seconds=decoded/FPS,
                      route=list(dict.fromkeys(i for i, _, _ in timeline)), pivot_tracks=pivot_tracks,
                      phase_frames=dict(Counter(event for _, _, event in timeline)),
                      source_scene_sha256=hashlib.sha256((ROOT / "tools/eyja_base_scene.cjs").read_bytes()).hexdigest(),
                      frames_by_source=[dict(clip=i, clip_frame=n, phase=event)
                                        for i, n, event in timeline],
                      keyframes=keyframes, source_checks=checks, seat_bindings=bindings,
                      splice_face_delta_source=splice_face_delta,
                      swing_ankle_span_lcd=np.ptp(ankles, axis=0).tolist(),
                      leg_art_sha256={name: hashlib.sha256(layer.tobytes()).hexdigest()
                                      for name, layer in art.items()
                                      if name in {"nearThigh", "nearLeg", "nearFoot",
                                                  "farThigh", "farLeg", "farFoot"}})
        (stage / "timeline.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        del original
        video.replace(OUT / "seat-comparison.webm")
        for name in ("timeline.json", "keyframes.jpg"):
            (stage / name).replace(OUT / f"seat-{name}")
        (stage / "seat-keyframes.jpg").replace(OUT / "seat-detail.jpg")
    print(f"{OUT / 'seat-comparison.webm'} | {decoded} frames at {FPS} fps", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, default=RUNTIME)
    parser.add_argument("--eyja-rgb", type=Path, help="Reuse RGB from the same patrol source")
    args = parser.parse_args()
    main(args.runtime.resolve(), args.eyja_rgb)
