"""Render sampled Spine quads and leg mesh strips at 2x, then downsample to LCD size."""
import argparse
import json
from pathlib import Path
import re
import cv2
import numpy as np

from build_priestess_base import OUT, ROWS

S=2


def load_art():
    atlas=cv2.imread(str(OUT/"rig.png"),cv2.IMREAD_UNCHANGED)
    atlas[:,:,:3]=np.rint(atlas[:,:,:3]*(atlas[:,:,3:]/255))
    result={}
    pattern=r"(?m)^([\w]+)\n  rotate: false\n  xy: (\d+),(\d+)\n  size: (\d+),(\d+)"
    for name,*rect in re.findall(pattern,(OUT/"rig.atlas").read_text()):
        x,y,w,h=map(int,rect)
        result[name]=atlas[y:y+h,x:x+w]
    return result


def paint(slot,p,art):
    name=slot["name"]
    src=art[name.removesuffix("Back")]
    v=np.float32(slot["verts"]).reshape(-1,2)
    v[:,0]=(p["x"]+p["heading"]*v[:,0])*S
    v[:,1]=(216+min(a[1] for a in p["feet"])-v[:,1])*S
    lo=np.floor(v.min(0)-1).astype(int)
    hi=np.ceil(v.max(0)+2).astype(int)
    if min(lo)<0 or max(hi)>240*S:
        raise ValueError(f"Clipped {name}: {lo}, {hi}")
    v-=lo
    w,h=hi-lo
    sh,sw=src.shape[:2]
    if len(v)==4:
        m=cv2.getAffineTransform(np.float32([(0,0),(sw,0),(0,sh)]),v[[1,2,0]])
        layer=cv2.warpAffine(src,m,(w,h))
    else:
        left,right=v[::2],v[1::2]
        y=np.arange(h)
        x0=np.interp(y,left[:,1],left[:,0])[:,None]
        x1=np.interp(y,right[:,1],right[:,0])[:,None]
        u=(np.arange(w)-x0)/(x1-x0)
        if name.endswith("Back"):
            u=1-u
        tex_y=np.interp(y,left[:,1],ROWS*(sh-1),left=-5,right=sh+5)
        layer=cv2.remap(src,((sw-1)*u).astype(np.float32),
                        np.broadcast_to(tex_y[:,None],(h,w)).astype(np.float32),cv2.INTER_LINEAR)
    return (slice(lo[1],hi[1]),slice(lo[0],hi[0])),layer


def render(path):
    poses=json.loads(path.read_text())
    bg=cv2.imread(str(OUT.parent/"deck/art/deck.jpg"))
    bg=cv2.GaussianBlur(cv2.resize(bg,(240*S,240*S)),(5,5),1.1)
    y,x=np.mgrid[:240*S,:240*S].astype(np.float32)/S
    art=load_art()
    writer=cv2.VideoWriter(str(OUT/"preview.webm"),cv2.VideoWriter_fourcc(*"VP90"),40,(240,240))
    if not writer.isOpened():
        raise RuntimeError("VP9 encoding unavailable")
    previous=None
    slip=0.
    slips_y=0.
    for n,p in enumerate(poses):
        shadow=np.exp(-((x-p["x"])/27)**2-((y-216)/2.8)**2)*.33
        canvas=(bg*(1-shadow[:,:,None])).astype(np.uint8)
        for i,slot in enumerate(p["slots"]):
            crop,layer=paint(slot,p,art)
            canvas[crop]=np.minimum(255,layer[:,:,:3]+canvas[crop]*(1-layer[:,:,3:]/255)).astype(np.uint8)
            if i==p["stance"]:
                mask=layer[:,:,3]>128
                by=np.flatnonzero(mask.any(1))[-1]
                bx=np.flatnonzero(mask[max(0,by-1):by+1].any(0))
                contact=np.array([(crop[1].start+(bx[0]+bx[-1])/2)/S,(crop[0].start+by)/S])
                if previous is None or previous[0]!=i:
                    previous=i,contact
                delta=np.abs(contact-previous[1])
                slip=max(slip,delta[0]);slips_y=max(slips_y,delta[1])
        if p["stance"] is None:
            previous=None
        frame=cv2.resize(canvas,(240,240),interpolation=cv2.INTER_AREA)
        if n==0:
            cv2.imwrite(str(OUT/"standing.png"),frame)
        writer.write(frame)
    writer.release()
    cap=cv2.VideoCapture(str(OUT/"preview.webm"))
    actual=cap.get(cv2.CAP_PROP_FPS)
    count=sum(1 for _ in iter(lambda:cap.read()[0],False))
    cap.release()
    if count!=len(poses) or actual!=40:
        raise RuntimeError(f"Unexpected decoded timeline: {count}, {actual}")
    report=dict(fps=actual,frames=count,seconds=count/actual,planted_sole_x_max_px=slip,
                planted_sole_y_max_px=slips_y,seeded_preview_states=list(dict.fromkeys(p["action"] for p in poses)))
    (OUT/"review.json").write_text(json.dumps(report,indent=2)+"\n")
    print(report)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("poses",type=Path)
    render(p.parse_args().poses)
