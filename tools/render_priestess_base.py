"""Render sampled Spine quads and leg mesh strips at 2x, then downsample to LCD size."""
import argparse
import json
from pathlib import Path
import re
import cv2
import numpy as np
from scipy.interpolate import LinearNDInterpolator

from build_priestess_base import COLLAR_OVERLAP, KNEE_ROWS, OUT, ROWS, UPPER_SIZES

S=2


def ground(p):
    return p.get("ground",min(f[1] for f in p["feet"]))


def equipment_case(bg):
    # Low field-equipment case, seen from the same slight elevation as the deck.
    def polygon(points,colour):
        cv2.fillConvexPoly(bg,np.int32(points)*S,colour,cv2.LINE_AA)
    def line(a,b,colour,width=1):
        cv2.line(bg,tuple(np.multiply(a,S)),tuple(np.multiply(b,S)),colour,width*S,cv2.LINE_AA)
    polygon([(77,212),(88,203),(161,204),(175,211),(164,216),(83,217)],(44,44,46))
    polygon([(81,168),(94,158),(162,158),(153,168)],(118,115,103))
    polygon([(81,168),(153,168),(153,211),(81,211)],(76,76,73))
    polygon([(153,168),(162,158),(162,202),(153,211)],(54,55,53))
    polygon([(86,178),(148,178),(148,204),(86,204)],(62,64,62))
    for start,end in [((81,169),(153,169)),((84,174),(150,174)),((84,207),(150,207))]:
        line(start,end,(109,107,96))
    for x in (90,139):
        polygon([(x,165),(x+5,165),(x+5,175),(x,175)],(47,49,46))
        line((x+1,169),(x+4,169),(141,142,123))
    for x in (90,94,98):
        line((x,199),(x+3,194),(121,144,153))
    line((126,183),(142,183),(117,119,108))
    line((132,186),(142,186),(93,96,89))


def terminal(canvas,p):
    focus=p["terminal"]["open"]
    if focus<.02:
        return
    t=p["terminal"]["progress"]
    cx=np.clip(p["x"]+p["heading"]*43,28,212)
    cy=132+(1-focus)*12
    def point(x,y):
        return (round(S*(cx+x*focus)),round(S*(cy+y-.12*x)))
    corners=np.int32([point(-24,-14),point(22,-14),point(24,-12),point(24,14),point(-24,14)])
    layer=canvas.copy()
    cv2.fillConvexPoly(layer,corners,(66,42,32),cv2.LINE_AA)
    cv2.polylines(layer,[corners],True,(190,173,110),S,cv2.LINE_AA)
    def line(a,b,colour):
        cv2.line(layer,point(*a),point(*b),colour,S,cv2.LINE_AA)
    line((-19,-9),(-4,-9),(195,188,144))
    line((12,-9),(18,-9),(156,147,99))
    line((-19,8),(18,8),(92,100,81))
    # An incoming signal is traced left to right while she reads the terminal.
    trace=[(-19,3),(-13,3),(-10,0),(-7,3),(-4,3),(0,-5),(3,5),(6,1),(12,1),(15,-2),(19,-2)]
    cursor=-19+38*min(1,t*1.7)
    for a,b in zip(trace,trace[1:]):
        if cursor<=a[0]: break
        end=min(cursor,b[0])
        line(a,(end,np.interp(end,[a[0],b[0]],[a[1],b[1]])),(207,223,162))
    cv2.addWeighted(layer,.90*focus,canvas,1-.90*focus,0,dst=canvas)


def load_art():
    atlas=cv2.imread(str(OUT/"rig.png"),cv2.IMREAD_UNCHANGED)
    atlas[:,:,:3]=np.rint(atlas[:,:,:3]*(atlas[:,:,3:]/255))
    result={}
    pattern=r"(?m)^([\w]+)\n  rotate: false\n  xy: (\d+),(\d+)\n  size: (\d+),(\d+)"
    for name,*rect in re.findall(pattern,(OUT/"rig.atlas").read_text()):
        x,y,w,h=map(int,rect)
        result[name]=atlas[y:y+h,x:x+w]
    for step in range(1,17):
        result[f"lid{step}"]=sleepy_eyes(result["head8"],step/16)
    for name,im in list(result.items()):
        if name.startswith(("head","lid")):
            side=1 if name.startswith("lid") else int(name[-1])/8
            result[name+"Front"]=front_locks(im,side)
    result["lookViews"]=head_turn_views(result["head8"],result["head0"])
    return result


def front_locks(im,side):
    # Only the short, dark nape belongs behind the collar. Keep the cheek
    # outline and the long locks on both sides in the foreground.
    h,w=im.shape[:2]
    u=np.arange(w)/w
    left=.32+.15*side;right=.68+.08*side
    border=.776-.065*((u-(left+right)/2)/((right-left)/2))**2
    cut=(u>left)&(u<right)&(np.arange(h)[:,None]/h>border)
    front=im.copy()
    front[cut]=0
    return front


def sleepy_eyes(head,closure):
    # Roll the existing lashes down over the iris. Work within each eye's
    # silhouette so the fringe crossing the inner corner stays in front.
    out=head.copy()
    for xs,upper,lower,skin in [
        ([69,75,84,94,102,109,112],[103,101,98,98,99,103,106],[104,114,121,123,122,114,106],(98,131)),
        ([134,138,143,148,152,155],[106,101,99,98,97,99],[106,116,122,121,115,99],(143,128))
    ]:
        for x in range(xs[0],xs[-1]+1):
            top=np.interp(x,xs,upper)
            bottom=np.interp(x,xs,lower)
            if bottom-top<1: continue
            u=(x-xs[0])/(xs[-1]-xs[0])
            closed_line=np.interp(u,[0,1],[upper[0],upper[-1]])+4.5*np.sin(np.pi*u)
            lid=top+(closed_line-top)*closure
            lower_lid=bottom+(closed_line-bottom)*closure
            y=np.arange(int(np.ceil(top-1)),int(bottom)+1)
            original=top+(y-lid)*(bottom-top)/max(.7,lower_lid-lid)
            stripe=head[np.clip(np.rint(original).astype(int),0,head.shape[0]-1),x].copy()
            stripe[(y<lid)|(y>=lower_lid)]=head[skin[1],skin[0]]
            ink=np.clip(1-np.abs(y-lid)/(1+np.sin(np.pi*u)),0,1)*closure
            stripe[:,:3]=stripe[:,:3]*(1-ink[:,None])+np.array([61,49,50])*ink[:,None]
            out[y,x]=stripe
    return out


def head_turn_views(side,front):
    # Paired ink landmarks in atlas pixels: hair band, fringe, eye corners,
    # iris centers, mouth, jaw and the lower ends of the hair.
    pairs=np.float32([
        (0,0,0,0),(169,0,169,0),(0,192,0,192),(169,192,169,192),
        (79,6,58,5),(113,20,86,22),(68,44,37,44),(143,38,126,36),
        (90,83,60,82),(113,108,80,110),(146,64,115,63),
        (71,106,40,107),(97,112,59,113),(111,107,73,107),
        (134,105,103,106),(144,111,115,112),(154,101,132,105),
        (80,137,49,139),(126,136,87,139),(147,135,123,137),
        (111,147,86,150),(33,168,27,166),(79,190,53,190),(136,182,122,182),
        (12,107,10,108),(165,110,158,110)])
    a,b=pairs[:,:2],pairs[:,2:]
    y,x=np.mgrid[:side.shape[0],:side.shape[1]].astype(np.float32)
    grid=np.dstack((x,y))
    flow=cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    views=[side]
    for i in range(1,32):
        t=i/32
        warp=LinearNDInterpolator(a*(1-t)+b*t,b-a)(grid).astype(np.float32)
        left=cv2.remap(side,grid-t*warp,None,cv2.INTER_LINEAR)
        right=cv2.remap(front,grid+(1-t)*warp,None,cv2.INTER_LINEAR)
        # Register residual ink detail before blending, especially thin lashes.
        luma=cv2.cvtColor(left,cv2.COLOR_BGRA2GRAY)
        ruma=cv2.cvtColor(right,cv2.COLOR_BGRA2GRAY)
        lr=flow.calc(luma,ruma,None)
        rl=flow.calc(ruma,luma,None)
        left=cv2.remap(left,grid-t*lr,None,cv2.INTER_LINEAR)
        right=cv2.remap(right,grid-(1-t)*rl,None,cv2.INTER_LINEAR)
        views.append(cv2.addWeighted(left,1-t,right,t,0))
    return views+[front]


def looking_head(views,face,gaze):
    pos=32*face
    i=int(pos)
    src=cv2.addWeighted(views[i],1-(pos-i),views[min(i+1,32)],pos-i,0)
    # Eyes lead the head on the way in, and break contact first on the way out.
    y,x=np.mgrid[:src.shape[0],:src.shape[1]].astype(np.float32)
    mask=np.zeros_like(x)
    for cx,r in ((97-38*face,12),(144-29*face,7+4*face)):
        mask+=np.maximum(0,1-((x-cx)/r)**2)*np.maximum(0,1-((y-112)/10)**2)
    shift=mask*(gaze-face)
    return cv2.remap(src,x+3*shift,y+2.5*shift,cv2.INTER_LINEAR)


def paint(slot,p,art,front=False):
    name=slot["name"]
    lid=round(16*p.get("eyes",0))
    key=f"lid{lid}" if lid and name=="head8" else name.removesuffix("Back").removesuffix("Sit")
    src=art[key+("Front" if front else "")]
    if name=="head8" and "look" in p:
        src=looking_head(art["lookViews"],**p["look"])
        if front:
            src=front_locks(src,1-p["look"]["face"])
    v=np.float32(slot["verts"]).reshape(-1,2)
    v[:,0]=(p["x"]+p["heading"]*v[:,0])*S
    v[:,1]=(216+ground(p)-v[:,1])*S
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
        # Use the same two triangles per mesh row as Spine. A bent thigh can
        # be nearly horizontal, so inverse lookup by screen Y loses its volume.
        uv=np.empty_like(v)
        uv[::2,0],uv[1::2,0]=(sw-1,0) if name.endswith("Back") else (0,sw-1)
        rows=KNEE_ROWS if name.endswith("Sit") else ROWS
        uv[::2,1]=uv[1::2,1]=rows*(sh-1)
        layer=np.zeros((h,w,4),np.uint8)
        for j in range(0,len(v)-2,2):
            for indices in ((j,j+1,j+2),(j+1,j+3,j+2)):
                corners=v[list(indices)]
                x0,y0,tw,th=cv2.boundingRect(corners)
                local=corners-[x0,y0]
                matrix=cv2.getAffineTransform(uv[list(indices)],local.astype(np.float32))
                tile=cv2.warpAffine(src,matrix,(tw,th))
                mask=np.zeros((th,tw),np.uint8)
                cv2.fillConvexPoly(mask,np.rint(local*16).astype(np.int32),255,shift=4)
                cv2.copyTo(tile,mask,layer[y0:y0+th,x0:x0+tw])
    return (slice(lo[1],hi[1]),slice(lo[0],hi[0])),layer


def front_art():
    sheet=cv2.imread(str(OUT/"parts.png"),cv2.IMREAD_UNCHANGED)
    pieces=[]
    for crop in (sheet[525:1024,:520],sheet[:525,510:1000]):
        x,y,w,h=cv2.boundingRect((crop[:,:,3]>90).astype(np.uint8))
        piece=crop[y:y+h,x:x+w].copy()
        piece[:,:,:3]=np.rint(piece[:,:,:3]*(piece[:,:,3:]/255))
        pieces.append(piece)
    return pieces+[front_locks(pieces[1],0)]


def close_up_camera(eye,zoom):
    progress=min(1,(zoom-1)/2)
    shift=S*((1-zoom)*eye+progress*(np.array([120,110])-eye))
    return np.array([[zoom,0,shift[0]],[0,zoom,shift[1]]]),shift


def close_up(scene,bg,p,tick,pieces):
    # Both ends are the held patrol image. The cut to direct eye contact happens
    # during the quick push, before the camera settles at reading distance.
    edge=min(tick,43-tick)
    if edge==0:
        return scene
    zoom=[1,1.12,1.45,1.93,2.48,2.91,3.13][min(edge,6)]
    if edge>6:
        zoom=3.01+.12*np.exp(-(edge-6)/3.5)
    centers=[]
    for slot in p["slots"][-2:]:
        vx,vy=np.array(slot["verts"]).reshape(-1,2).mean(0)
        centers.append(np.array([p["x"]+p["heading"]*vx,216+ground(p)-vy]))
    eye=centers[1]+[0,8]
    camera,shift=close_up_camera(eye,zoom)
    frontal=edge>=4
    image=cv2.warpAffine(bg if frontal else scene,camera,(240*S,240*S),borderMode=cv2.BORDER_REPLICATE)
    if frontal:
        layers=[]
        # Face-on artwork has a centered jaw; seat the collar directly beneath it.
        centers[0]=centers[1]+[0,.270*UPPER_SIZES[1][1]-COLLAR_OVERLAP+.474*UPPER_SIZES[0][1]]
        for piece,center,(w,h) in zip(pieces,[*centers,centers[1]],[*UPPER_SIZES,UPPER_SIZES[1]]):
            left,top=(center-np.array([w,h])/2)*S*zoom+shift
            matrix=np.array([[w*S*zoom/piece.shape[1],0,left],[0,h*S*zoom/piece.shape[0],top]])
            layer=cv2.warpAffine(piece,matrix,(240*S,240*S))
            layers.append(layer)
        def over(layer):
            image[:]=np.minimum(255,layer[:,:,:3]+image*(1-layer[:,:,3:]/255)).astype(np.uint8)
        over(layers[1])
        over(layers[0])
        over(layers[2])
    return image


def board_close_up(scene,bg,p,tick,pieces,actor_layers):
    edge=min(tick,43-tick)
    if edge==0:
        return scene
    peak=close_up(scene,bg,p,21,pieces) if edge>=4 else None
    if edge>=9:
        return peak
    # Move just the character in the lead-in. The deck stays on the LCD.
    actor=np.zeros((*bg.shape[:2],4),np.uint8)
    for crop,layer in actor_layers:
        actor[crop]=np.minimum(255,layer+actor[crop]*(1-layer[:,:,3:]/255)).astype(np.uint8)
    vx,vy=np.array(p["slots"][-1]["verts"]).reshape(-1,2).mean(0)
    eye=np.array([p["x"]+p["heading"]*vx,216+ground(p)-vy+8])
    camera,_=close_up_camera(eye,(1,1.07,1.24,1.47)[min(edge,3)])
    moving=cv2.warpAffine(actor,camera,(240*S,240*S))
    image=np.minimum(255,moving[:,:,:3]+bg*(1-moving[:,:,3:]/255)).astype(np.uint8)
    if peak is not None:
        # A terminal scan replaces 40 LCD rows per tick. Keep completed rows
        # bit-identical so the delta encoder sends each part of the face once.
        line=(edge-3)*40*S
        image[:line]=peak[:line]
        image[line:line+S]=cv2.addWeighted(image[line:line+S],.5,
            np.full_like(image[line:line+S],(172,195,154)),.5,0)
    return image


def render(path,nap_preview=False,*,rgb_output=None):
    poses=json.loads(path.read_text())
    bg=cv2.imread(str(OUT.parent/"deck/art/deck.jpg"))
    bg=cv2.GaussianBlur(cv2.resize(bg,(240*S,240*S)),(5,5),1.1)
    equipment_case(bg)
    y,x=np.mgrid[:240*S,:240*S].astype(np.float32)/S
    art=load_art()
    pieces=front_art()
    events=[]
    turns=[]
    writer=None if rgb_output is not None else cv2.VideoWriter(str(OUT/"preview.webm"),cv2.VideoWriter_fourcc(*"VP90"),40,(240,240))
    if writer is not None and not writer.isOpened():
        raise RuntimeError("VP9 encoding unavailable")
    nap_writer=None
    if nap_preview:
        start=next((n for n,p in enumerate(poses) if p["action"]=="Nap"),None)
        if start is None:
            raise ValueError("This seed has no seated nap to preview")
        end=next((n for n in range(start,len(poses)) if poses[n]["action"]!="Nap"),len(poses))
        window=range(max(0,start-68),min(len(poses),end+70))
        nap_writer=cv2.VideoWriter(str(OUT/"nap-preview.webm"),cv2.VideoWriter_fourcc(*"VP90"),40,(240,240))
        if not nap_writer.isOpened(): raise RuntimeError("Cannot open nap preview")
    previous=None
    slip=0.
    slips_y=0.
    for n,p in enumerate(poses):
        actor_layers=[] if rgb_output is not None and "eggTick" in p else None
        shadow=np.exp(-((x-p["x"])/27)**2-((y-216)/2.8)**2)*.33
        canvas=(bg*(1-shadow[:,:,None])).astype(np.uint8)
        for i in (0,1,3):  # legs, then the hair behind the neck
            slot=p["slots"][i]
            crop,layer=paint(slot,p,art)
            if actor_layers is not None:
                actor_layers.append((crop,layer))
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
        for i in (2,3):  # collar, then the face and front locks
            crop,layer=paint(p["slots"][i],p,art,front=i==3)
            if actor_layers is not None:
                actor_layers.append((crop,layer))
            canvas[crop]=np.minimum(255,layer[:,:,:3]+canvas[crop]*(1-layer[:,:,3:]/255)).astype(np.uint8)
        if "terminal" in p:
            terminal(canvas,p)
        if n and p["heading"]!=poses[n-1]["heading"]:
            if p["x"]!=poses[n-1]["x"] or p["action"]!="Relax":
                raise ValueError("Turn moved the standing root")
            turns.append(n)
        if "eggTick" in p:
            tick=p["eggTick"]
            if tick==0:
                events.append(n)
            if actor_layers is None:
                canvas=close_up(canvas,bg,p,tick,pieces)
            else:
                canvas=board_close_up(canvas,bg,p,tick,pieces,actor_layers)
        frame=cv2.resize(canvas,(240,240),interpolation=cv2.INTER_AREA)
        if p.get("eggTick")==0 and not np.array_equal(frame,last):
            raise ValueError("Surprise did not start on the held pose")
        if p.get("eggTick")==0:
            held=frame
        if p.get("eggTick")==43 and not np.array_equal(frame,held):
            raise ValueError("Surprise did not return to the held pose")
        last=frame
        if rgb_output is not None:
            rgb_output.write(cv2.cvtColor(frame,cv2.COLOR_BGR2RGB).tobytes())
            continue
        if n==0:
            cv2.imwrite(str(OUT/"standing.png"),frame)
        writer.write(frame)
        if nap_writer and n in window:
            nap_writer.write(frame)
    if rgb_output is not None:
        return
    writer.release()
    if nap_writer:
        nap_writer.release()
    cap=cv2.VideoCapture(str(OUT/"preview.webm"))
    actual=cap.get(cv2.CAP_PROP_FPS)
    count=sum(1 for _ in iter(lambda:cap.read()[0],False))
    cap.release()
    if count!=len(poses) or actual!=40:
        raise RuntimeError(f"Unexpected decoded timeline: {count}, {actual}")
    report=dict(fps=actual,frames=count,seconds=count/actual,planted_sole_x_max_px=slip,
                planted_sole_y_max_px=slips_y,turn_frames=turns,close_up_start_frames=events,
                seeded_preview_states=list(dict.fromkeys(p["action"] for p in poses)))
    (OUT/"review.json").write_text(json.dumps(report,indent=2)+"\n")
    print(report)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("poses",type=Path)
    p.add_argument("--nap-preview",action="store_true")
    args=p.parse_args()
    render(args.poses,args.nap_preview)
