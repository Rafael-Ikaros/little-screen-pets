"""Render sampled Spine quads and leg mesh strips at 2x, then downsample to LCD size."""
import argparse
import json
from pathlib import Path
import re
import cv2
import numpy as np
from scipy.interpolate import LinearNDInterpolator

from build_priestess_base import KNEE_ROWS, OUT, ROWS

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
    # Each column describes the open lash, half-lidded lash and resting lash.
    # The near eye has its outer corner on the left; the far one on the right.
    out=head.copy()
    for xs, upper, lash_base, bottom, half, shut, half_width, shut_width, inset in [
        ([70,74,79,86,93,100,105,110,115],
         [104,103,101,98,98,99,101,104,108],
         [106,110,108,105,105,105,106,108,109],
         [106,116,123,127,128,127,124,117,109],
         [110,111,110,109,109,110,110,110,109],
         [115,115,115,116,117,117,116,114,112],
         [0,4.4,4.7,4.3,3.7,2.8,2,1,0],
         [0,2.8,3.8,3.4,2.6,1.8,1.2,.6,0], (3,4)),
        ([134,137,140,144,148,151,154],
         [106,103,100,98,97,96,99],
         [108,106,105,104,103,104,103],
         [108,116,124,127,126,120,104],
         [108,108,107,106,105,105,104],
         [112,113,113,113,112,111,110],
         [0,1,2,2.7,3.2,3.2,0],
         [0,.7,1.3,2,2.7,2.3,0], (1,1.5)),
    ]:
        x=np.arange(xs[0],xs[-1]+1)
        def curve(values):
            return np.interp(x,xs,values)
        top,base,floor=map(curve,(upper,lash_base,bottom))
        y=np.arange(int(min(upper))-1,int(max(bottom))+2)[:,None]
        region=np.s_[y[0,0]:y[-1,0]+1,x[0]:x[-1]+1,:3]
        original=head[region].astype(float)
        # Reuse cheek colour from both sides of the face with a little lid shadow.
        skin=head[132,np.clip(x,85,147),:3].astype(float)
        top_edge=np.clip(y-top+1,0,1)
        eye_mask=top_edge*np.clip(floor-y+1,0,1)
        key=min(2*closure,1)
        rest=max(2*closure-1,0)
        middle=(top+base)/2
        center=middle+(curve(half)-middle)*key+(curve(shut)-curve(half))*rest
        thickness=(base-top)*(1-key)+curve(half_width)*(key-rest)+curve(shut_width)*rest
        # Pull both corners inward as the opening relaxes.
        x_lash=np.linspace(x[0]+closure*inset[0],x[-1]-closure*inset[1],len(x))
        center=np.interp(x,x_lash,center)
        thickness=np.interp(x,x_lash,thickness,left=0,right=0)
        low=floor+(center-floor)*closure**2
        cover=np.maximum(np.clip(center-y+.5,0,1),np.clip(y-low+.5,0,1))
        # Remove the open lash in full as its bottom edge travels downwards.
        # On closure cover the last iris pixels even at the tapered corners.
        cover=np.maximum(cover, np.clip(base-y+.5,0,1)*key)
        cover=(cover*eye_mask)[:,:,None]
        shade=np.exp(-((y-center+2.8)/3.4)**2)[:,:,None]
        colour=original*(1-cover)+(skin[None,:,:]-shade*[5,7,6])*cover
        ink=np.clip(thickness/2+.5-np.abs(y-center),0,1)
        ink=np.minimum(ink,thickness)
        ink*=np.clip(x-x_lash[0]+.5,0,1)*np.clip(x_lash[-1]-x+.5,0,1)
        # Keep the ink below the fringe, which crosses the inside of the near eye.
        ink=(ink*top_edge)[:,:,None]
        lid_colour=colour*(1-ink)+np.array([52,41,43])*ink
        # The first few samples inherit the original painted lash texture.
        travel=np.clip(closure/.18,0,1)
        out[region]=np.rint(original+(lid_colour-original)*travel).clip(0,255)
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


def stocking_surface(joined, slot, p, art, top, left):
    # Ink the outside of the assembled stocking. Both segments represent the
    # same cloth; a closed outline around either end makes a false kneecap.
    h,w = joined.shape[:2]
    ys,xs = np.indices((h,w))
    shin = slot["layers"][1]
    v = np.asarray(shin["verts"]).reshape(4,2).copy()
    v[:,0] = (p["x"]+p["heading"]*v[:,0])*S-left
    v[:,1] = (216+ground(p)-v[:,1])*S-top
    axis = v[0]-v[1]
    t = ((xs-v[1,0])*axis[0]+(ys-v[1,1])*axis[1])/(axis@axis)
    blend = np.clip((art["stocking_cuff_top"]-t)/.06,0,1)
    coverage = joined[:,:,3]/255.
    distance = cv2.distanceTransform(np.uint8(coverage>.4),cv2.DIST_L2,5)
    interior = np.clip((distance-.30*S)/(1.1*S),0,1)[:,:,None]
    texture = art[shin.get("texture",shin["name"])]
    tone = texture[texture.shape[0]//2,texture.shape[1]//2,:3].astype(float)
    ink = np.array([42,34,39])
    # A broad one-sided cel shadow follows the whole silhouette through the
    # knee. Shade the rear plane of the fabric, leaving a wide readable face.
    mask = coverage > .4
    start = np.argmax(mask,axis=1)[:,None]
    end = w-1-np.argmax(mask[:,::-1],axis=1)[:,None]
    across = (xs-start)/np.maximum(1,end-start)
    if p["heading"] < 0:
        across = 1-across
    shade = np.clip((across-.66)/.09,0,1)[:,:,None]
    cloth = (ink + interior*(tone-ink+3-12*shade))*coverage[:,:,None]
    joined[:,:,:3] = np.rint(joined[:,:,:3]+blend[:,:,None]*(cloth-joined[:,:,:3])).astype(np.uint8)


def paint(slot,p,art,front=False):
    if "layers" in slot:
        parts=[paint(part,p,art) for part in slot["layers"]]
        top,left=(min(crop[axis].start for crop,_ in parts) for axis in (0,1))
        bottom,right=(max(crop[axis].stop for crop,_ in parts) for axis in (0,1))
        joined=np.zeros((bottom-top,right-left,4),np.uint8)
        continuous = slot.get("stocking_joint") and art.get("continuous_stockings")
        # For the repainted set the thigh lies in front of the rounded shin.
        order = (1,0,2) if continuous else range(len(parts))
        for index in order:
            (ys,xs),part = parts[index]
            dest=joined[ys.start-top:ys.stop-top,xs.start-left:xs.stop-left]
            composite=np.minimum(255,part+dest*(1-part[:,:,3:]/255))
            if index==1 and slot.get("stocking_joint") and not continuous:
                # At the knee both pieces are the same fabric. Keep the outline
                # on the outside, letting the interior of each cutout cover the
                # other cutout's inked end cap where their paint overlaps.
                thigh=cv2.distanceTransform(np.uint8(dest[:,:,3]>160),cv2.DIST_L2,5)
                shin=cv2.distanceTransform(np.uint8(part[:,:,3]>160),cv2.DIST_L2,5)
                common=(thigh>0)&(shin>0)
                weight=np.clip((shin-thigh)/(2*S)+.5,0.,1.)[:,:,None]
                blended=dest[:,:,:3]*(1-weight)+part[:,:,:3]*weight
                composite[:,:,:3][common]=blended[common]
            dest[:]=composite
            if continuous and index == 0:
                stocking_surface(joined,slot,p,art,top,left)
        return (slice(top,bottom),slice(left,right)),joined
    name=slot["name"]
    lid=round(16*p.get("eyes",0))
    key=f"lid{lid}" if lid and name=="head8" else name.removesuffix("Back").removesuffix("Sit")
    src=art[slot.get("texture",key)+("Front" if front else "")]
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
        rows=np.asarray(slot["uv_rows"]) if "uv_rows" in slot else KNEE_ROWS if name.endswith("Sit") else ROWS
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


def story_portrait():
    crop=cv2.imread(str(OUT/"closeup-bv1j5hozdenk.png"))
    return cv2.resize(crop,(240*S,240*S),interpolation=cv2.INTER_CUBIC)


def glitch_close_up(scene,bg,portrait,tick):
    if tick in (0,95):
        return scene
    if tick<=4:
        # Briefly turn only the departing silhouette into CRT phosphor lines.
        coverage=np.minimum(cv2.absdiff(scene,bg).max(axis=2)/16,1)
        column=(np.arange(scene.shape[1])//S+tick//2)%4
        phosphor=np.array([[51,40,49],[111,88,102],[202,166,187],[100,76,94]])[column]
        striped=.28*scene+.72*phosphor[None,:,:]
        strength=coverage*(1,1,.72,.36)[tick-1]
        return (bg+(striped-bg)*strength[:,:,None]).astype(np.uint8)
    tick-=4
    if tick<=30 or tick>=88:
        return bg
    # Interlace four fields to keep each LCD update within its 25 ms slot.
    rows=(np.arange(240)//2)%4
    if tick>=85:
        return np.where((rows<tick-84).repeat(S)[:,None,None],bg,portrait)
    if tick>=72:
        return portrait
    black=10
    if tick>=62:
        y,x=np.mgrid[:240*S,:240*S]/S
        eyes=np.maximum(np.exp(-((x-96)/19)**2-((y-81)/10)**2),
                        np.exp(-((x-160)/18)**2-((y-80)/10)**2))
        exposure=min((tick-61)/5,1)*eyes[:,:,None]
        image=np.clip(black+(portrait.astype(np.float32)-black)*exposure,0,255).astype(np.uint8)
        activated=(rows<tick-68).repeat(S)
        image[activated]=portrait[activated]
        return image
    image=bg.copy()
    for field in range(4):
        mask=(rows==field).repeat(S)
        if tick>=31+field:
            last=tick-(tick-31-field)%4
            gain=np.clip((58-last)/19,0,1)
            rng=np.random.default_rng(1735+last)
            # Narrow violet CRT columns break sideways along tracking bands.
            x=np.arange(240)
            scan_y=np.flatnonzero(rows==field)
            slip=(scan_y+last*7)%79<7
            column=(x[None,:]+last//4+slip[:,None]*2)%4
            levels=np.array([62,95,157,85])[column]
            levels=levels+rng.normal(0,14,levels.shape)+slip[:,None]*24
            signal=levels[:,:,None]*np.array([1.16,.87,1.01])
            signal=np.clip(black+(signal-black)*gain,0,255).astype(np.uint8)
            image[mask]=signal.repeat(S,0).repeat(S,1)
    return image


def render(path,nap_preview=False,*,rgb_output=None,art=None):
    poses=json.loads(path.read_text())
    bg=cv2.imread(str(OUT.parent/"deck/art/deck.jpg"))
    bg=cv2.GaussianBlur(cv2.resize(bg,(240*S,240*S)),(5,5),1.1)
    equipment_case(bg)
    y,x=np.mgrid[:240*S,:240*S].astype(np.float32)/S
    if art is None:
        art=load_art()
    portrait=story_portrait() if any("eggTick" in p for p in poses) else None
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
        shadow=np.exp(-((x-p["x"])/27)**2-((y-216)/2.8)**2)*.33
        canvas=(bg*(1-shadow[:,:,None])).astype(np.uint8)
        for i in (0,1,3):  # legs, then the hair behind the neck
            slot=p["slots"][i]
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
        for i in (2,3):  # collar, then the face and front locks
            crop,layer=paint(p["slots"][i],p,art,front=i==3)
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
            canvas=glitch_close_up(canvas,bg,portrait,tick)
        frame=cv2.resize(canvas,(240,240),interpolation=cv2.INTER_AREA)
        if p.get("eggTick")==0 and not np.array_equal(frame,last):
            raise ValueError("Surprise did not start on the held pose")
        if p.get("eggTick")==0:
            held=frame
        if p.get("eggTick")==95 and not np.array_equal(frame,held):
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
