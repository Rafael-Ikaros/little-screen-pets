"""Build the complete Priestess clip library from the accepted segmented-leg rig."""
import json
import subprocess
from pathlib import Path

import numpy as np

from preview_priestess_footwork import candidate_clips, read_reference
from preview_priestess_leg_bind import load_leg_art
from preview_priestess_quiet import quiet_glance, slow_walk
from preview_priestess_seated_legs import replace_legs


def upper_motion(base, native):
    """Keep the original collar, face and tablet tracks on this shared rest pose."""
    def projected(frame, i):
        v = np.asarray(frame["slots"][i]["verts"]).reshape(4, 2).copy()
        v[:,1] -= frame.get("ground", min(f[1] for f in frame["feet"]))
        return v

    home = [projected(native[0], i) for i in (2,3)]
    end = [projected(native[-1], i)-origin for i,origin in zip((2,3),home)]
    poses = []
    for n,frame in enumerate(native):
        t = n / (len(native)-1)
        weight = t*t*(3-2*t)
        slots = list(base["slots"][:2])
        for i in (2,3):
            delta = projected(frame,i)-home[i-2]-weight*end[i-2]
            part = base["slots"][i]
            v = np.asarray(part["verts"]).reshape(4,2) + delta
            slots.append(dict(part,verts=v.ravel().tolist()))
        details = {k:frame[k] for k in ("look","terminal","eyes") if k in frame}
        poses.append(dict(base,slots=slots,action=frame["action"],**details))
    return poses


def dress_walk(samples, standing):
    """Transfer the released gait's joint travel to the six stocking/boot pieces."""
    def joints(slot):
        rows = np.reshape(slot["verts"], (4,2,2))
        hip = .48*rows[0,0]+.52*rows[0,1]
        return np.array([hip, rows[1].mean(0), rows[3].mean(0)]), rows[3,1]-rows[3,0]

    home = samples[0]
    result = []
    for p in samples:
        slots = []
        floor = min(f[1] for f in p["feet"])-min(f[1] for f in home["feet"])
        for i,side in enumerate(standing["slots"][:2]):
            rest, shoe_axis = joints(home["slots"][i])
            live, current_shoe_axis = joints(p["slots"][i])
            layers = []
            for j,part in enumerate(side["layers"]):
                a,b = ((shoe_axis,current_shoe_axis) if j==2
                       else (rest[j+1]-rest[j],live[j+1]-live[j]))
                u,v = a/np.linalg.norm(a),b/np.linalg.norm(b)
                cos,sin = u@v,u[0]*v[1]-u[1]*v[0]
                quad = np.reshape(part["verts"],(4,2))
                local = quad-rest[j]
                rotated = local @ np.array([[cos,sin],[-sin,cos]])
                if j<2:
                    rotated += np.outer(local@a/(a@a),b-v*np.linalg.norm(a))
                layers.append(dict(part,verts=(rotated+live[j]).ravel().tolist()))
            slots.append(dict(side,layers=layers))
        for j in (2,3):
            part = standing["slots"][j]
            delta = np.subtract(p["slots"][j]["verts"],home["slots"][j]["verts"])
            slots.append(dict(part,verts=(np.asarray(part["verts"])+delta).tolist()))
        result.append(dict(standing,x=p["x"],heading=p["heading"],slots=slots,
                           action=p["action"],ground=standing["ground"]+floor))
    return result


def build_clips(stage, runtime):
    art = load_leg_art()
    reference = read_reference(runtime, stage, leg_matrices=True)
    original, labels, _ = candidate_clips(reference)
    sit,timeline,_,_,_ = replace_legs(reference,original,labels,art,seated_only=True)
    seat_events = [event for _,_,event in timeline]
    sampler = Path(__file__).with_name("sample_priestess_patrol.cjs")
    subprocess.run(["node",sampler,runtime,stage,"1735","--quiet-board"],check=True)
    def native(i):
        return json.loads((stage / f"{i}.json").read_text())

    left = dict(sit[-1],x=native(0)[0]["x"],heading=1)
    right = dict(left,x=native(8)[0]["x"])
    sit = [dict(p,x=right["x"],heading=1) for p in sit]
    outward = dress_walk(list(slow_walk(native(1))),left)
    back = dress_walk(list(slow_walk(native("return"),heading=-1)),left)
    travel = right["x"]-left["x"]
    end = dict(right,x=right["x"]+travel)
    # Released clip 9: finish the stride, hold the side view for 16 ticks,
    # switch facing in place, then walk the whole return as a single stride sequence.
    homeward = [*(dict(p,x=p["x"]+travel) for p in outward),*[end]*16,
                dict(end,heading=-1),*back,left]
    clips = {1:[*outward,right],9:[right,*homeward],11:[right,*sit]}
    for i,base in ((0,left),(8,right),(3,left),(4,left)):
        clips[i] = upper_motion(base,native(i))
    for i,base in ((2,left),(10,right)):
        home = native(8)[0]
        glance = list(quiet_glance(native(8)[1:-1],base["x"]))
        clips[i] = upper_motion(base,[home,*glance,home])

    # Insert the board's eyelid, head and breathing tracks after the last
    # swing. Both ends meet the same fully seated pose; the feet rest here.
    nap = native(12)
    closed = [i for i,p in enumerate(nap) if p.get("eyes",0)>0]
    start, stop = closed[0]-6, closed[-1]+12
    split = seat_events.index("seat_join")
    doze = upper_motion(sit[split-1],nap[start:stop+1])
    clips[12] = [right,*sit[:split],*doze,*sit[split:]]
    clips[5] = [left,*(dict(left,eggTick=i) for i in range(96)),left]
    for i,sequence in clips.items():
        for p in sequence:
            for side,slot in zip(("far","near"),p["slots"][:2]):
                if [s["name"] for s in slot["layers"]] != [side+k for k in ("Thigh","Leg","Foot")]:
                    raise ValueError(f"Missing bound leg in clip {i}")
    return art,clips
