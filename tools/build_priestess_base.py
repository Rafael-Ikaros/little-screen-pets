"""Build a separate Spine 3.8 cutout rig from Priestess artwork and sampled base locomotion."""
import argparse
import json
import math
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from scipy.spatial import Delaunay

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"assets/priestess/base-style"
SIZE=40


def smooth(t):
    t=np.clip(t,0,1)
    return t*t*(3-2*t)


def turn_views(front, side, key_front, key_side):
    w,h=side.size
    borders=[(0,0),(.5,0),(1,0),(0,.5),(1,.5),(0,1),(.5,1),(1,1)]
    a,b=[np.float32(p+borders)*np.array([w-1,h-1],np.float32) for p in (key_front,key_side)]
    triangles=Delaunay((a+b)/2).simplices
    sources=[np.asarray(i.convert("RGBa")) for i in (front,side)]
    for t in np.linspace(0,1,9):
        dest=(1-t)*a+t*b
        layers=[]
        for points,img in zip((a,b),sources):
            maps=np.zeros((h,w,2),np.float32)
            for ids in triangles:
                xy=dest[ids]
                m=cv2.getAffineTransform(xy,points[ids])
                x,y,bw,bh=cv2.boundingRect(xy)
                yy,xx=np.mgrid[y:y+bh,x:x+bw]
                mask=np.zeros((bh,bw),np.uint8)
                cv2.fillConvexPoly(mask,np.rint(xy-[x,y]).astype(np.int32),1)
                coords=np.stack((xx,yy,np.ones_like(xx)),-1) @ m.T
                np.copyto(maps[y:y+bh,x:x+bw],coords,where=mask[:,:,None].astype(bool),casting="unsafe")
            layers.append(cv2.remap(img,maps,None,cv2.INTER_LINEAR))
        yield Image.fromarray(cv2.addWeighted(layers[0],1-t,layers[1],t,0),"RGBa").convert("RGBA")


def textures():
    sheet=Image.open(OUT/"parts.png").convert("RGBA")
    def cut(rect,size):
        im=sheet.crop(rect)
        box=im.getchannel("A").point(lambda a:255 if a>90 else 0).getbbox()
        return im.crop(box).resize(size,Image.Resampling.LANCZOS)
    regions={}
    front=cut((510,0,1000,525),(170,193))
    side=cut((0,0,505,525),(170,193))
    # Crown, pupils, chin, and hair tips keep their topology across the pivot.
    for i,im in enumerate(turn_views(front,side,
        [(.48,.03),(.34,.59),(.69,.59),(.52,.78),(.25,.91),(.78,.91)],
        [(.49,.03),(.58,.58),(.84,.58),(.69,.77),(.31,.92),(.89,.88)])):
        regions[f"head{i}"]=im
    front=cut((0,525,520,1024),(140,142))
    side=cut((1010,0,1535,520),(140,142))
    for i,im in enumerate(turn_views(front,side,
        [(.50,.05),(.39,.41),(.63,.41),(.35,.56),(.68,.56),(.50,.85)],
        [(.51,.06),(.56,.41),(.77,.41),(.53,.56),(.76,.56),(.54,.85)])):
        regions[f"coat{i}"]=im
    for name,rect in [("far",(1080,520,1510,1023)),("near",(600,520,960,1023))]:
        regions[name]=cut(rect,(54,132))
    # A slight depth shadow keeps the two identical stockings readable in passing.
    r,g,b,a=regions["far"].split()
    regions["far"]=Image.merge("RGBA",tuple(ch.point(lambda v:round(v*.88)) for ch in (r,g,b))+(a,))
    atlas=Image.new("RGBA",(1024,1024))
    lines=["rig.png","size: 1024,1024","format: RGBA8888","filter: Linear,Linear","repeat: none"]
    placements={}
    x=y=row=2
    for name,im in regions.items():
        w,h=im.size
        if x+w+2>1024:
            x=2;y+=row+4;row=0
        assert y+h<=1024
        atlas.paste(im,(x,y))
        placements[name]=(x,y,w,h)
        lines.extend([name,"  rotate: false",f"  xy: {x},{y}",f"  size: {w},{h}",f"  orig: {w},{h}","  offset: 0,0","  index: -1"])
        x+=w+4;row=max(row,h)
    atlas.save(OUT/"rig.png")
    (OUT/"rig.atlas").write_text("\n".join(lines)+"\n",encoding="ascii")
    return regions


ROWS=np.array([0,.335,.615,1.0])
BEND_ROWS=np.linspace(ROWS[1]-.20,ROWS[1]+.20,9)
KNEE_ROWS=np.r_[ROWS[0],BEND_ROWS,ROWS[2:]]


def seated_strip(vertices):
    hip,knee,cuff,sole=np.asarray(vertices).reshape(4,2,2)
    # Round both edges of the stocking independently. Each curve meets the
    # straight thigh and shin tangentially at the ends of the bend.
    top=hip+BEND_ROWS[0]/ROWS[1]*(knee-hip)
    bottom=knee+(BEND_ROWS[-1]-ROWS[1])/(ROWS[2]-ROWS[1])*(cuff-knee)
    t=np.linspace(0,1,len(BEND_ROWS))[:,None,None]
    arc=(1-t)**2*top+2*t*(1-t)*knee+t**2*bottom
    return np.concatenate(([hip],arc,[cuff,sole])).ravel()


def strip_attachment(rows,points,path):
    triangles=[j for r in range(len(rows)-1) for j in (2*r,2*r+1,2*r+2,2*r+1,2*r+3,2*r+2)]
    return {"type":"mesh","path":path,"uvs":[v for y in rows for v in (0,y,1,y)],
            "triangles":triangles,"vertices":rounded(points),"hull":len(rows)*2}


def vertices(pose,i,shoe_angle=0,yaw=1,seated=0):
    hip,knee,_,sole=np.asarray(pose)
    width=(20+i)*(.81+.19*abs(yaw))
    # The ankle strap starts at 61.5% of this particular drawing. Preserve
    # everything below it as a single rigid boot, including the sole and toe.
    angle=math.radians(shoe_angle)
    right=np.array([math.cos(angle),math.sin(angle)])
    down=np.array([right[1],-right[0]])
    boot_axis=right
    if i==0:
        # The far foot stands further into the deck. Project the foot and knee
        # into that plane while keeping the gait's physical contact keys intact.
        # Eyja's standing rear outsole is one LCD row above the front one.
        # Keep the horizontal stagger; ease into the dangling pose off the deck.
        depth_offset=np.array([5*yaw,1.25+3.25*seated])
        knee=knee+.4*depth_offset
        sole=sole+depth_offset
        # Show the far boot in three-quarter view, with its toe nearer the viewer.
        boot_axis=.84*right+(.02+.10*seated)*yaw*down
    height=width*132/54
    def shoe_row(v):
        return sole+height*(v-1)*down
    cuff=shoe_row(.615)-.16*yaw*width*boot_axis
    def across(a,b):
        direction=b-a
        return np.array([-direction[1],direction[0]])/np.linalg.norm(direction)
    thigh=across(hip,knee)
    shin=across(knee,cuff)
    knee_normal=thigh+shin
    knee_normal/=np.linalg.norm(knee_normal)
    centers=[hip,knee,cuff]
    normals=[thigh,knee_normal,boot_axis]
    # Follow the painted center of the stocking; its ankle is left of its knee.
    pivots=[.52,.50,.34]
    edges=[]
    for center,normal,pivot in zip(centers,normals,pivots):
        pivot=.5+yaw*(pivot-.5)
        edges.extend([center-width*pivot*normal,center+width*(1-pivot)*normal])
    edges.extend([sole-.5*width*boot_axis,sole+.5*width*boot_axis])
    return np.asarray(edges).ravel()


def pose(frame,rest):
    def xy(b):
        return np.array(frame[b][:2])
    legs=[]
    for side in ("L","R"):
        def point(b):
            x,y=xy(f"F_{side}_{b}")
            return ((x+16)*.39,10+(y-33.5)*.42)
        hip,knee,ankle=map(point,("Thigh","Leg","Foot"))
        # Eyja's ankle targets sit further back in her shoes. Register this
        # drawing's ankle straps beneath the hips in standing and walking poses.
        # Sitting uses the ankle trajectories of the furniture animation.
        upright=1-smooth((rest["F_Hip"][1]-frame["F_Hip"][1])/120)
        ankle=(ankle[0]+(4 if side=="L" else 8)*upright,ankle[1])
        sole=(ankle[0],ankle[1]-10)
        legs.append([hip,knee,ankle,sole])
    head=(np.array(frame["F_Face"])-rest["F_Face"])
    hip=(np.array(frame["F_Hip"])-rest["F_Hip"])
    return legs, [[hip[0]*.39,75.5+hip[1]*.42,hip[2]*.58],[head[0]*.39,134+head[1]*.42,head[2]*.85]]


UPPER_SIZES=((71,73),(85,94))
COLLAR_OVERLAP=1.5  # LCD pixels. The inked jaw edge lies in front of the rim.


def fit_jaw(upper,yaw):
    # Match the actual painted jaw and collar rim, independently of hair length.
    # Retain a little of the source head translation for breathing and weight shifts.
    coat,head=upper
    def anchor(part,dx,dy):
        a=math.radians(part[2])
        return np.array([part[0]+dx*math.cos(a)-dy*math.sin(a),
                         part[1]+dx*math.sin(a)+dy*math.cos(a)])
    collar=anchor(coat,0,(.5-.026)*UPPER_SIZES[0][1])
    jaw=anchor(head,.053*yaw*UPPER_SIZES[1][0],(-.270+.018*abs(yaw))*UPPER_SIZES[1][1])
    head[0]+=.80*(collar[0]+yaw-jaw[0])
    head[1]+=collar[1]-COLLAR_OVERLAP-jaw[1]


def rounded(values):
    return np.asarray(values).round(4).tolist()


def build(motion):
    textures()
    ref=motion["Relax"]["frames"][0]
    neutral,body=pose(ref,ref)
    fit_jaw(body,1)
    rest=[vertices(leg,i) for i,leg in enumerate(neutral)]
    seated_rest=[seated_strip(v) for v in rest]
    bones=[{"name":"root"}]
    slots=[]
    skin={}
    for i,name in enumerate(("far","near")):
        bones.append({"name":name,"parent":"root"})
        slots.append({"name":name,"bone":name,"attachment":name})
        skin[name]={name:strip_attachment(ROWS,rest[i],name),
                    name+"Sit":strip_attachment(KNEE_ROWS,seated_rest[i],name)}
        skin[name][name+"Back"]={**skin[name][name],"path":name,
            "uvs":[v for y in ROWS for v in (1,y,0,y)]}
    for name,(w,h),(x,y,_) in zip(("coat","head"),UPPER_SIZES,body):
        bones.append({"name":name,"parent":"root","x":x,"y":y})
        slots.append({"name":name,"bone":name,"attachment":name+"8"})
        skin[name]={name+str(j):{"width":w,"height":h} for j in range(9)}
    for i,name in enumerate(("farContact","nearContact")):
        bones.append({"name":name,"parent":"root","x":neutral[i][-1][0],"y":neutral[i][-1][1]})
    bones.append({"name":"stage","parent":"root"})
    animations={}
    for action in ("Turn",*motion):
        sec=.70 if action=="Turn" else motion[action]["seconds"]
        count=round(sec*SIZE)
        bone_tracks={b["name"]:{} for b in bones[1:]}
        sitting=action in ("SeatSequence","NapSequence")
        suffix="Sit" if sitting else ""
        deforms={name:{name+suffix:[]} for name in ("far","near")}
        slot_tracks={name:{"attachment":[]} for name in ("coat","head")}
        for n in range(count+1):
            u=n/count;t=round(u*sec,6)
            seated=0
            if action!="Turn":
                frames=motion[action]["frames"]
                transition="origin" in frames[0]
                idx=round(u*(len(frames)-1)) if transition or n<count else 0
                frame=frames[idx]
                legs,upper=pose(frame,ref)
                if transition:
                    ground=min(leg[-1][1] for leg in neutral)+(frame["origin"]-216)*.79
                    if sitting:
                        hip_travel=ref["F_Hip"][1]-motion["Sit"]["frames"][0]["F_Hip"][1]
                        hip_drop=ref["F_Hip"][1]-frame["F_Hip"][1]
                        fold=np.clip(hip_drop/hip_travel,0,1)
                        # Transfer support from floor to lid along Eyja's furniture-origin
                        # curve. Applying it directly to a shorter rig made the hips bob.
                        seat_progress=(216-frame["origin"])/48
                        seated=seat_progress
                        ground=min(leg[-1][1] for leg in neutral)-.42*hip_drop+(.42*hip_travel-48*.79)*seat_progress
                        for leg in legs:
                            # Keep the source thigh angle and horizontal ankle path.
                            # Only lift the boots enough to clear the deck while seated.
                            for j in (2,3):
                                px,py=leg[j]
                                floor=ground+(10 if j==2 else 0)
                                leg[j]=(px,max(floor,py+9*fold))
                    bone_tracks["stage"].setdefault("translate",[]).append({"time":t,"y":round(ground,4)})
                yaw=1
            else:
                legs,upper=pose(ref,ref)
                yaw=1-2*smooth(u)
                for i,leg in enumerate(legs):
                    phase=smooth(np.clip((u-(.02 if i==0 else .42))/.55,0,1))
                    for j,(x,y) in enumerate(leg):
                        f=(.34,.7,1,1)[j]
                        leg[j]=(x*(1-2*((1-f)*smooth(u)+f*phase)),y+3.8*f*math.sin(np.pi*phase))
            for i,name in enumerate(("far","near")):
                angle=0
                if action!="Turn":
                    foot="F_"+("L","R")[i]+"_Foot"
                    clearance=legs[i][-1][1]-min(leg[-1][1] for leg in legs)
                    swing=max(seated,float(smooth((clearance-.6)/4)))
                    angle=np.clip(frame[foot][2]-ref[foot][2],-30,25)*swing
                    # A dangling boot follows the ankle. Applying the full IK rotation
                    # about its sole cancels most of the movement at the boot opening.
                    angle*=1-.90*seated
                v=vertices(legs[i],i,angle,yaw,seated)
                if action=="Turn":
                    slot_tracks[name]={"attachment":[{"time":0,"name":name},{"time":.375,"name":name+"Back"}]}
                delta=seated_strip(v)-seated_rest[i] if sitting else v-rest[i]
                deforms[name][name+suffix].append({"time":t,"vertices":rounded(delta)})
                c=np.array(legs[i][-1])-neutral[i][-1]
                bone_tracks[name+"Contact"].setdefault("translate",[]).append({"time":t,"x":round(c[0],4),"y":round(c[1],4)})
            fit_jaw(upper,yaw)
            for i,name in enumerate(("coat","head")):
                bx,by,angle=upper[i]
                b=bone_tracks[name]
                b.setdefault("translate",[]).append({"time":t,"x":round(bx-body[i][0],4),"y":round(by-body[i][1],4)})
                b.setdefault("rotate",[]).append({"time":t,"angle":round(angle,4)})
                if action=="Turn":
                    # Switch handedness at the symmetric frontal drawing.
                    b.setdefault("scale",[]).append({"time":t,"x":1 if yaw>=0 else -1,"y":1,"curve":"stepped"})
                    name_at=name+str(round(abs(yaw)*8))
                    keys=slot_tracks[name]["attachment"]
                    if not keys or keys[-1]["name"]!=name_at:
                        keys.append({"time":t,"name":name_at})
        anim={"bones":{name:b for name,b in bone_tracks.items() if b},"deform":{"default":deforms}}
        if action=="Turn":
            for name in ("far","near"):
                deforms[name][name+"Back"]=deforms[name][name]
            anim["slots"]=slot_tracks
        if sitting:
            anim["slots"]={name:{"attachment":[{"time":0,"name":name+suffix}]} for name in deforms}
        animations[action]=anim
    model={"skeleton":{"spine":"3.8.99","width":90,"height":181},"bones":bones,"slots":slots,
           "skins":[{"name":"default","attachments":skin}],"animations":animations}
    (OUT/"rig.json").write_text(json.dumps(model,separators=(",",":")),encoding="utf8")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("motion",type=Path)
    build(json.loads(p.parse_args().motion.read_text()))
