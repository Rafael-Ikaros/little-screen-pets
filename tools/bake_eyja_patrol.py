"""Export the accepted mixed scene as 16 headerless 240×240 RGB888 clips at 40 fps."""
import argparse
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import cv2
import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "assets/eyja/patrol"
FPS = 40


def shoreline(background):
    # A low outcrop gives the base's chair pose a surface under the hips.
    scene = background.resize((720, 720), Image.Resampling.BICUBIC)
    brush = ImageDraw.Draw(scene)
    def facet(points, color):
        # Broad top for the reclining pose, with a short front face behind
        # the dangling shoes. Texture comes from the surrounding shore.
        brush.polygon([((125+(x-125)*2.18)*3,(169+(y-156)*.72)*3)
                       for x,y in points], fill=color)
    facet([(83,198),(87,178),(94,163),(109,156),(138,154),(151,158),
           (161,177),(164,194),(150,201),(118,204),(96,202)], '#344161')
    facet([(87,178),(94,163),(109,156),(138,154),(151,158),(145,163),
           (114,167),(99,174)], '#8b90aa')
    facet([(94,163),(109,156),(138,154),(146,156),(124,159),(107,161)], '#b2adc2')
    facet([(88,180),(99,174),(114,167),(145,163),(130,170),(115,177),
           (94,194),(84,198)], '#616b89')
    facet([(115,177),(142,166),(151,160),(160,178),(148,189),(119,196),
           (103,196)], '#495774')
    facet([(85,198),(110,198),(141,192),(160,181),(163,194),
           (150,201),(118,204),(96,202)], '#354663')
    # Use the painted ridge from the same background for the surface texture.
    # Preserve the softly lit facets of the foreground rock underneath it.
    rim = (32*3,166*3,215*3,206*3)
    local = scene.crop(rim)
    original = background.resize(scene.size, Image.Resampling.BICUBIC).crop(rim)
    mask = np.max(np.abs(np.asarray(local,dtype=int)-np.asarray(original,dtype=int)),axis=2)>0
    stone = background.crop((150,159,232,195)).resize(local.size,Image.Resampling.BICUBIC)
    scene.paste(Image.blend(local,stone,.50),rim[:2],Image.fromarray(np.uint8(mask)*255))
    return np.asarray(scene.resize((240,240),Image.Resampling.LANCZOS), dtype=np.float32)

SIZE = 240
SOURCE_BYTES = (SIZE * 2) ** 2 * 4
DEST = ROOT / "firmware/output/patrol-frames"


def bake(runtime, destination):
    cv2.setNumThreads(1)
    bg = shoreline(Image.open(ROOT / "assets/eyja/patrol/background.png")
                   .convert("RGB").resize((SIZE, SIZE)))
    destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as directory:
        staging = Path(directory)
        shutil.copyfile(runtime, staging / "ark-spine-runtime.js")
        for asset, name in (
            ("original/build_char_1016_agoat2.png", "ark-walk.rgba"),
            ("battle/Front/char_1016_agoat2.png", "battle-Front.rgba"),
        ):
            with Image.open(OUTPUT / asset) as texture:
                (staging / name).write_bytes(texture.convert("RGBA").tobytes())

        first, last, counts, bounds = {}, {}, {}, {}
        renderer = Path(__file__).with_name("eyja_base_scene.cjs")
        with (staging / "renderer.log").open("w+b") as log, ExitStack() as stack:
            proc = stack.enter_context(subprocess.Popen(
                ["node", str(renderer), str(staging), "735", "--mixed", "--patrol"],
                stdout=subprocess.PIPE, stderr=log,
            ))
            stack.callback(proc.kill)
            previous = -1
            clip = None
            while tag := proc.stdout.read(1):
                index = tag[0]
                data = proc.stdout.read(SOURCE_BYTES)
                if len(data) != SOURCE_BYTES or not previous <= index < 16:
                    raise ValueError(f"Corrupt renderer stream at clip {index}")
                if index != previous:
                    if clip is not None:
                        clip.close()
                    clip = stack.enter_context((staging / f"{index}.rgb").open("wb"))
                    previous = index
                fg = cv2.resize(np.frombuffer(data, np.uint8).reshape(SIZE*2, SIZE*2, 4),
                                (SIZE, SIZE), interpolation=cv2.INTER_AREA)
                y, x = np.nonzero(fg[:, :, 3])
                box = (int(x.min()), int(y.min()), int(x.max()), int(y.max()))
                if min(box[:2]) < 1 or max(box[2:]) >= SIZE - 1:
                    raise ValueError(f"Clip {index}, frame {counts.get(index, 0)} reaches edge: {box}")
                left, top, right, bottom = bounds.get(index, box)
                bounds[index] = [min(left, box[0]), min(top, box[1]),
                                 max(right, box[2]), max(bottom, box[3])]
                rgb = (fg[:, :, :3] + bg * (1 - fg[:, :, 3:] / 255)).clip(0, 255)
                pixels = rgb.astype(np.uint8).tobytes()
                clip.write(pixels)
                first.setdefault(index, pixels)
                last[index] = pixels
                counts[index] = counts.get(index, 0) + 1
            log.seek(0)
            diagnostic = log.read().decode()
            if proc.wait():
                raise RuntimeError(diagnostic)
            clips = json.loads(diagnostic)

        if len(counts) != 16 or counts != {clip["id"]: clip["frames"] for clip in clips}:
            raise ValueError("Renderer clip counts disagree")
        for clip in clips:
            index, target = clip["id"], clip["target"]
            if first[index] != first[index // 8 * 8] or last[index] != first[target * 8]:
                raise ValueError(f"Noncanonical boundary in clip {index}")
            clip.update(seconds=counts[index] / FPS, bounds=bounds[index])
        for index in range(16):
            (staging / f"{index}.rgb").replace(destination / f"{index}.rgb")
    print(json.dumps({
        "fps": FPS, "total_frames": sum(counts.values()), "clips": clips,
        "canonical_sha256": [hashlib.sha256(first[index]).hexdigest() for index in (0, 8)],
    }, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, default=DEST.parent / "ark-spine-runtime.js")
    parser.add_argument("--output", type=Path, default=DEST)
    args = parser.parse_args()
    bake(args.runtime, args.output)
