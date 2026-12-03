"""Render the deck portrait and export a preview from the verified board package."""
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np

import build_patrol_pack as packer

OUT = Path(__file__).resolve().parents[1] / "assets/priestess/deck"
SIDE = 240
FPS = 40
FRAMES = (141, 77, 85, 105, 145, 113, 129, 117)


def ease(x):
    x = np.clip(x, 0, 1)
    return x*x*(3-2*x)


class Portrait:
    def __init__(self):
        art = OUT / "art"
        self.faces = {}
        for i in range(1, 11):
            rgba = cv2.cvtColor(cv2.imread(str(art/f"face-{i}.png"), cv2.IMREAD_UNCHANGED), cv2.COLOR_BGRA2RGBA)
            rgba[:, :, :3] = np.rint(rgba[:, :, :3] * (rgba[:, :, 3:] / 255))
            self.faces[i] = cv2.resize(rgba, (288, 252), interpolation=cv2.INTER_AREA)
        bg = cv2.cvtColor(cv2.imread(str(art/"deck.jpg")), cv2.COLOR_BGR2RGB)
        self.bg = cv2.GaussianBlur(cv2.resize(bg, (SIDE, SIDE), interpolation=cv2.INTER_AREA), (5,5), 1)
        self.y, self.x = np.mgrid[:SIDE, :SIDE].astype(np.float32)
        self.head = 1 - ease((self.y-57)/165)

    def frame(self, clip, n):
        node, action = divmod(clip, 8)
        t = n / (FRAMES[action]-1)
        base = (1, 8)[node]
        other = (8, 1)[node]
        transition = ease((t-.12)/.76)
        pulse = np.sin(np.pi*t)**2
        pose = node
        expression = (base, other, 4, 5, 9, 10, 6, 7)[action]
        if action == 1:
            pose = node+(1-2*node)*transition
        blend = transition if action == 1 else ease(t/.34)*ease((1-t)/.34)
        img = cv2.addWeighted(self.faces[base], 1-blend, self.faces[expression], blend, 0)
        if action in (0, 2, 5):
            blink = max(0., 1-abs(n-FRAMES[action]*.62)/3.5)
            img = cv2.addWeighted(img, 1-blink, self.faces[9], blink, 0)
        # Lower torso stays fixed; movement increases towards the hairline.
        dx = (1.5*pose + (.50 if action != 2 else 2.1)*pulse)*self.head
        dy = (-1.15*pulse + (1.8*pulse if action == 4 else 0))*self.head
        fg = cv2.remap(img, self.x+9-dx, self.y-13-dy, cv2.INTER_LINEAR)
        rgb = np.clip(fg[:,:,:3] + self.bg*(1-fg[:,:,3:]/255), 0, 255)
        if action >= 5 and n not in (0, FRAMES[action]-1):
            # One short constellation per accent; the deck itself stays still.
            for j in range(4):
                phase = np.clip((t-.09*j)/.65, 0, 1)
                px = (25,43,22,62)[j] + 2*(action-6) + 3*phase
                py = (90,78,61,54)[j] - 8*phase
                dist = (self.x-px)**2 + (self.y-py)**2
                a = np.exp(-dist/3.)*(np.sin(phase*np.pi)**2)*.85
                rgb += a[:,:,None]*(np.array([216,210,245])-rgb)
        return rgb.round().astype(np.uint8)


def preview(path):
    data = path.read_bytes()
    palette = packer.expanded_rgb(np.frombuffer(data, dtype="<u2", count=256, offset=64)).astype(np.uint8)
    writer = cv2.VideoWriter(str(OUT/"preview.webm"), cv2.VideoWriter_fourcc(*"VP90"),
                             FPS, (SIDE, SIDE))
    if not writer.isOpened():
        raise RuntimeError("The OpenCV build needs VP9 video encoding support")
    try:
        for clip in (0, 2, 1, 12, 14, 9, 3):
            _, count, table, _ = packer.CLIP.unpack_from(data, 576+clip*16)
            for frame in range(count):
                start, flags = packer.FRAME.unpack_from(data, table+8*frame)
                if flags & packer.KEY:
                    pixels = np.frombuffer(data, np.uint8, SIDE*SIDE, start).reshape(SIDE,SIDE).copy()
                    if clip == 0:
                        cv2.imwrite(str(OUT/"portrait.png"), cv2.cvtColor(palette[pixels], cv2.COLOR_RGB2BGR))
                    continue
                if flags:
                    packer.decode_delta(data[start:start+flags], pixels)
                writer.write(cv2.cvtColor(palette[pixels], cv2.COLOR_RGB2BGR))
    finally:
        writer.release()


if __name__ == "__main__":
    portrait = Portrait()
    package = OUT/"priestess.bin"
    with TemporaryDirectory() as tmp:
        frames = Path(tmp)
        for clip in range(16):
            with (frames/f"{clip}.rgb").open("wb") as f:
                for i in range(FRAMES[clip%8]):
                    f.write(portrait.frame(clip,i).tobytes())
        packer.build(frames, package, lcd_spi_hz=32_000_000)
    preview(package)
