"""Prepare the two optional examples from artwork already present in this workspace."""

import io
import json

from PIL import Image

from .pipeline import OUTPUT, ROOT, export
from .sequences import build_eyja_sequence_zip
from .server import finished


def original_wing():
    # An earlier folded wing in the same local Ikaros project demonstrates
    # replacing the atlas region without touching the approved body or boots.
    artwork = ROOT.parent / "GD32E230-LaoWang/assets/ikaros/base-patrol/side-parts.png"
    with Image.open(artwork) as sheet:
        image = sheet.crop((1238, 179, 1758, 838))
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def save_example(name, *args, **kwargs):
    job_id = f"{name}-demo"
    folder = OUTPUT / job_id
    result = export(folder, name, *args, **kwargs)
    (folder / "status.json").write_text(json.dumps(finished(job_id, result)), encoding="utf8")


def main():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    wing = original_wing()
    (OUTPUT / "ikaros-demo-wing.png").write_bytes(wing)
    save_example("ikaros", {"walk_speed": .9, "stride": .8, "wing": 1.2, "wing_timing": .8},
                 assets={"wing": wing})
    source = build_eyja_sequence_zip()
    (OUTPUT / "eyja-sequences.zip").write_bytes(source)
    save_example("eyja", {}, sequences=source)


if __name__ == "__main__":
    main()
