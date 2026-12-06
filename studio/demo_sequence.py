"""Draw the Studio's cream rabbit and package it as an editable PNG sequence."""

from functools import lru_cache
from io import BytesIO
import json
import math
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from PIL import Image, ImageDraw


CANVAS = 200
SUPERSAMPLE = 2
INK = "#473936"
CREAM = "#ffebc8"
SHADE = "#dcb895"
PINK = "#e99a96"


def _frame(action, tick, count):
    image = Image.new("RGBA", (CANVAS * SUPERSAMPLE,) * 2)
    draw = ImageDraw.Draw(image)
    cycle = math.tau * (tick / (count if action == "idle" else count - 1))
    lift = lean = squash = ear_sway = 0
    blink = action == "idle" and 26 <= tick <= 28
    if action == "idle":
        squash = 1.5 * (1 - math.cos(cycle))
        ear_sway = 2.5 * math.sin(cycle)
    elif action == "walk":
        lift = 12 * math.sin(cycle) ** 2
        lean = 4 * math.sin(cycle)
        squash = -2 * math.sin(cycle) ** 2
        ear_sway = -lean
    else:
        lift = 21 * math.sin(cycle / 2) ** 2
        lean = -4 * math.sin(cycle / 2)
        ear_sway = 10 * math.sin(cycle)

    def point(x, y):
        return round(x * SUPERSAMPLE), round(y * SUPERSAMPLE)

    def ellipse(x, y, w, h, color, outline=None):
        draw.ellipse((*point(x, y), *point(x + w, y + h)), color, outline, width=2 * SUPERSAMPLE)

    def ear(x, y, angle, color):
        layer = Image.new("RGBA", (52 * SUPERSAMPLE, 64 * SUPERSAMPLE))
        pen = ImageDraw.Draw(layer)
        pen.rounded_rectangle((*point(14, 4), *point(37, 59)), radius=12 * SUPERSAMPLE,
                              fill=color, outline=INK, width=2 * SUPERSAMPLE)
        pen.rounded_rectangle((*point(20, 10), *point(30, 47)), radius=5 * SUPERSAMPLE, fill=PINK)
        layer = layer.rotate(angle, resample=Image.Resampling.BICUBIC)
        image.alpha_composite(layer, point(x, y))

    ellipse(60, 121 - lift, 22, 19, CREAM, INK)  # tail
    ellipse(102 + lean, 139 - lift, 30, 12, SHADE, INK)
    ellipse(71, 107 - lift + squash, 57, 41 - squash, SHADE, INK)
    ellipse(77, 108 - lift + squash, 46, 37 - squash, CREAM)
    ellipse(74 - lean, 138 - lift, 31, 13, CREAM, INK)

    head_x, head_y = 91 + lean, 89 - lift + squash
    ear(head_x + 5, head_y - 48, -16 - ear_sway * .6, SHADE)
    ear(head_x - 14, head_y - 50, 14 + ear_sway, CREAM)
    ellipse(head_x, head_y, 50, 42, CREAM, INK)
    ellipse(head_x + 25, head_y + 25, 13, 6, PINK)
    if blink:
        draw.line([point(head_x + 28, head_y + 18), point(head_x + 35, head_y + 18)],
                  fill=INK, width=2 * SUPERSAMPLE)
    else:
        ellipse(head_x + 28, head_y + 13, 7, 10, INK)
        ellipse(head_x + 30, head_y + 14, 2, 2, "#fff7e9")
    ellipse(head_x + 43, head_y + 21, 5, 5, INK)
    return image.resize((CANVAS, CANVAS), Image.Resampling.LANCZOS)


@lru_cache(maxsize=1)
def build_demo_sequence_zip() -> bytes:
    result = BytesIO()
    with ZipFile(result, "w") as archive:
        archive.writestr(ZipInfo("info.json"), json.dumps({"origin_x": 100, "source_fps": 40}))
        for action, count in (("idle", 40), ("walk", 33), ("gesture", 25)):
            for tick in range(count):
                png = BytesIO()
                _frame(action, tick, count).save(png, format="PNG")
                archive.writestr(ZipInfo(f"{action}/{tick:04}.png"), png.getvalue(), compress_type=ZIP_DEFLATED)
    return result.getvalue()
