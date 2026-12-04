// Sample the standalone rig with Spine 3.8; write screen-space poses for the preview.
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const [runtime,destination,initialSeed]=process.argv.slice(2);
const dir=path.join(__dirname,'../assets/priestess/base-style');
const ctx=vm.createContext({console,Float32Array,Uint8Array,Int16Array,ArrayBuffer,DataView,Math});
vm.runInContext(fs.readFileSync(runtime,'utf8'),ctx);
const s=ctx.spine;
const atlas=new s.TextureAtlas(fs.readFileSync(path.join(dir,'rig.atlas'),'utf8'),()=>new s.FakeTexture({width:1024,height:1024}));
const data=new s.SkeletonJson(new s.AtlasAttachmentLoader(atlas)).readSkeletonData(JSON.parse(fs.readFileSync(path.join(dir,'rig.json'))));
const actor=new s.Skeleton(data);
const fps=40, frames=[];
const eggFrames=96;
let seed=initialSeed===undefined ? require('node:crypto').randomBytes(4).readUInt32LE() : Number(initialSeed)>>>0;
let x=85, heading=1;
const rand=()=>((seed=(Math.imul(seed,1664525)+1013904223)>>>0)/4294967296);
// A separate clock keeps patrol choices independent of the surprise.
let eventSeed=(seed^0x9e3779b9)>>>0;
function waitFrames(minSeconds,maxSeconds) {
    eventSeed=(Math.imul(eventSeed,1664525)+1013904223)>>>0;
    return minSeconds*fps+Math.floor(eventSeed/4294967296*((maxSeconds-minSeconds)*fps+1));
}
let due=waitFrames(9,32);
const smooth=t=>(t=Math.max(0,Math.min(1,t)),t*t*(3-2*t));
function pose(name,t) {
    actor.setToSetupPose();
    const anim=data.findAnimation(name);
    anim.apply(actor,-1,Math.min(t,anim.duration),false,null,1,s.MixBlend.replace,s.MixDirection.mixIn);
    actor.updateWorldTransform();
    return {
        ground:actor.findBone('stage').worldY,
        slots:actor.drawOrder.map(slot=>{
            const art=slot.attachment;
            const mesh=art instanceof s.MeshAttachment;
            const verts=new Float32Array(mesh?art.worldVerticesLength:8);
            if(mesh) art.computeWorldVertices(slot,0,verts.length,verts,0,2);
            else art.computeWorldVertices(slot.bone,verts,0,2);
            return {name:art.name,verts:Array.from(verts)};
        }),
        feet:['farContact','nearContact'].map(n=>{const b=actor.findBone(n);return [b.worldX,b.worldY]})
    };
}
function mix(a,b,w) {
    const lerp=(a,b)=>a.map((v,i)=>v+(b[i]-v)*w);
    return {slots:a.slots.map((sl,i)=>({name:sl.name,verts:lerp(sl.verts,b.slots[i].verts)})),
            feet:a.feet.map((f,i)=>lerp(f,b.feet[i]))};
}
function emit(p,action,stance=null,details={}) {
    if(frames.length>=due) {
        const held=frames[frames.length-1];
        for(let tick=0;tick<eggFrames;tick++) frames.push({...held,eggTick:tick});
        due=frames.length+waitFrames(35,90);
    }
    frames.push({x,heading,action,stance,feet:p.feet,slots:p.slots,...details});
}
const home=pose('Relax',0);
function pause() {
    const count=40+Math.floor(rand()*46);
    for(let i=0;i<count;i++) emit(mix(home,pose('Relax',i/fps),smooth(i/8)*smooth((count-1-i)/8)),'Relax');
}
function face(direction) {
    if(heading!==direction) {
        heading=direction;
        emit(home,'Relax');
    }
}
function walk(goal) {
    const cycle=Array.from({length:48},(_,i)=>pose('Move',i/fps));
    const startCycle=Array.from({length:15},(_,i)=>pose('StartWalk',i/fps));
    function step(i,stop,state) {
        const moving=i<startCycle.length ? startCycle[i] : cycle[i%48];
        // As in Eyja's park(), cross into the frozen Relax pose in .30 s.
        const p=mix(home,moving,1-Math.min(1,Math.max(0,(i-stop)/12)));
        let foot=state.foot;
        if(p.feet[1-foot][1]<p.feet[foot][1]-.3) foot=1-foot;
        return {p,foot,travel:state.travel+state.p.feet[foot][0]-p.feet[foot][0]};
    }
    // Find the stride whose *settled* distance reaches the destination.
    let state={p:home,foot:1,travel:0}, bestStop=0, error=Infinity;
    for(let i=0;i<180;i++) {
        state=step(i,Infinity,state);
        let end=state;
        for(let j=1;j<=12;j++) end=step(i+j,i,end);
        if(Math.abs(end.travel-goal)<error) {
            error=Math.abs(end.travel-goal);
            bestStop=i;
        }
        if(state.travel>goal+24) break;
    }
    const start=x;
    state={p:home,foot:1,travel:0};
    for(let i=0;i<=bestStop+12;i++) {
        state=step(i,bestStop,state);
        x=start+heading*state.travel;
        emit(state.p,'Move',state.foot);
    }
}

// Rotate about the base of the neck so a nod stays connected to the collar.
function tiltHead(p,degrees) {
    const v=p.slots[3].verts;
    const cx=v[2]+.553*(v[4]-v[2])+.752*(v[0]-v[2]);
    const cy=v[3]+.553*(v[5]-v[3])+.752*(v[1]-v[3]);
    const angle=degrees*Math.PI/180, c=Math.cos(angle), s=Math.sin(angle);
    for(let j=0;j<v.length;j+=2) {
        const dx=v[j]-cx, dy=v[j+1]-cy;
        v[j]=cx+c*dx-s*dy; v[j+1]=cy+s*dx+c*dy;
    }
}

function activity(name) {
    const clips={Acknowledge:'GreetSequence',LookAtYou:'LookSequence',ReadTerminal:'ReadSequence',Sit:'SeatSequence',Nap:'NapSequence'};
    const clip=clips[name];
    const count=Math.round(data.findAnimation(clip).duration*fps)+1;
    for(let i=0;i<count;i++) {
        const p=pose(clip,i/fps);
        const details={ground:p.ground};
        if(name==='LookAtYou') {
            const t=i/fps;
            const turn=(start,arrive,leave,end)=>smooth((t-start)/(arrive-start))*smooth((end-t)/(end-leave));
            details.look={gaze:turn(.04,.24,1.40,1.77),face:turn(.17,.87,1.54,2.52)};
            // The Listen clip has a pronounced sideways tilt. Keep a little of
            // that motion when she makes eye contact, pivoting at the collar.
            const head=p.slots[3].verts;
            const roll=Math.atan2(head[5]-head[3],head[4]-head[2])*180/Math.PI;
            tiltHead(p,-.62*roll*details.look.face);
            // The shoulders follow the gaze. Keep the collar at its attachment
            // and let the tablet and both hands travel together below it.
            const follow=turn(.27,.98,1.92,2.61);
            const coat=p.slots[2].verts, collarY=(coat[3]+coat[5])/2;
            for(let j=0;j<coat.length;j+=2) coat[j]+=.055*(coat[j+1]-collarY)*follow;
        } else if(name==='ReadTerminal') {
            // Eyja's Listen gesture enters on the first 30% and releases over the last 32%.
            const u=Math.max(0,(i-1)/(count-15));
            const focus=smooth(u/.30)*smooth((1-u)/.32);
            tiltHead(p,-21*focus);
            details.terminal={open:focus,progress:Math.min(u,1)};
        } else if(name==='Acknowledge') {
            const t=i/fps;
            const nod=Math.sin(Math.PI*smooth((t-.50)/.86))+.48*Math.sin(Math.PI*smooth((t-1.39)/.76));
            tiltHead(p,-12*nod);
        } else if(name==='Nap') {
            // SwingFeet has finished before the first sleepy nod. Wake up seated.
            const t=(i-159)/fps; // standing lead-in + 34 seated frames + 124 swing frames
            const drowse=smooth(t/1.25)*smooth((4.35-t)/.72);
            const breath=1.2*Math.sin(2*Math.PI*t/2.5)*drowse;
            tiltHead(p,-16*drowse+breath);
            // Linger half awake, then settle. The first waking slit precedes the head lift.
            const closing=.52*smooth((t-.12)/.48)+.48*smooth((t-.80)/.23);
            const waking=.27*smooth((t-3.42)/.20)+.73*smooth((t-3.71)/.39);
            details.eyes=closing*(1-waking);
        }
        emit(p,name,null,details);
    }
}

// Board clips meet at two exact standing poses. The firmware picks an edge
// at runtime; the egg occupies its timed-event slot, never a baked-in timer.
if(['--board','--quiet-board'].includes(process.argv[5])) {
    fs.mkdirSync(destination,{recursive:true});
    due=Infinity;
    const anchors=[83,122]; // second anchor is the equipment case
    const activities=[['Relax','Move','LookAtYou','ReadTerminal','Acknowledge','Egg'],
                      ['Relax','Move','LookAtYou','Sit','Nap']];
    for(const [node,names] of activities.entries()) for(const [id,name] of names.entries()) {
        frames.length=0; x=anchors[node]; heading=node===0?1:-1;
        emit(home,'Relax');
        if(name==='Relax') pause();
        else if(name==='Move') {
            const target=anchors[1-node];
            walk(Math.abs(target-x));
            const scale=(target-anchors[node])/(x-anchors[node]);
            for(const f of frames) f.x=anchors[node]+scale*(f.x-anchors[node]);
            x=target;heading=-heading;
            frames.at(-1).x=x;
        } else if(name==='Egg') {
            for(let eggTick=0;eggTick<eggFrames;eggTick++) emit(home,'Relax',null,{eggTick});
        } else activity(name);
        emit(home,'Relax');
        fs.writeFileSync(path.join(destination,(8*node+id)+'.json'),JSON.stringify(frames));
    }
    if(process.argv[5]==='--quiet-board') {
        frames.length=0; x=161; heading=-1;
        emit(home,'Relax');
        walk(78);
        const scale=78/(161-x);
        for(const f of frames) f.x=161+(f.x-161)*scale;
        x=83;
        emit(home,'Relax');
        fs.writeFileSync(path.join(destination,'return.json'),JSON.stringify(frames));
    }
    return;
}

let bag=[];
let previousActivity;
function drawActivity() {
    if(!bag.length) {
        bag=['Relax','Acknowledge','LookAtYou','ReadTerminal','Sit'];
        for(let i=bag.length-1;i>0;i--) {
            const j=Math.floor(rand()*(i+1));
            [bag[i],bag[j]]=[bag[j],bag[i]];
        }
        if(bag.at(-1)===previousActivity) [bag[0],bag[4]]=[bag[4],bag[0]];
    }
    return previousActivity=bag.pop();
}
let justWoke=false;
for(let trip=0;trip<9;trip++) {
    if(!justWoke) pause();
    const next=drawActivity();
    if(next==='Sit') {
        const distance=122-x;
        if(Math.abs(distance)>3) {
            face(Math.sign(distance));
            walk(Math.abs(distance));
        }
    } else {
        let room=heading===1?174-x:x-66;
        if(room<30 || (room<85 && rand()<.55)) face(-heading);
        room=heading===1?174-x:x-66;
        walk(Math.min(room-3,30+rand()*64));
    }
    justWoke=next==='Sit' && rand()<.45;
    if(next!=='Relax') activity(justWoke ? 'Nap' : next);
}
if(justWoke) walk(28);
pause();
fs.writeFileSync(destination,JSON.stringify(frames));
console.log(frames.length,frames[0].slots.map(a=>a.name));
