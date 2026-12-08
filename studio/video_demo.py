"""Original looping GIF for the Studio's built-in video example."""

from functools import lru_cache
from io import BytesIO
from math import cos, sin, tau

from PIL import Image, ImageDraw


SIZE = 240
FRAME_COUNT = 64
FRAME_MS = 50
STARS = (
    (30, 65, 1), (49, 105, 1), (67, 41, 2), (82, 71, 1), (108, 54, 1),
    (157, 49, 1), (178, 72, 2), (205, 50, 1), (201, 99, 1), (216, 141, 1),
    (190, 176, 1), (169, 193, 2), (114, 186, 1), (81, 200, 1), (41, 171, 2),
)


def _frame(angle: float) -> Image.Image:
    image = Image.new("RGB", (SIZE * 2, SIZE * 2), "#131530")
    draw = ImageDraw.Draw(image)

    def disc(x, y, radius, color):
        draw.ellipse(((x - radius) * 2, (y - radius) * 2,
                      (x + radius) * 2, (y + radius) * 2), fill=color)

    def orbit(phase):
        # Tilt the circular path and project it to an ellipse.
        x, y = 90 * cos(phase), 30 * sin(phase)
        return 120 + 0.94 * x + 0.34 * y, 119 - 0.34 * x + 0.94 * y

    def ring(start, stop, color):
        points = [tuple(round(2 * value) for value in orbit(tau * tick / 128))
                  for tick in range(start, stop + 1)]
        draw.line(points, fill=color, width=3)

    def comet():
        for offset, radius, color in (
            (0.39, 1.5, "#32686d"), (0.29, 2.5, "#4b9189"),
            (0.18, 3.5, "#66bca7"), (0.08, 4.5, "#99e7c9"),
            (0, 5.5, "#edffda"),
        ):
            x, y = orbit(angle - offset)
            disc(x, y, radius, color)

    for index, (x, y, radius) in enumerate(STARS):
        if radius == 2:
            arm = 3 + 1.4 * (1 + sin(angle + index))
            draw.line((2 * (x - arm), 2 * y, 2 * (x + arm), 2 * y), fill="#716ba2", width=2)
            draw.line((2 * x, 2 * (y - arm), 2 * x, 2 * (y + arm)), fill="#716ba2", width=2)
        disc(x, y, 0.8, "#dfc5ec" if radius == 2 else "#a4a0ce")

    # A distant moon remains visible while the comet passes behind the planet.
    moon_phase = -angle + 0.8
    disc(120 + 79 * cos(moon_phase), 119 + 71 * sin(moon_phase), 2.3, "#a4a0ce")

    ring(64, 128, "#56517e")
    comet_in_front = sin(angle - 0.15) >= 0
    if not comet_in_front:
        comet()

    disc(120, 119, 54, "#1e2040")
    disc(120, 119, 46, "#aa6aaa")
    disc(115, 114, 42, "#d892b7")
    disc(111, 111, 37, "#f1b2bd")
    disc(100, 95, 10, "#e19ab7")
    disc(128, 112, 14, "#e19ab7")
    disc(105, 132, 6, "#e19ab7")
    disc(140, 139, 9, "#c47bb1")
    ring(0, 64, "#9f87bd")
    if comet_in_front:
        comet()
    return image.resize((SIZE, SIZE), Image.Resampling.LANCZOS)


@lru_cache(maxsize=1)
def demo_gif() -> bytes:
    """Return the 3.2-second, 240 × 240 animated GIF."""
    frames = [_frame(tau * index / FRAME_COUNT) for index in range(FRAME_COUNT)]
    # Keep a common palette so the antialiased edges do not shimmer.
    samples = Image.new("RGB", (SIZE, SIZE * 8))
    for index, frame in enumerate(frames[::8]):
        samples.paste(frame, (0, index * SIZE))
    palette = samples.quantize(colors=128, dither=Image.Dither.NONE)
    frames = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
    output = BytesIO()
    frames[0].save(output, format="GIF", save_all=True, append_images=frames[1:],
                   duration=FRAME_MS, loop=0, optimize=False)
    return output.getvalue()
