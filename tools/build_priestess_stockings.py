"""Repaint the base-rig stocking pieces in Priestess's palette."""
import re
from pathlib import Path

import cv2
import numpy as np
from PIL import Image


ROOT = Path(__file__).resolve().parents[1]
REFERENCE = ROOT / "assets/eyja/patrol/original/build_char_1016_agoat2.atlas"
STUDY = ROOT / "assets/priestess/base-style/leg-study"
PARTS = ("Thigh", "Leg", "Foot")
SIZES = ((64, 116), (60, 144), (84, 46))
# Widths in LCD pixels, perpendicular to the limb. Walk and sit use the
# same values so the stocking has the same volume through the transition.
LIMB_WIDTHS = (16., 21.)
CUFF_TOP = .52


def extract(atlas, page, region):
    pattern = rf"^{region}\n  rotate: (true|false)\n  xy: (\d+), (\d+)\n  size: (\d+), (\d+)"
    rotation, *rect = re.search(pattern, atlas, re.M).groups()
    x, y, w, h = map(int, rect)
    if rotation == "true":
        return page.crop((x, y, x+h, y+w)).transpose(Image.Transpose.ROTATE_270)
    return page.crop((x, y, x+w, y+h))


def upright_alpha(piece, size):
    # The atlas carries the resting slant in its pixels. The destination bone
    # already supplies this angle. Undo the slant before binding the piece.
    alpha = np.asarray(piece.getchannel("A"))
    y, x = np.where(alpha > 100)
    slope, intercept = np.polyfit(y, x, 1)
    out_w = alpha.shape[1]*2
    m = np.float32([[1, -slope, out_w/2-intercept], [0, 1, 0]])
    mask = Image.fromarray(cv2.warpAffine(alpha, m, (out_w, alpha.shape[0])))
    bounds = mask.point(lambda a: 255 if a > 96 else 0).getbbox()
    return np.asarray(mask.crop(bounds).resize(size, Image.Resampling.LANCZOS))


def repaint(alpha, far):
    coverage = np.pad(np.uint8(alpha > 90), 1)
    depth = cv2.distanceTransform(coverage, cv2.DIST_L2, 5)[1:-1, 1:-1]
    ink = np.array([39, 34, 42])
    fabric = np.array([69, 60, 72]) if far else np.array([85, 72, 84])
    fill = np.clip(depth/3, 0, 1)[:, :, None]
    x = np.arange(alpha.shape[1])/alpha.shape[1]
    highlight = 4*np.exp(-((x-.35)/.28)**2)
    rgb = ink + fill*(fabric-ink + highlight[None,:,None])
    return Image.fromarray(np.dstack((rgb.astype(np.uint8), alpha)))


def fit_stocking(alpha, part, cuff):
    # Eyja wears a flared gaiter. Priestess's stocking narrows into a buckle.
    # Retain the two painted end caps, taper the sides, and align the cloth
    # with the actual centre and width of the visible strap on each ankle.
    h,w = alpha.shape
    t = np.arange(h)/(h-1)
    if part == "Thigh":
        scale = np.interp(t,[0,.35,.72,1],[1,1,.97,.94])
        offset = np.zeros(h)
    else:
        row = round(h*CUFF_TOP)
        strap = np.flatnonzero(np.asarray(cuff)[round(h*.72),:,3]>128)
        cloth = np.flatnonzero(alpha[row]>128)
        factor = .93*(strap[-1]-strap[0])/(cloth[-1]-cloth[0])
        scale = np.interp(t,[0,.22,.40,CUFF_TOP,1],[1,1.04,1.04,factor,factor])
        target = strap.mean()
        offset = np.interp(t,[0,.28,CUFF_TOP,1],[0,0,target-w/2,target-w/2])
    yy,xx = np.indices((h,w),dtype=np.float32)
    u = w/2+(xx-w/2-offset[:,None])/scale[:,None]
    return cv2.remap(alpha,u.astype(np.float32),yy,cv2.INTER_LINEAR)


def old_piece(sheet, column, row):
    half = sheet.width//2
    bounds = (0, 550, 1160, sheet.height)
    im = sheet.crop((column*half, bounds[row], (column+1)*half, bounds[row+1]))
    bbox = im.getchannel("A").point(lambda a: 255 if a>75 else 0).getbbox()
    return im.crop(bbox).resize(SIZES[row], Image.Resampling.LANCZOS)


def main():
    atlas = REFERENCE.read_text()
    page = Image.open(REFERENCE.with_suffix(".png")).convert("RGBA")
    old = Image.open(STUDY / "segmented.png").convert("RGBA")
    sheet = Image.new("RGBA", (2*84, sum(h for w,h in SIZES)))
    for col, side in enumerate(("R", "L")):
        y = 0
        for i, (part, size) in enumerate(zip(PARTS, SIZES)):
            if part == "Foot":
                tile = old_piece(old, col, i)
            else:
                ref = extract(atlas, page, f"F_{side}_{part}")
                cuff = old_piece(old, col, 1)
                # Fill the binding width with the footwear itself; the empty
                # margins around the source cuff were sized for a slender calf.
                if part == "Leg":
                    strip = cuff.crop((0,round(cuff.height*.72),*cuff.size))
                    l,_,r,_ = strip.getchannel("A").point(lambda a: 255 if a>80 else 0).getbbox()
                    cuff = cuff.crop((l-2,0,r+2,cuff.height)).resize(cuff.size,Image.Resampling.LANCZOS)
                alpha = fit_stocking(upright_alpha(ref, size), part, cuff)
                tile = repaint(alpha, far=bool(col))
                if part == "Leg":
                    # Retain the buckle and crossed grey straps of her own design.
                    start = round(size[1]*CUFF_TOP)
                    strap = cuff.crop((0,round(size[1]*.72),*size))
                    tile.paste(strap.resize((size[0],size[1]-start),Image.Resampling.LANCZOS),(0,start))
            sheet.paste(tile, (84*col, y))
            y += size[1]
    sheet.save(STUDY / "base-stockings.png")


if __name__ == "__main__":
    main()
