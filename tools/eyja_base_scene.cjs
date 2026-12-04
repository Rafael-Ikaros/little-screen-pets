// Sample the 3.8 base skeleton. stdout is a stream of 2x premultiplied RGBA frames.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const dir = process.argv[2];
let randomState = Number(process.argv[3]) >>> 0;
function uniform() {
    randomState = (Math.imul(randomState, 1664525) + 1013904223) >>> 0;
    return randomState / 4294967296;
}
const context = vm.createContext({console, Uint8Array, Float32Array, Int16Array, ArrayBuffer, DataView, Math});
vm.runInContext(fs.readFileSync(process.argv[4]==='--transitions' ? process.argv[5] : path.join(dir, 'ark-spine-runtime.js'), 'utf8'), context);
const spine = context.spine;
const battleView = ['Front','Back'].includes(process.argv[4]) ? process.argv[4] : null;
const sampling = process.argv[4]==='--transitions';
const mixed = process.argv[4] === '--mixed';
const patrol = mixed && process.argv[5] === '--patrol';
function loadRig(view) {
    const stem = path.join(__dirname, '../assets/eyja/patrol', view
        ? 'battle/' + view + '/char_1016_agoat2' : 'original/build_char_1016_agoat2');
    const tex = sampling ? null : fs.readFileSync(path.join(dir, view ? 'battle-' + view + '.rgba' : 'ark-walk.rgba'));
    const side = sampling ? 1024 : Math.sqrt(tex.length / 4);
    const atlas = new spine.TextureAtlas(fs.readFileSync(stem + '.atlas', 'utf8'),
        () => new spine.FakeTexture({width: side, height: side}));
    const data = new spine.SkeletonBinary(new spine.AtlasAttachmentLoader(atlas))
        .readSkeletonData(new Uint8Array(fs.readFileSync(stem + '.skel')));
    return {data, actor:new spine.Skeleton(data), tex, side};
}
const bodyRig = loadRig(battleView);
const {data, actor} = bodyRig;
const spellRig = mixed ? loadRig('Front') : null;
const mix = new spine.AnimationStateData(data);
mix.defaultMix = .32;
if (!battleView) {
    mix.setMix('Sit', 'Sleep', .35);
    mix.setMix('Sleep', 'Sit', .35);
    mix.setMix('Relax', 'Sit', .40);
    mix.setMix('Sit', 'Relax', .40);
}
const state = new spine.AnimationState(mix);
const fps = 40, scale = battleView ? .36 : .443, size = 480;
const feet = ['L','R'].map(side => actor.findBone('F_' + side + '_Foot'));
const smooth = t => (t = Math.max(0,Math.min(1,t)), t*t*(3-2*t));

// Limit each cue to a whole or half stride. Visits to the rest spot can be
// scheduled between other activities, so she can lie down clear of the edge.
let x=112, direction=1, previousFeet=null, frameNumber=0, stepSpeed=0;
let previousName='', originY=216;
// The seated skirt meets the lip of the outcrop; the reclining head and
// hip rest on its top. The feet can hang freely over the front in Sit.
const furnitureOrigin = {Sit:168, Sleep:168};
const seatX = 122;
const log=[];
const extended = mixed || process.argv[4] === '--extended';

// Sample only the eye tracks of the authored seated blink. This retains its
// clipping meshes and closed-lash attachments while the body plays another pose.
const sittingEyes = patrol ? data.findAnimation('Sit').timelines.filter(track => {
    const part = data.bones[track.boneIndex] || data.slots[track.slotIndex];
    return part && /^F_[LR]_Eye/.test(part.name);
}) : [];

// These gestures add local bone offsets to the sampled Relax or Sit pose.
// Restore the exact locals after the world transform so unkeyed bones cannot
// accumulate offsets across frames. The renderer consumes the world matrices.
function poseGesture(gesture, t) {
    const saved = [];
    function offset(boneName, property, delta) {
        const bone = actor.findBone(boneName);
        saved.push([bone, property, bone[property]]);
        bone[property] += delta;
    }
    const envelope = (rise, fall) => smooth(t / rise) * smooth((1 - t) / fall);
    if (gesture === 'Glance') {
        const gaze = smooth((t-.12)/.06) * smooth((.60-t)/.09);
        const head = smooth((t-.18)/.16) * smooth((.75-t)/.20);
        for (const side of ['L','R']) {
            offset('F_'+side+'_Eyeball','y',5*gaze);
            offset('F_'+side+'_Eyeball','x',2*gaze);
        }
        offset('F_Nose','y',3*head);
        offset('F_Face','rotation',-4*head);
    } else if (gesture === 'Drowse' || gesture === 'Wake') {
        const closing = gesture === 'Drowse';
        const closure = closing ? .52*smooth(t/.43)+.48*smooth((t-.64)/.28)
            : 1-.27*smooth((t-.12)/.20)-.73*smooth((t-.39)/.41);
        // Original Sit moves from open at 2.667 s to closed at 2.867 s.
        for (const track of sittingEyes)
            track.apply(actor,-1,(80+6*closure)/30,null,1,spine.MixBlend.replace,spine.MixDirection.mixIn);
        offset('F_Face','rotation',-4*closure);
    } else if (gesture === 'Wave') {
        const lift = envelope(.27, .30);
        const wave = Math.sin(4 * Math.PI * (t - .27) / .48) *
            smooth((t - .27) / .10) * smooth((.75 - t) / .12);
        offset('F_R_Arm', 'rotation', 44 * lift);
        offset('F_R_Forearm', 'rotation', 74 * lift + 8 * wave);
        offset('F_R_Hand', 'rotation', 12 * lift + 12 * wave);
        offset('F_Face', 'rotation', -4 * lift);
    } else if (gesture === 'Listen') {
        const tilt = envelope(.30, .32);
        offset('F_Face', 'rotation', 12 * tilt);
        offset('F_R_Ear', 'rotation', -12 * envelope(.16, .30));
        offset('F_L_Ear_1', 'rotation', 7 * tilt);
        offset('F_R_Brow', 'y', 2 * tilt);
    } else if (gesture === 'SwingFeet') {
        const swing = envelope(.22, .27) * Math.sin(4 * Math.PI * t);
        for (const [side, step] of [['L', swing], ['R', -swing]]) {
            const ankle = 'F_' + side + '_Leg_ik';
            offset(ankle, 'x', 24 * step);
            offset(ankle, 'y', 8 * step * step);
            offset(ankle, 'rotation', 10 * step);
        }
    }
    actor.updateWorldTransform();
    for (const [bone, property, value] of saved) bone[property] = value;
}

function* cue(name, ticks, heading=direction, gesture=null, nextEntry=null, rate=1) {
    const startOrigin=originY, incomingSpeed=stepSpeed;
    const isTurn = heading!==direction;
    direction=heading;
    const entry=nextEntry ?? (name===previousName ? state.getCurrent(0) : state.setAnimation(0,name,name!=='Interact'));
    const restFrames = Math.max(1, Math.round(entry.mixDuration*fps));
    for(let tick=0;tick<ticks;tick++) {
        const blend=smooth((tick+1)/restFrames);
        originY=startOrigin+((furnitureOrigin[name] ?? 216)-startOrigin)*blend;
        state.update(frameNumber===0?0:rate/fps);
        state.apply(actor);
        if (gesture) poseGesture(gesture, tick / (ticks - 1));
        else actor.updateWorldTransform();
        const pos=feet.map(b=>[b.worldX,b.worldY]);
        if(previousFeet && name==='Move') {
            const j=pos[0][1]<pos[1][1]?0:1;
            stepSpeed=(previousFeet[j][0]-pos[j][0])*scale*heading;
            x+=stepSpeed;
        } else if(previousName==='Move' && tick<8) {
            x+=incomingSpeed*(1-smooth((tick+1)/8));
        }
        previousFeet=pos;
        yield {name,tick,x,originY,heading};
        frameNumber++;
    }
    log.push({name,gesture,turn:isTurn,heading:direction,end:frameNumber,x:+x.toFixed(1)});
    previousName=name;
}
function* travel(goal) {
    const heading=Math.sign(goal-x);
    if(!heading || Math.abs(goal-x)<13) return;
    const start=x;
    // Stop on the next contact instead of dragging the last planted foot to
    // an exact coordinate. The park position is a region, not a rail clamp.
    for(const pose of cue('Move',120,heading)) {
        yield pose;
        if(pose.tick>=14 && Math.abs(x-start)>=Math.abs(goal-start)-4) {
            previousName='Move';
            frameNumber++;
            log.push({name:'Move',heading,end:frameNumber,x:+x.toFixed(1)});
            break;
        }
    }
    yield* cue('Relax',22+Math.floor(uniform()*18));
}
function* day() {
    // Default is a keyed setup pose with zero duration.
    yield* cue('Default',1);
    yield* cue('Relax',32+Math.floor(uniform()*14));
    // A shuffled set gives a short audition coverage of every behavior.
    // Distances, dwell times, and the order of the two longer activities vary.
    const activities=uniform()<.5?['Interact','rest']:['rest','Interact'];
    const gestures = extended && uniform()<.5 ? ['Listen','Wave'] : ['Wave','Listen'];
    let nextSpell = mixed ? fps*(3+uniform()*3) : Infinity;
    for(const activity of activities) {
        if (extended) yield* cue('Relax', 108, direction, gestures.shift());
        const toward=x<127 ? 1 : -1;
        const far=toward>0 ? 148+uniform()*11 : 86+uniform()*12;
        yield* travel(far);
        if(uniform()<.72) yield* travel(toward>0 ? 87+uniform()*12 : 149+uniform()*10);
        if(frameNumber >= nextSpell) {
            // Walk into a clear casting spot facing the open side of the screen.
            const fromLeft = x < 120;
            yield* travel(fromLeft ? 80 : 160);
            yield* travel(fromLeft ? 102 : 138);
            yield* castSpell();
            nextSpell = frameNumber + fps*(14+uniform()*10);
        }
        if(activity==='rest') {
            yield* travel(seatX);
            yield* cue('Sit',clipFrames('Sit')+24+Math.floor(uniform()*14));
            if (extended) yield* cue('Sit', 124, direction, 'SwingFeet');
            yield* cue('Sleep',2*clipFrames('Sleep')+15);
            yield* cue('Sit',48);
        } else {
            yield* cue('Interact',126);
        }
        yield* cue('Relax',44+Math.floor(uniform()*18));
    }
}

// Both front rigs share the body bind pose. Align their animated joints
// before blending the skins. Each mesh keeps its own expression and deforms.
const spellState = mixed ? new spine.AnimationState(new spine.AnimationStateData(spellRig.data)) : null;
const castBody = mixed ? new spine.Skeleton(data) : null;
const bodyLinks = mixed ? castBody.bones.map(b => [b,actor.findBone(b.data.name),
    spellRig.actor.findBone(b.data.name)]) : [];
const castFront = mixed ? new spine.Skeleton(spellRig.data) : null;
const frontLinks = mixed ? castFront.bones.map(b=>[b,castBody.findBone(b.data.name)
    || spellRig.actor.findBone(b.data.name)]) : [];
const staffSlots = mixed ? spellRig.actor.drawOrder.filter(s=>s.data.name.startsWith('C_')) : [];
const staffHand = mixed ? spellRig.actor.findBone('F_R_Handweapon') : null;
const skinHand = mixed ? castBody.findBone('F_R_Handweapon') : null;
let lastSpell;
function copySlots(from,to) {
    for (const src of from.slots) {
        const dst = to.slots[src.data.index];
        dst.setAttachment(src.attachment);
        dst.color.setFromColor(src.color);
        dst.deform.length = src.deform.length;
        for (let j=0;j<src.deform.length;j++) dst.deform[j]=src.deform[j];
    }
    from.drawOrder.forEach((slot,i)=>{to.drawOrder[i]=to.slots[slot.data.index];});
}
function prepareCastBody(weight) {
    // Sample AFTER both rigs' IK and hair/face constraints. Their local
    // control rotations can differ even when the final head poses coincide.
    for (const [dst,base,target] of bodyLinks) {
        const combat = target || base;
        dst.worldX = base.worldX+(combat.worldX-base.worldX)*weight;
        dst.worldY = base.worldY+(combat.worldY-base.worldY)*weight;
        for (const [hx,hy] of [['a','c'],['b','d']]) {
            const from = Math.atan2(base[hy],base[hx]);
            const delta = Math.atan2(combat[hy],combat[hx])-from;
            const angle = from + weight*Math.atan2(Math.sin(delta),Math.cos(delta));
            const length = (1-weight)*Math.hypot(base[hx],base[hy]) +
                weight*Math.hypot(combat[hx],combat[hy]);
            dst[hx] = length*Math.cos(angle);
            dst[hy] = length*Math.sin(angle);
        }
    }
    for (const [dst,src] of frontLinks)
        for (const key of ['worldX','worldY','a','b','c','d']) dst[key]=src[key];
    copySlots(actor,castBody);
    copySlots(spellRig.actor,castFront);
}

function* castSpell(variant) {
    const variants = [['Skill_1_Begin','Skill_1_Loop'], ['Skill_2'],
        ['Skill_3_Begin','Skill_3_Loop','Skill_3_End']];
    const candidates = variants.filter(clips => clips[0] !== lastSpell);
    const spell = variant === undefined ? candidates[Math.floor(uniform()*candidates.length)] : variants[variant];
    lastSpell = spell[0];
    const sequence = ['Idle', ...spell, 'Idle'];
    const transition = 24;
    spellState.clearTracks();
    spellRig.actor.setToSetupPose();
    for (const [index,name] of sequence.entries()) {
        const draw = index===0, stow = index===sequence.length-1;
        const ticks = draw || stow ? transition : Math.round(spellRig.data.findAnimation(name).duration*fps);
        const entry = spellState.setAnimation(0,name,false);
        entry.mixDuration = stow ? .20 : 0;
        for (const pose of cue('Relax',ticks)) {
            spellState.update(pose.tick===0 ? 0 : 1/fps);
            spellState.apply(spellRig.actor);
            spellRig.actor.updateWorldTransform();
            const t = pose.tick/(ticks-1);
            const weight = draw ? smooth(t) : stow ? smooth(1-t) : 1;
            prepareCastBody(weight);
            yield {...pose, castWeight:weight};
        }
        log[log.length-1].gesture = draw ? 'Draw staff' : stow ? 'Stow staff' : name;
    }
}

function clipFrames(name) {
    return Math.round(data.findAnimation(name).duration * fps);
}

function* battle() {
    // Begin and End already describe transitions. Play their authored keys
    // at full weight and use only a short mix when returning to normal Idle.
    for (const name of ['Idle','Attack','Idle','Skill_1_Begin','Skill_1_Idle',
        'Skill_1_Loop','Idle','Skill_2','Idle','Skill_3_Begin','Skill_3_Idle',
        'Skill_3_Loop','Skill_3_End','Idle']) {
        const entry = state.setAnimation(0, name, false);
        entry.mixDuration = name === 'Idle' ? .12 : 0;
        const ticks = clipFrames(name);
        for (let tick=0; tick<ticks; tick++) {
            state.update(tick === 0 ? 0 : 1/fps);
            state.apply(actor);
            actor.updateWorldTransform();
            yield {x:96, heading:1, originY:222};
            frameNumber++;
        }
        log.push({name,end:frameNumber});
    }
}

const quad=[0,1,2,2,3,0];
const clipper = new spine.SkeletonClipping();
const out=Buffer.alloc(size*size*4);
const otherSkin=mixed ? Buffer.alloc(out.length) : null;
function drawTriangle(v,uv,ia,ib,ic,alpha,{tex, side}) {
    const a=ia*2,b=ib*2,c=ic*2;
    const x=v[a],y=v[a+1],bx=v[b]-x,by=v[b+1]-y,cx=v[c]-x,cy=v[c+1]-y;
    const det=bx*cy-by*cx;
    if(Math.abs(det)<.0001)return;
    const xmax=Math.min(size-1,Math.ceil(x+Math.max(0,bx,cx))),ymax=Math.min(size-1,Math.ceil(y+Math.max(0,by,cy)));
    const xmin=Math.max(0,Math.floor(x+Math.min(0,bx,cx))),ymin=Math.max(0,Math.floor(y+Math.min(0,by,cy)));
    for(let py=ymin;py<=ymax;py++)for(let px=xmin;px<=xmax;px++) {
        const dx=px+.5-x,dy=py+.5-y,wb=(dx*cy-dy*cx)/det,wc=(bx*dy-by*dx)/det,wa=1-wb-wc;
        if(Math.min(wa,wb,wc)<0)continue;
        const tx=Math.max(0,Math.min(side-1,Math.floor(side*(wa*uv[a]+wb*uv[b]+wc*uv[c]))));
        const ty=Math.max(0,Math.min(side-1,Math.floor(side*(wa*uv[a+1]+wb*uv[b+1]+wc*uv[c+1]))));
        const off=4*(ty*side+tx), dst=4*(py*size+px), opacity=alpha*tex[off+3]/255;
        for(let ch=0;ch<3;ch++)out[dst+ch]=Math.round(tex[off+ch]*opacity+out[dst+ch]*(1-opacity));
        out[dst+3]=Math.round(255*opacity+out[dst+3]*(1-opacity));
    }
}
function drawSlots(pose, slots, rig) {
    for(const slot of slots) {
        const staff = rig===spellRig && slot.data.name.startsWith('C_');
        const art=slot.attachment;
        if(!art||!slot.bone.active) {
            clipper.clipEndWithSlot(slot);
            continue;
        }
        if(art instanceof spine.ClippingAttachment) {
            clipper.clipStart(slot,art);
            continue;
        }
        const alpha=slot.color.a*art.color.a*(staff ? smooth(pose.castWeight) : 1);
        if(alpha<.002) {
            clipper.clipEndWithSlot(slot);
            continue;
        }
        let v,tri,uv=art.uvs;
        if(art instanceof spine.RegionAttachment) {
            v=new Float32Array(8); art.computeWorldVertices(slot.bone,v,0,2);tri=quad;
        } else if(art instanceof spine.MeshAttachment) {
            v=new Float32Array(art.worldVerticesLength);
            art.computeWorldVertices(slot,0,v.length,v,0,2);tri=art.triangles;
        } else {
            clipper.clipEndWithSlot(slot);
            continue;
        }
        if(clipper.isClipping()) {
            clipper.clipTriangles(v,v.length,tri,tri.length,uv,slot.color,null,false);
            const clipped=clipper.clippedVertices;
            v=[]; uv=[];
            for(let k=0;k<clipped.length;k+=8) {
                v.push(clipped[k],clipped[k+1]);
                uv.push(clipped[k+6],clipped[k+7]);
            }
            tri=clipper.clippedTriangles;
        }
        for(let i=0;i<v.length;i+=2) {
            if (staff) {
                // Retain the floating staff's authored displacement from the
                // hand. Shorten only the prop for clearance above the horns.
                v[i] = skinHand.worldX + .63*(v[i]-staffHand.worldX);
                v[i+1] = skinHand.worldY + .63*(v[i+1]-staffHand.worldY);
            }
            v[i]=2*(pose.x+pose.heading*scale*(v[i]+16));
            v[i+1]=2*(pose.originY-scale*v[i+1]);
        }
        for(let j=0;j<tri.length;j+=3)drawTriangle(v,uv,tri[j],tri[j+1],tri[j+2],alpha,rig);
        clipper.clipEndWithSlot(slot);
    }
    clipper.clipEnd();
}

const anchors = [{x:100, heading:1}, {x:140, heading:-1}];

function resetPatrol(node) {
    ({x, heading:direction} = anchors[node]);
    originY=216;
    previousFeet=null;
    previousName='';
    frameNumber=0;
    stepSpeed=0;
    state.clearTracks();
    actor.setToSetupPose();
}

function* canonical(node) {
    resetPatrol(node);
    yield* cue('Relax',1);
}

function* park() {
    // Ease into the same frozen Relax pose used at every clip boundary.
    const entry = state.setAnimation(0, 'Relax', false);
    entry.mixDuration = .30;
    entry.animationEnd = entry.animationStart;
    yield* cue('Relax',13,direction,null,entry);
}

function* walk() {
    yield* cue('Move',56,direction,null,null,36/56);
    yield* park();
}

function* patrolCast(variant) {
    yield* castSpell(variant);
    yield* park();
}

function* patrolClips() {
    const clips = [];
    for (const [node, anchor] of anchors.entries()) {
        const other = 1-node;
        const actions = [
            function* () {
                // The first canonical frame samples time zero of this loop.
                yield* cue('Relax',clipFrames('Relax'),direction,'Glance');
            },
            function* () {
                // Measure the planted stride and the deceleration from the same
                // initial pose, then fit that distance to the two fixed anchors.
                let stop;
                for (const pose of walk()) stop=pose.x;
                for (const _ of canonical(node)) {}
                const ratio = (anchors[other].x-anchor.x)/(stop-anchor.x);
                let settled;
                for (const pose of walk()) {
                    settled = {...pose, x:anchor.x+(pose.x-anchor.x)*ratio};
                    yield settled;
                }
                // Keep the planted pose briefly before taking the opposite heading.
                for (let i=0;i<10;i++) yield settled;
            },
            function* () {
                yield* cue('Relax',108,direction,node===0?'Wave':'Listen');
                yield* park();
            },
            function* () {
                yield* cue('Interact',clipFrames('Interact'));
                yield* park();
            },
            function* () {
                yield* cue('Sit',clipFrames('Sit')+24);
                yield* cue('Sit',84,direction,'SwingFeet');
                yield* cue('Sit',40,direction,'Drowse');
                yield* cue('Sleep',clipFrames('Sleep'));
                yield* cue('Sit',48,direction,'Wake');
                yield* park();
            },
            () => patrolCast(0),
            () => patrolCast(1),
            () => patrolCast(2),
        ];
        for (const [action, animate] of actions.entries()) {
            const id = node*8+action;
            const target = action===1 ? other : node;
            const start = log.length;
            let frames=0;
            for (const pose of canonical(node)) { yield {...pose, id}; frames++; }
            for (const pose of animate()) { yield {...pose, id}; frames++; }
            for (const pose of canonical(target)) { yield {...pose, id}; frames++; }
            clips.push({id,frames,target,cues:log.slice(start)});
        }
    }
    return clips;
}

// Capture constrained world joints AFTER the same cue/park pipeline as the pet.
// Rigs with different proportions can retarget these without interpolating images.
if (sampling) {
    function* sequence(name) {
        yield* canonical(0);
        if(name==='SeatSequence' || name==='NapSequence') {
            yield* cue('Sit',34);
            yield* cue('Sit',124,1,'SwingFeet');
            if(name==='NapSequence') yield* cue('Sit',176);
            yield* cue('Sit',24);
            yield* cue('Relax',17);
        } else if(name==='GreetSequence') {
            yield* cue('Interact',clipFrames('Interact'));
        } else if(name==='StartWalk') {
            yield* cue('Move',14);
            return;
        } else {
            yield* cue('Relax',name==='LookSequence'?98:144,1,'Listen');
        }
        yield* park();
    }
    const samples={};
    for(const name of ['SeatSequence','NapSequence','GreetSequence','LookSequence','ReadSequence','StartWalk']) {
        samples[name]=Array.from(sequence(name),p=>({
            origin:p.originY,
            ...Object.fromEntries(actor.bones.filter(b=>/^F_(Face|Hip|[LR]_(Foot|Leg|Thigh))$/.test(b.data.name))
                .map(b=>[b.data.name,[b.worldX,b.worldY,Math.atan2(b.c,b.a)*180/Math.PI]]))
        }));
    }
    process.stdout.write(JSON.stringify(samples));
    return;
}
const poses = patrol ? patrolClips() : battleView ? battle() : day();
let result;
while (!(result=poses.next()).done) {
    const pose = result.value;
    out.fill(0);
    if (pose.castWeight > 0) {
        const skinMix = smooth((pose.castWeight-.2)/.6);
        if (skinMix < 1) {
            drawSlots(pose,castBody.drawOrder,bodyRig);
            drawSlots(pose,staffSlots,spellRig);
        }
        if (skinMix > 0) {
            if (skinMix < 1) { out.copy(otherSkin); out.fill(0); }
            drawSlots(pose,castFront.drawOrder,spellRig);
            if (skinMix < 1) {
                for (let i=0;i<out.length;i++)
                    out[i]=Math.round(otherSkin[i]+skinMix*(out[i]-otherSkin[i]));
            }
        }
    } else drawSlots(pose,actor.drawOrder,bodyRig);
    if (patrol) fs.writeSync(1,Buffer.from([pose.id]));
    // A pipe may accept only a fraction of a frame per write on Windows.
    let written=0;
    while(written<out.length) written+=fs.writeSync(1,out,written,out.length-written);
}
for(const animation of (battleView || patrol ? [] : data.animations)) {
    if(!log.some(event=>event.name===animation.name))
        throw new Error('Missing base action: '+animation.name);
}
console.error(JSON.stringify(patrol ? result.value : log));
