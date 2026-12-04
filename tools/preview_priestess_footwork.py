"""Render a local, synchronized 40 fps comparison from Eyjafjalla's patrolClips()."""
import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from bake_eyja_patrol import bake
from build_priestess_base import UPPER_SIZES, fit_jaw, pose, seated_strip, smooth, vertices
from render_priestess_base import render

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "firmware/output/priestess-eyja-patrol-preview"
RUNTIME = ROOT.parent / "GD32E230-LaoWang/Project/output/ark-spine-runtime.js"
FPS = 40
SIZE = 240
SHARED = {node * 8 + action for node in range(2) for action in range(5)}
LABEL = {
    "stand": "站定", "idle": "待机", "glance": "待机 · 环顾",
    "walk": "慢走", "park_walk": "收步", "hold": "站稳 · 保持",
    "turn": "站定换向", "pivot": "收步 · 转身", "park": "收势 · 回到站姿",
    "wave": "招手  /  点头回应", "listen": "倾听  /  看向镜头",
    "interact": "原作互动  /  读取终端", "sit": "坐下",
    "seated": "坐姿停留", "seat_join": "坐稳 · 准备起身", "swing": "坐姿晃腿", "drowse": "入睡 · 垂头合眼",
    "sleep": "睡眠 · 卧姿", "wake": "醒来 · 回到坐姿", "rise": "起身",
    "spell": "艾雅法拉专属 · 施法", "egg": "普瑞赛斯专属 · 电视雪花彩蛋",
}


def read_reference(runtime, stage, *, leg_matrices=False):
    with TemporaryDirectory(dir=stage) as name:
        workspace = Path(name)
        shutil.copyfile(runtime, workspace / "ark-spine-runtime.js")
        for asset, filename in (
            ("original/build_char_1016_agoat2.png", "ark-walk.rgba"),
            ("battle/Front/char_1016_agoat2.png", "battle-Front.rgba"),
        ):
            with Image.open(ROOT / "assets/eyja/patrol" / asset) as texture:
                (workspace / filename).write_bytes(texture.convert("RGBA").tobytes())
        return json.loads(subprocess.check_output([
            "node", ROOT / "tools/preview_eyja_patrol_samples.cjs", workspace, "735",
            *(["--leg-matrices"] if leg_matrices else []),
        ]))


def playlist(clips, seed):
    """Use the Eyja player's xorshift, roaming weights and cast cooldown."""
    def roll(modulus):
        nonlocal seed
        seed ^= (seed << 13) & 0xFFFFFFFF
        seed ^= seed >> 17
        seed ^= (seed << 5) & 0xFFFFFFFF
        return seed % modulus

    cooldown = 4 * FPS + roll(3 * FPS + 1)
    next_spell = 5 + roll(3)
    node = 0
    route = []
    shared, spells = set(), set()
    for _ in range(256):
        if not route:
            action = roll(2)
        elif cooldown == 0:
            action = next_spell
        else:
            value = roll(100)
            action = 1 if value < 48 else 0 if value < 78 else 2 if value < 88 else 3 if value < 96 else 4
        clip = clips[8 * node + action]
        route.append(clip["id"])
        node = clip["target"]
        if action >= 5:
            spells.add(action)
            cooldown = 14 * FPS + roll(10 * FPS + 1)
            next_spell = 5 + roll(2)
            next_spell += next_spell >= action
        else:
            shared.add(clip["id"])
            cooldown = max(0, cooldown - (clip["frames"] - 1))
        if shared == SHARED and len(spells) == 3:
            return route
    return None


def shortest_audition(clips):
    candidates = []
    for seed in range(1, 1025):
        route = playlist(clips, seed)
        if route is not None:
            candidates.append((sum(clips[i]["frames"] - 1 for i in route), seed, route))
    return min(candidates)[1:]


def phase(samples, index):
    sample = samples[index]
    action = sample["id"] % 8
    name, gesture = sample["name"], sample["gesture"]
    if index == 0:
        return "stand"
    if index == len(samples) - 1:
        return "turn" if action == 1 else "stand"
    if action == 1:
        if sample["tick"] == samples[index - 1]["tick"] and name == samples[index - 1]["name"]:
            return "hold"
        return "walk" if name == "Move" else "park_walk"
    if action >= 5:
        return "spell"
    if gesture:
        return {
            "Glance": "glance", "Wave": "wave", "Listen": "listen",
            "SwingFeet": "swing", "Drowse": "drowse", "Wake": "wake",
        }[gesture]
    if name == "Sit":
        return "sit" if sample["tick"] < sample["restFrames"] else "seated"
    if name == "Sleep":
        return "sleep"
    if name == "Interact":
        return "interact"
    if action == 4 and name == "Relax":
        return "rise"
    return "idle" if action == 0 else "park"


def normalized_angle(angle):
    return (angle + 180) % 360 - 180


def transform_quad(part, size):
    x, y, angle = part
    w, h = np.asarray(size) / 2
    angle = math.radians(angle)
    c, s = math.cos(angle), math.sin(angle)
    return (np.array([[-w, -h], [-w, h], [w, h], [w, -h]]) @
            np.array([[c, s], [-s, c]]) + [x, y]).ravel().tolist()


def visit_envelope(t, gaze):
    if gaze:
        return smooth((t - .04) / .12) * smooth((.78 - t) / .16)
    return smooth((t - .10) / .25) * smooth((.94 - t) / .27)


def retarget(sample, event, neutral, hip_drop, stance):
    joints = sample["joints"]
    legs, upper = pose(joints, neutral)
    feet = np.asarray([leg[-1] for leg in legs])
    neutral_legs, _ = pose(neutral, neutral)
    floor = min(leg[-1][1] for leg in neutral_legs)
    seated = (216 - sample["originY"]) / 48
    hip_delta = neutral["F_Hip"][1] - joints["F_Hip"][1]
    ground = floor
    if seated > 0:
        ground += -.42 * hip_delta + (.42 * hip_drop - 48 * .79) * seated
        # Preserve horizontal ankle travel, adapting furniture contact to the case.
        for leg in legs:
            for j in (2, 3):
                x, y = leg[j]
                leg[j] = (x, max(ground + (10 if j == 2 else 0), y + 9 * seated))
    else:
        ground = min(feet[:, 1])

    slots = []
    for i, (side, name) in enumerate(zip("LR", ("far", "near"))):
        joint = f"F_{side}_Foot"
        delta = normalized_angle(joints[joint][2] - neutral[joint][2])
        lift = float(smooth((feet[i, 1] - min(feet[:, 1]) - .6) / 4))
        angle = float(np.clip(delta, -30, 25)) * max(lift, seated) * (1 - .90 * seated)
        mesh = vertices(legs[i], i, angle, seated=seated)
        if seated > 0:
            name += "Sit"
            mesh = seated_strip(mesh)
        slots.append({"name": name, "verts": mesh.tolist()})

    details = {}
    head = upper[1]
    head[2] = .85 * normalized_angle(joints["F_Face"][2] - neutral["F_Face"][2])
    t = sample["tick"] / max(1, sample["ticks"] - 1)
    if event == "wave":
        nod = math.sin(math.pi * smooth(t / .56))
        nod += .42 * math.sin(math.pi * smooth((t - .46) / .39))
        head[2] -= 12 * nod
    elif event == "listen" or event == "glance":
        amplitude = 1 if event == "listen" else .25
        details["look"] = {"face": amplitude * visit_envelope(t, False),
                           "gaze": amplitude * visit_envelope(t, True)}
        head[2] *= 1 - .62 * details["look"]["face"]
    elif event == "interact":
        focus = smooth(t / .30) * smooth((1 - t) / .32)
        details["terminal"] = {"open": focus, "progress": t}
        head[2] -= 13 * focus
    if sample["closure"] is not None:
        details["eyes"] = float(np.clip(sample["closure"], 0, 1))
        head[2] -= 10 * details["eyes"]
    elif event == "sleep":
        details["eyes"] = 1
        head[2] -= 10

    fit_jaw(upper, 1)
    for name, part, size in zip(("coat8", "head8"), upper, UPPER_SIZES):
        slots.append({"name": name, "verts": transform_quad(part, size)})
    return dict(x=sample["x"], heading=sample["heading"], ground=float(ground),
                action="Relax" if event in ("stand", "turn") else sample["name"],
                feet=feet.tolist(), slots=slots, stance=stance, **details)


def candidate_clips(reference):
    sources = reference["frames"]
    neutral = sources[0][0]["joints"]
    sitting = [p["joints"]["F_Hip"][1] for p in sources[4]
               if p["name"] == "Sit" and p["gesture"] is None and 18 <= p["tick"] < 24]
    hip_drop = neutral["F_Hip"][1] - float(np.median(sitting))
    assert hip_drop > 0
    clips, events, checks = [], [], []
    for samples, clip in zip(sources, reference["clips"]):
        labels = [phase(samples, i) for i in range(len(samples))]
        poses = []
        for sample, event in zip(samples, labels):
            # Eyja chooses the lower foot on the current sample when advancing root.
            support = int(sample["joints"]["F_R_Foot"][1] <= sample["joints"]["F_L_Foot"][1])
            stance = support if event in ("walk", "park_walk", "hold") else None
            poses.append(retarget(sample, event, neutral, hip_drop, stance))

        if clip["id"] % 8 == 1:
            assert Counter(labels) == {"stand": 1, "walk": 56, "park_walk": 13, "hold": 10, "turn": 1}
            assert all(p == poses[-2] for p in poses[-11:-1])
            assert poses[-1]["x"] == poses[-2]["x"]
            assert poses[-1]["heading"] == -poses[-2]["heading"]
            contacts = [p["x"] + p["heading"] * p["feet"][p["stance"]][0]
                        for p in poses[1:-11]]
            drift = max(abs(b - a) for a, b, p, q in zip(
                contacts, contacts[1:], poses[1:-11], poses[2:-11]) if p["stance"] == q["stance"])
            checks.append({"clip": clip["id"], "walk_frames": 56, "brake_frames": 13,
                           "hold_frames": 10, "turn_clip_frame": 80,
                           "turn_root_delta_px": 0, "max_contact_step_dx_px": round(drift, 3)})
        if clip["id"] % 8 == 4:
            assert [label for label in dict.fromkeys(labels) if label != "stand"] == [
                "sit", "seated", "swing", "drowse", "sleep", "wake", "rise"]
            assert Counter(labels)["swing"] == 84 and Counter(labels)["wake"] == 48
            assert poses[labels.index("sleep")]["eyes"] == 1
            wake = [p["eyes"] for p, label in zip(poses, labels) if label == "wake"]
            assert wake[0] == 1 and wake[-1] == 0
            assert all(b <= a for a, b in zip(wake, wake[1:]))
            checks.append({"clip": clip["id"], "rest_phase_frames": dict(Counter(labels)),
                           "first_open_wake_frame": next(i for i, e in enumerate(wake) if e < 1)})
        clips.append(poses)
        events.append(labels)
    for clip, frames in zip(reference["clips"], clips):
        assert frames[0] == clips[clip["id"] // 8 * 8][0]
        assert frames[-1] == clips[clip["target"] * 8][0]
    return clips, events, checks


def load_rgb(folder, clips):
    frames = {}
    for clip in clips:
        index, count = clip["id"], clip["frames"]
        src = folder / f"{index}.rgb"
        if src.stat().st_size != count * SIZE * SIZE * 3:
            raise ValueError(f"Original RGB length differs from sample count for patrol clip {index}")
        frames[index] = np.memmap(src, np.uint8, "r", shape=(count, SIZE, SIZE, 3))
    for clip in clips:
        index, target = clip["id"], clip["target"]
        assert np.array_equal(frames[index][0], frames[index // 8 * 8][0])
        assert np.array_equal(frames[index][-1], frames[target * 8][0])
        if index % 8 == 1:
            assert all(np.array_equal(frame, frames[index][-2]) for frame in frames[index][-11:-1])
    return frames


def build_timeline(route, clips, labels):
    poses, timeline, sections = [], [], []
    for index in route:
        # Frame 0 is the same canonical drawing as the preceding clip's last frame.
        start = int(bool(poses))
        sections.append({"clip": index, "start": len(poses), "source_start": start})
        for local in range(start, len(clips[index])):
            poses.append(clips[index][local])
            timeline.append((index, local, labels[index][local]))
    index, local, _ = timeline[-1]
    egg_start = len(poses)
    for tick in range(96):
        poses.append(dict(poses[egg_start - 1], eggTick=tick))
        timeline.append((index, local, "egg"))
    poses.append(poses[egg_start - 1])
    timeline.append((index, local, "stand"))
    return poses, timeline, sections, egg_start


def encode(stage, original, poses, timeline, *, art=None):
    pose_file = stage / "poses.json"
    pose_file.write_text(json.dumps(poses, separators=(",", ":")), encoding="utf-8")
    raw = stage / "priestess.rgb"
    with raw.open("wb") as output:
        render(pose_file, rgb_output=output, art=art)
    if raw.stat().st_size != len(poses) * SIZE * SIZE * 3:
        raise ValueError("Priestess renderer emitted the wrong number of frames")
    candidate = np.memmap(raw, np.uint8, "r", shape=(len(poses), SIZE, SIZE, 3))
    for n, (index, _, event) in enumerate(timeline):
        if event == "turn":
            turn_window = candidate[n - 10:n]
            held = np.array_equal(turn_window, np.broadcast_to(candidate[n - 1], turn_window.shape))
            expected_pivot = timeline[n - 1][2] == "pivot"
            if held == expected_pivot:
                raise ValueError(f"Unexpected hold/pivot output at frame {n}")
            assert not np.array_equal(candidate[n], candidate[n-1])
            assert not np.array_equal(original[index][-1], original[index][-2])

    width, height = 960, 564
    fourcc = cv2.VideoWriter_fourcc(*"VP90")
    path = stage / "comparison.webm"
    writer = cv2.VideoWriter(str(path), fourcc, FPS, (width, height))
    if not writer.isOpened():
        raise RuntimeError("OpenCV VP9 encoder unavailable")
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 20)
    base = Image.new("RGB", (width, height), "#1c2028")
    title = ImageDraw.Draw(base)
    title.text((240, 26), "纯烬艾雅法拉 · 原作模型", anchor="mm", font=font, fill="#ebedf1")
    title.text((720, 26), "普瑞赛斯 · 动作重定向预览", anchor="mm", font=font, fill="#ebedf1")
    try:
        for n, (index, local, event) in enumerate(timeline):
            frame = base.copy()
            pen = ImageDraw.Draw(frame)
            pen.text((20, 547), LABEL[event], anchor="lm", font=font, fill="#ebedf1")
            pen.text((940, 547), f"{n / FPS:06.2f} s   |   40 fps", anchor="rm", font=font, fill="#b9c3d2")
            image = np.array(frame)
            for x, rgb in ((0, original[index][local]), (480, candidate[n])):
                image[48:528, x:x+480] = cv2.resize(rgb, (480, 480), interpolation=cv2.INTER_CUBIC)
            writer.write(cv2.cvtColor(image, cv2.COLOR_RGB2BGR))
    finally:
        writer.release()
    return path


def inspect_video(path, timeline, stage, *, review_seat=False, extra_seat_keyframes=None):
    wanted = {}
    for event in ("walk", "park_walk", "hold", "pivot", "turn", "glance", "wave", "listen",
                  "interact", "sit", "swing", "drowse", "sleep", "wake", "rise", "spell", "egg"):
        indexes = [i for i, (_, _, label) in enumerate(timeline) if label == event]
        if indexes:
            length = next((offset + 1 for offset, (a, b) in enumerate(zip(indexes, indexes[1:]))
                           if b != a + 1), len(indexes))
            frame = indexes[length // 2]
            wanted[frame] = event
    seat_wanted = {}
    if review_seat:
        seat_events = ("sit", "seated", "swing", "rise")
        for clip in sorted({source for source, _, label in timeline if label == "sit"}):
            for event in seat_events:
                indexes = [i for i, (source, _, label) in enumerate(timeline)
                           if source == clip and label == event]
                if not indexes:
                    raise ValueError(f"Seat review is missing {event} in clip {clip}")
                fractions = (.15, .5, .85) if event != "seated" else (.5,)
                for fraction in fractions:
                    i = indexes[int(fraction * (len(indexes) - 1))]
                    seat_wanted[i] = event
        seat_wanted.update(extra_seat_keyframes or {})
        for n, (_, _, event) in enumerate(timeline):
            if event == "seat_join":
                seat_wanted.update({n - 1: "swing_end", n: "seat_join", n + 1: "rise_start"})
    seat_thumbs = {}
    cap = cv2.VideoCapture(str(path))
    if cap.get(cv2.CAP_PROP_FPS) != FPS:
        raise ValueError("Comparison did not decode at 40 fps")
    decoded, thumbs = 0, {}
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if decoded in wanted:
                thumbs[decoded] = cv2.resize(frame, (384, 226), interpolation=cv2.INTER_AREA)
            if decoded in seat_wanted:
                source, local, _ = timeline[decoded]
                event = seat_wanted[decoded]
                # Both panels share the same vertical LCD scale and fixed crop.
                top = 45 if event in {"swing_end", "seat_join", "rise_start"} else 128
                crop = frame[48 + 2*top:48 + 2*(top + 106)]
                tile = np.zeros((132, 480, 3), np.uint8)
                tile[26:] = cv2.resize(crop, (480, 106), interpolation=cv2.INTER_AREA)
                cv2.putText(tile, f"{event} | {source}:{local} | frame {decoded}", (8, 18),
                            cv2.FONT_HERSHEY_SIMPLEX, .49, (228, 228, 228), 1, cv2.LINE_AA)
                seat_thumbs[decoded] = tile
            decoded += 1
    finally:
        cap.release()
    assert decoded == len(timeline) and set(thumbs) == set(wanted)
    sheet = np.full((math.ceil(len(thumbs) / 4) * 226, 4 * 384, 3), 24, np.uint8)
    for i, img in enumerate(thumbs.values()):
        y, x = i // 4 * 226, i % 4 * 384
        sheet[y:y+226, x:x+384] = img
    if not cv2.imwrite(str(stage / "keyframes.jpg"), sheet, [cv2.IMWRITE_JPEG_QUALITY, 93]):
        raise RuntimeError("Cannot write the keyframes sheet")
    if review_seat:
        if set(seat_thumbs) != set(seat_wanted):
            raise ValueError("Seat review is missing decoded keyframes")
        tiles = list(seat_thumbs.values())
        if len(tiles) % 2:
            tiles.append(np.zeros_like(tiles[0]))
        contact = np.vstack([np.hstack(tiles[i:i+2]) for i in range(0, len(tiles), 2)])
        if not cv2.imwrite(str(stage / "seat-keyframes.jpg"), contact,
                           [cv2.IMWRITE_JPEG_QUALITY, 95]):
            raise RuntimeError("Cannot write the seat keyframes sheet")
        wanted.update(seat_wanted)
    return decoded, wanted


def main(runtime, rgb_dir):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    cv2.setNumThreads(1)
    with TemporaryDirectory(dir=OUTPUT) as temporary:
        stage = Path(temporary)
        reference = read_reference(runtime, stage)
        if rgb_dir is None:
            rgb_dir = stage / "eyja"
            bake(runtime, rgb_dir)
        original = load_rgb(rgb_dir, reference["clips"])
        clips, labels, checks = candidate_clips(reference)
        seed, route = shortest_audition(reference["clips"])
        poses, timeline, sections, egg_start = build_timeline(route, clips, labels)
        video = encode(stage, original, poses, timeline)
        count, keyframes = inspect_video(video, timeline, stage)
        events = [{"frame": n, "seconds": n / FPS, "clip": index, "clip_frame": local, "phase": event}
                  for n, (index, local, event) in enumerate(timeline)
                  if n == 0 or (index, event) != (timeline[n-1][0], timeline[n-1][2])
                  or (event != "egg" and local < timeline[n-1][1])]
        report = dict(fps=FPS, frames=count, seconds=count / FPS, scheduler_seed=seed,
                      route=route, source_clips=reference["clips"], sections=sections, events=events,
                      keyframes=keyframes, checks=checks, egg=dict(start=egg_start, frames=96),
                      eyja_source_sha256=hashlib.sha256((ROOT / "tools/eyja_base_scene.cjs").read_bytes()).hexdigest())
        (stage / "timeline.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        del original
        for name in ("keyframes.jpg", "timeline.json", video.name):
            (stage / name).replace(OUTPUT / name)
    print(f"{OUTPUT / video.name} | {count} frames at {FPS} fps | seed {seed} | {route}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, default=RUNTIME)
    parser.add_argument("--eyja-rgb", type=Path, help="RGB directory freshly exported from the accepted source")
    args = parser.parse_args()
    main(args.runtime.resolve(), args.eyja_rgb)
