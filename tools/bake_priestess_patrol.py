"""Bake the accepted full-body rig into a v3 offline patrol pack."""
import argparse
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import cv2
import numpy as np

import build_patrol_pack
from render_priestess_base import OUT, render
from preview_priestess_quiet import quiet_glance, slow_walk


def apply_quiet_motion(staging):
    def read(name):
        return json.loads((staging/f"{name}.json").read_text())

    def write(i, poses):
        (staging/f"{i}.json").write_text(json.dumps(poses))

    left, case = read(0)[0], dict(read(8)[0], heading=1)
    rest = read(8)[1:-1]
    for i in (8,11,12):
        write(i,[dict(p,heading=1) for p in read(i)])
    for i,anchor in ((2,left),(10,case)):
        write(i,[anchor,*quiet_glance(rest,anchor["x"]),anchor])
    outward = list(slow_walk(read(1)))
    write(1,[*outward,case])
    # Finish the stride before changing facing at each end of the deck.
    back = list(slow_walk(read("return"),heading=-1))
    write(9,[case,*(dict(p,x=p["x"]+39) for p in outward),
             *([dict(case,x=161)]*16),dict(case,x=161,heading=-1),*back,left])


def board_preview(package):
    data=package.read_bytes()
    colors=build_patrol_pack.expanded_rgb(np.frombuffer(data,"<u2",256,64)).astype(np.uint8)
    dest=package.with_name("board-preview.webm")
    writer=cv2.VideoWriter(str(dest),cv2.VideoWriter_fourcc(*"VP90"),40,(240,240))
    if not writer.isOpened():
        raise RuntimeError("Cannot open board preview")
    node=0
    total=0
    excerpt=cv2.VideoWriter(str(package.with_name("glitch-preview.webm")),cv2.VideoWriter_fourcc(*"VP90"),40,(240,240))
    after_egg=0
    try:
        if not excerpt.isOpened():
            raise RuntimeError("Cannot open close-up preview")
        for clip in (0,2,3,1,8,11,9,4,5,1,10,12,9):
            assert clip//8==node
            _,count,table,_=build_patrol_pack.CLIP.unpack_from(data,576+16*clip)
            for i in range(count):
                start,flags=build_patrol_pack.FRAME.unpack_from(data,table+8*i)
                if i==0:
                    assert flags & build_patrol_pack.KEY
                    pixels=np.frombuffer(data,np.uint8,57600,start).reshape(240,240).copy()
                    continue
                if flags:
                    build_patrol_pack.decode_delta(data[start:start+flags],pixels)
                frame=cv2.cvtColor(colors[pixels],cv2.COLOR_RGB2BGR)
                writer.write(frame)
                if clip==4 and i>=count-24 or clip==5 or after_egg:
                    excerpt.write(frame)
                if after_egg:
                    after_egg-=1
                total+=1
            if clip==5:
                after_egg=28
            if clip%8==1:
                node^=1
    finally:
        writer.release()
        excerpt.release()
    check=cv2.VideoCapture(str(dest))
    assert check.get(5)==40 and sum(1 for _ in iter(lambda:check.read()[0],False))==total
    check.release()


def bake(runtime):
    with TemporaryDirectory() as temp:
        staging=Path(temp)
        sampler=Path(__file__).with_name("sample_priestess_patrol.cjs")
        subprocess.run(["node", sampler, runtime, staging, "1735", "--quiet-board"],check=True)
        apply_quiet_motion(staging)
        ids=sorted(int(p.stem) for p in staging.glob("*.json") if p.stem.isdecimal())
        for i in ids:
            with (staging/f"{i}.rgb").open("wb") as raw:
                render(staging/f"{i}.json",rgb_output=raw)
        build_patrol_pack.build(staging,OUT/"patrol.bin",release=True,clip_ids=ids)
    board_preview(OUT/"patrol.bin")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime",type=Path)
    bake(parser.parse_args().runtime)
