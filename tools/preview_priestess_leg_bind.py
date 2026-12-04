"""Bind Priestess's stocking and boot textures to Eyja's six evaluated Spine bones."""
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from build_priestess_base import UPPER_SIZES, fit_jaw, pose, smooth, vertices
from preview_priestess_footwork import ROOT, RUNTIME, read_reference, transform_quad
from render_priestess_base import S, load_art, paint, render
from build_priestess_stockings import CUFF_TOP, LIMB_WIDTHS, PARTS, SIZES, STUDY

OUT = ROOT / "firmware/output/priestess-segmented-legs"
NAMES = ("far", "near")
FPS = 40


def save(name, data):
    (OUT / name).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf8")


def load_leg_art():
    art = load_art()
    sheet = Image.open(STUDY / "base-stockings.png").convert("RGBA")
    for column, side in enumerate(("near", "far")):
        x, y = column*(sheet.width//2), 0
        for part,(w,h) in zip(PARTS,SIZES):
            tile = sheet.crop((x,y,x+w,y+h)).convert("RGBa")
            art[side+part]=np.asarray(tile)[:,:,[2,1,0,3]].copy()
            y += h
    art["continuous_stockings"] = True
    art["stocking_cuff_top"] = CUFF_TOP
    return art


def outsole(slot, p, art):
    crop, layer = paint(slot, p, art)
    alpha = np.zeros((240*S, 240*S), np.uint8)
    alpha[crop] = layer[:, :, 3]
    mask = cv2.resize(alpha, (240, 240), interpolation=cv2.INTER_AREA) > 127
    y = np.where(mask.any(1))[0][-1]
    xs = np.where(mask[y])[0]
    return np.array([(xs[0]+xs[-1])/2, y])


def pivot_texture(a, b, t):
    # Match the outline of each stocking and boot row before blending the laces.
    # The opposite view has already been mirrored into the planted shoe's space.
    yy, xx = np.indices(a.shape[:2], dtype=np.float32)
    edges = []
    for img in (a, b):
        mask = img[:,:,3] > 64
        valid = np.flatnonzero(mask.any(1))
        left = np.interp(yy[:,0], valid, mask[valid].argmax(1))
        right = np.interp(yy[:,0], valid, img.shape[1]-1-mask[valid,::-1].argmax(1))
        edges.append((left[:,None],right[:,None]))
    lo, hi = [(1-t)*v+t*w for v,w in zip(*edges)]
    inset = (hi-lo)*.09*np.sin(np.pi*t)
    u = (xx-lo-inset)/np.maximum(1,hi-lo-2*inset)
    layers = [cv2.remap(img,(l+u*(r-l)).astype(np.float32),yy,cv2.INTER_LINEAR)
              for img,(l,r) in zip((a,b),edges)]
    return cv2.addWeighted(layers[0],1-t,layers[1],t,0)


def pivot(poses, art, rest):
    # The source holds for ten ticks and flips on tick 80. Keep both journey
    # endpoints; pivot the feet successively inside that same time budget.
    outgoing, incoming = poses[69], poses[80]
    heading = outgoing["heading"]
    tracks = [[],[]]
    for n in range(70,80):
        t = (n-69)/11
        p = dict(outgoing, slots=[])
        for i,name in enumerate(NAMES):
            a, b = outgoing["slots"][i], incoming["slots"][1-i]
            phase = float(smooth(2*t-i))
            lift = np.sin(np.pi*phase)*2.5
            layers=[]
            for part,other in zip(a["layers"],b["layers"]):
                start=np.array(part["verts"]).reshape(4,2)
                end=np.array(other["verts"]).reshape(4,2)[[3,2,1,0]].copy()
                end[:,0]*=-1
                mesh=(1-phase)*start+phase*end
                mesh[:,1]+=lift*np.clip(1-start[:,1]/65,0,1)
                key=part["name"]+f"Pivot{n}"
                if key not in art:
                    art[key]=pivot_texture(art[part["name"]],art[other["name"]][:,::-1],phase)
                layers.append(dict(name=part["name"],texture=key,verts=mesh.ravel().tolist()))
            slot=dict(name=name,layers=layers,stocking_joint=True)
            ref=(1-phase)*outsole(a,outgoing,art)+phase*outsole(b,incoming,art)
            ref[1]-=lift
            offset=ref-outsole(slot,p,art)
            for layer in layers:
                quad=np.reshape(layer["verts"],(4,2))+[heading*offset[0],-offset[1]]
                layer["verts"]=quad.ravel().tolist()
            p["slots"].append(slot)
            tracks[i].append(dict(tick=n,planted=phase in (0.,1.),xy=outsole(slot,p,art).tolist()))
        yaw = np.cos(np.pi*float(smooth(t)))
        _, upper = pose(rest["joints"],rest["joints"])
        fit_jaw(upper,abs(yaw))
        for prefix,part,size in zip(("coat","head"),upper,UPPER_SIZES):
            v=np.asarray(transform_quad(part,size)).reshape(-1,2)
            if yaw<0:
                v[:,0] *= -1
            p["slots"].append(dict(name=prefix+str(round(abs(yaw)*8)),verts=v.ravel().tolist()))
        poses[n]=p
    for i,track in enumerate(tracks):
        track.insert(0,dict(tick=69,planted=True,xy=outsole(outgoing["slots"][i],outgoing,art).tolist()))
        track.append(dict(tick=80,planted=True,xy=outsole(incoming["slots"][1-i],incoming,art).tolist()))
    return tracks


def matrices(frame, center):
    # Map the source rig's native units into the proportions of the Priestess artwork.
    project = np.array([[.39, 0, 16*.39-center], [0, .42, 10-33.5*.42], [0, 0, 1]])
    return {name: project @ np.vstack((np.reshape(bone["matrix"], (2, 3)), [0, 0, 1]))
            for name, bone in frame["legBones"].items()}


def bind(rest):
    legs, _ = pose(rest["joints"], rest["joints"])
    raw = [vertices(leg, i).reshape(4, 2, 2) for i, leg in enumerate(legs)]
    center = np.mean([mesh[-1, :, 0].mean() for mesh in raw])
    rest_matrices = matrices(rest, center)
    skins = []
    for side, mesh in zip("LR", raw):
        mesh[:, :, 0] -= center
        chain = [f"F_{side}_{part}" for part in ("Thigh", "Leg", "Foot")]
        assert [rest["legBones"][b]["parent"] for b in chain[1:]] == chain[:-1]
        sole=mesh[-1].mean(0)
        hip,knee=[rest_matrices[b][:2,2] for b in chain[:2]]
        ankle=sole+[-3.6,5]
        def limb(start, end, width, above, below):
            axis=(end-start)/np.linalg.norm(end-start)
            half=np.array([-axis[1],axis[0]])*(width/2)
            top=start-above*axis
            bottom=end+below*axis
            return np.array([bottom-half,top-half,top+half,bottom+half])
        quads=[limb(hip,knee,LIMB_WIDTHS[0],4,4.2),limb(knee,ankle,LIMB_WIDTHS[1],4.8,1.8),
               sole+np.array([[-13.9,0],[-13.9,14.2],[13.9,14.2],[13.9,0]])]
        local=[np.c_[q,np.ones(4)] @ np.linalg.inv(rest_matrices[bone]).T for q,bone in zip(quads,chain)]
        skins.append((chain,local,sole))
    return center, rest_matrices, skins


def boot_goals(samples, side, sole, rest_matrices, center, switch):
    # Each passage is one authored stride. The leading boot travels first, the
    # other takes over at the support exchange, then both stop at the end mark.
    chain = f"F_{side}_Foot"
    begin, end = (1, switch) if side == "L" else (switch, 68)
    moving = samples[:-1]  # the last canonical frame faces the other way
    heading = moving[0]["heading"]
    x = np.array([s["x"] for s in moving])
    ankle = np.array([matrices(s, center)[chain][:2, 2] for s in moving])
    travel = x + heading*(sole[0] + ankle[:, 0]-rest_matrices[chain][0, 2])
    initial, final = x[0]+heading*sole[0], x[-1]+heading*sole[0]
    t = np.clip((np.arange(len(moving))-begin)/(end-begin), 0, 1)
    offsets = (1-smooth(t))*(initial-travel[begin])+smooth(t)*(final-travel[end])
    goal = np.where(t<=0, initial, np.where(t>=1, final, travel+offsets))
    return (goal-x)*heading, (begin, end)


def skin_clip(samples, binding, art):
    rest = samples[0]
    center, rest_matrices, skins = binding
    levels = np.array([[p["joints"][f"F_{s}_Foot"][1] for s in "LR"] for p in samples])
    switch = next(i for i in range(20, 55) if levels[i, 0] < levels[i, 1])
    goals = [boot_goals(samples, s, skin[-1], rest_matrices, center, switch)
             for s, skin in zip("LR", skins)]
    poses, measurements = [], []
    for n, frame in enumerate(samples):
        m = matrices(frame, center)
        slots, feet, checks = [], [], []
        legs, upper = pose(frame["joints"], rest["joints"])
        for i, (chain, local, sole) in enumerate(skins):
            thigh, shin, boot = chain
            gx, (begin, end) = goals[i]
            airborne = begin < n < end
            t = (n-begin)/(end-begin)
            envelope = smooth(t/.18)*smooth((1-t)/.18) if airborne else 0.
            lift = max(0., (levels[n,i]-levels[n,1-i])*.42)*envelope
            angle = frame["joints"][boot][2]-rest["joints"][boot][2]
            angle = np.radians(np.clip((angle+180)%360-180, -28, 24)*envelope)
            rot = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
            rest_boot = rest_matrices[boot]
            current_boot = m[boot].copy()
            current_boot[:2,:2] = rot @ rest_boot[:2,:2]
            predicted = current_boot[:2,2]+rot @ (sole-rest_boot[:2,2])
            target = np.array([gx[n] if n<len(gx) else sole[0], sole[1]+lift])
            shift = target-predicted
            # Move the ankle constraint of this chain. The small pelvis offset
            # stays under the coat and retains the original signed knee angle.
            transforms = np.stack([m[thigh], m[shin], current_boot])
            transforms[:, :2, 2] += shift
            layers=[]
            for part,coords,matrix in zip(("Thigh","Leg","Foot"),local,transforms):
                quad=(coords @ matrix.T)[:,:2]
                layers.append(dict(name=NAMES[i]+part,verts=quad.ravel().tolist()))
            slots.append(dict(name=NAMES[i],layers=layers,stocking_joint=True))
            feet.append(target.tolist())
            joint = transforms[:,:2,2]
            a,b = joint[0]-joint[1],joint[2]-joint[1]
            angle_deg = np.degrees(np.arccos(np.clip(a@b/(np.linalg.norm(a)*np.linalg.norm(b)),-1,1)))
            checks.append(dict(planted=not airborne,knee_flex_deg=180-angle_deg))
        fit_jaw(upper,1)
        for name, part, size in zip(("coat8","head8"),upper,UPPER_SIZES):
            slots.append(dict(name=name, verts=transform_quad(part,size)))
        p=dict(x=frame["x"], heading=frame["heading"], ground=0., feet=feet, stance=None,
               action="Relax" if n==len(samples)-1 else frame["name"],slots=slots)
        for slot,check in zip(slots,checks):
            check["sole_lcd"]=outsole(slot,p,art).tolist()
        poses.append(p)
        measurements.append(checks)
    return poses,measurements


def encode(original, new, order):
    path=OUT/"legs-40fps.webm"
    writer=cv2.VideoWriter(str(path),cv2.VideoWriter_fourcc(*"VP90"),FPS,(960,708))
    if not writer.isOpened():
        raise RuntimeError("VP9 encoder unavailable")
    font=ImageFont.truetype("C:/Windows/Fonts/msyh.ttc",20)
    try:
        for n,(clip,idx) in enumerate(order):
            base=Image.new("RGB",(960,708),"#19212b")
            pen=ImageDraw.Draw(base)
            for pos,title in ((240,"纯烬艾雅法拉 · 原作骨骼"),(720,"普瑞赛斯 · 分件腿图")):
                pen.text((pos,20),title,font=font,anchor="mm",fill="white")
            label="慢走" if 0<idx<=56 else "收步" if 56<idx<=69 else "换向" if idx>=70 and n<176 else "站定"
            pen.text((16,683),label,font=font,anchor="lm",fill="white")
            pen.text((940,683),f"{n/FPS:.2f} s   /   40 FPS",font=font,anchor="rm",fill="#ced9e4")
            canvas=np.array(base)
            for col,rgb in enumerate((original[clip][idx],new[n])):
                x=480*col
                canvas[40:520,x:x+480]=cv2.resize(rgb,(480,480),interpolation=cv2.INTER_CUBIC)
                # Fixed camera and ruler, with the same crop on both LCDs.
                canvas[528:666,x:x+480]=cv2.resize(rgb[173:219,40:200],(480,138),interpolation=cv2.INTER_NEAREST)
                for xx in range(0,160,10):
                    cv2.line(canvas,(x+3*xx,660),(x+3*xx,665),(173,192,195),1)
                cv2.line(canvas,(x,660),(x+479,660),(154,180,185),1)
            writer.write(cv2.cvtColor(canvas,cv2.COLOR_RGB2BGR))
    finally:
        writer.release()
    cap=cv2.VideoCapture(str(path))
    assert cap.get(cv2.CAP_PROP_FPS)==FPS
    frames=0
    sheet=[]
    while True:
        ok,img=cap.read()
        if not ok: break
        if frames in (16,32,44,56,87,90,95,128): sheet.append(cv2.resize(img,(480,354)))
        frames+=1
    cap.release()
    assert frames==len(order)
    cv2.imwrite(str(OUT/"keyframes.jpg"),np.vstack([np.hstack(sheet[i:i+2]) for i in range(0,len(sheet),2)]))


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    ref=read_reference(RUNTIME,OUT,leg_matrices=True)
    binding=bind(ref["frames"][1][0])
    exported={}
    for name,(chain,local,sole) in zip(NAMES,binding[2]):
        for bone,coords,part in zip(chain,local,("Thigh","Leg","Foot")):
            exported[name+part]=dict(bone=bone,source_bone_index=ref["frames"][1][0]["legBones"][bone]["index"],
                                      local_quad=coords[:,:2].tolist())
    save("leg-bindings.json",exported)
    art=load_leg_art()
    clips={}
    originals={}
    results={}
    for clip in (1,9):
        p=ref["frames"][clip]
        clips[clip],checks=skin_clip(p,binding,art)
        pivot_tracks=pivot(clips[clip],art,p[0])
        runs=[]
        for leg,name in enumerate(NAMES):
            start=None
            for n,c in enumerate(checks):
                planted=c[leg]["planted"] and n<70
                if planted and start is None: start=n
                if not planted and start is not None:
                    xy=np.array([s[leg]["sole_lcd"] for s in checks[start:n]])
                    runs.append(dict(leg=name,first=start,last=n-1,span_xy_px=np.ptp(xy,axis=0).tolist()))
                    start=None
        results[clip]=dict(contacts=runs,knee_flex_deg=[
            np.round([min(v[i]["knee_flex_deg"] for v in checks),max(v[i]["knee_flex_deg"] for v in checks)],2).tolist()
            for i in range(2)], pivot_contacts=pivot_tracks)
        originals[clip]=np.memmap(ROOT/f"firmware/output/eyja-quiet-frames/{clip}.rgb",np.uint8,"r",shape=(len(p),240,240,3))
    order=[(1,0)]*16+[(1,n) for n in range(1,81)]+[(9,n) for n in range(1,81)]+[(9,80)]*16
    for c,n in order:
        for slot in clips[c][n]["slots"][:2]:
            for part in slot["layers"]:
                xy=np.asarray(part["verts"]).reshape(4,2)
                a,b=xy[1]-xy[0],xy[2]-xy[1]
                if a[0]*b[1]-a[1]*b[0]>=0:
                    raise ValueError(f"Folded {part['name']} at clip {c} frame {n}")
    save("poses.json",[clips[c][n] for c,n in order])
    with (OUT/"priestess.rgb").open("wb") as f: render(OUT/"poses.json",rgb_output=f,art=art)
    new=np.memmap(OUT/"priestess.rgb",np.uint8,"r",shape=(len(order),240,240,3))
    encode(originals,new,order)
    save("measurements.json",results)
    print(json.dumps(results),flush=True)


if __name__=="__main__":
    main()
