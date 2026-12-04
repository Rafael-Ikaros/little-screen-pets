"""Export a 40 FPS solo audition that visits every Priestess activity."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from preview_priestess_footwork import FPS, ROOT, RUNTIME
from priestess_full_patrol import build_clips
from render_priestess_base import render

OUTPUT = ROOT / "firmware/output/priestess-settled-patrol"
ROUTE = (0,1,8,10,11,9,4,3,2,1,12,9,5,0)


def check_settled_turns(frames):
    # Frame numbers in the published 5.5 s return exclude its entry anchor.
    playback = frames[1:]
    changes = [i for i in range(1,len(playback))
               if playback[i]["heading"]!=playback[i-1]["heading"]]
    if len(playback)!=220 or changes!=[97,219]:
        raise ValueError("Deck-end turns differ from the approved return")
    for i in range(81,97):
        if playback[i]["slots"]!=playback[81]["slots"] or playback[i]["x"]!=161:
            raise ValueError("Right turn must hold the settled side view for 16 ticks")
    for i,x in zip(changes,(161,83)):
        if playback[i-1]["x"]!=x or playback[i]["x"]!=x:
            raise ValueError("Facing changed before the feet stopped")
    if any(p["slots"][3]["name"]!="head8" or "look" in p for p in frames):
        raise ValueError("Camera-facing pose leaked into a deck-end turn")


def main():
    OUTPUT.mkdir(parents=True,exist_ok=True)
    cv2.setNumThreads(1)
    with TemporaryDirectory(dir=OUTPUT) as tmp:
        stage = Path(tmp)
        art,clips = build_clips(stage,RUNTIME)
        check_settled_turns(clips[9])
        if set(ROUTE)!=set(clips):
            raise ValueError("Audition omits an activity")
        poses,sections = [],[]
        for clip in ROUTE:
            frames = clips[clip]
            if poses and any(poses[-1][k]!=frames[0][k] for k in ("x","heading")):
                raise ValueError(f"Wrong entry anchor for {clip}")
            sections.append(dict(clip=clip,first=len(poses)))
            poses.extend(frames[int(bool(poses)):])
        pose_file = stage/"poses.json"
        pose_file.write_text(json.dumps(poses,separators=(",",":")))
        raw = stage/"patrol.rgb"
        with raw.open("wb") as f:
            render(pose_file,rgb_output=f,art=art)
        video = stage/"full-patrol.webm"
        writer = cv2.VideoWriter(str(video),cv2.VideoWriter_fourcc(*"VP90"),FPS,(480,480))
        if not writer.isOpened():
            raise RuntimeError("Cannot open VP9 encoder")
        try:
            with raw.open("rb") as stream:
                for _ in poses:
                    rgb=np.frombuffer(stream.read(240*240*3),np.uint8).reshape(240,240,3)
                    writer.write(cv2.resize(cv2.cvtColor(rgb,cv2.COLOR_RGB2BGR),(480,480),
                                            interpolation=cv2.INTER_NEAREST))
        finally:
            writer.release()
        cap=cv2.VideoCapture(str(video))
        first_return = next(s["first"] for s in sections if s["clip"]==9)
        length = len(clips[9])-1
        excerpt = stage/"settled-turns.webm"
        turn_writer=cv2.VideoWriter(str(excerpt),cv2.VideoWriter_fourcc(*"VP90"),FPS,(480,480))
        if not turn_writer.isOpened():
            raise RuntimeError("Cannot open turn preview")
        timestamps=[]
        try:
            while cap.grab():
                if first_return<=len(timestamps)<first_return+length:
                    ok,frame=cap.retrieve()
                    if not ok: raise ValueError("Cannot decode turn frame")
                    turn_writer.write(frame)
                timestamps.append(cap.get(cv2.CAP_PROP_POS_MSEC))
        finally:
            turn_writer.release()
            cap.release()
        if len(timestamps)!=len(poses) or not np.allclose(np.diff(timestamps),1000/FPS):
            raise ValueError("Encoded timeline differs from the source")
        report=dict(fps=FPS,frames=len(poses),sections=sections,clips={i:len(s) for i,s in clips.items()},
                    sleep=[i for i,p in enumerate(poses) if p.get("eyes",0)==1][::40])
        excerpt.replace(OUTPUT/excerpt.name)
        video.replace(OUTPUT/video.name)
        (OUTPUT/"timeline.json").write_text(json.dumps(report,indent=2))
        print(report,flush=True)


if __name__=="__main__":
    main()
