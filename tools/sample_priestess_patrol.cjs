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
        for(let tick=0;tick<44;tick++) frames.push({...held,eggTick:tick});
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
    function step(i,stop,state) {
        const weight=smooth(i/12)*(1-smooth((i-stop)/12));
        const p=mix(home,cycle[i%48],weight);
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
    const cx=(v[0]+v[6])/2, cy=(v[1]+v[7])/2+19;
    const angle=degrees*Math.PI/180, c=Math.cos(angle), s=Math.sin(angle);
    for(let j=0;j<v.length;j+=2) {
        const dx=v[j]-cx, dy=v[j+1]-cy;
        v[j]=cx+c*dx-s*dy; v[j+1]=cy+s*dx+c*dy;
    }
}

function activity(name) {
    const counts={Acknowledge:121,LookAtYou:97,ReadTerminal:143,Sit:177};
    const count=counts[name];
    const seatPose=pose('Sit',0);
    const seatGround=Math.min(...seatPose.feet.map(f=>f[1]));
    for(let i=0;i<count;i++) {
        const t=i/fps, w=smooth(i/20)*smooth((count-1-i)/20);
        const source=name==='Sit'?'Sit':name==='Acknowledge'?'Interact':'Relax';
        const p=mix(home,pose(source,t%data.findAnimation(source).duration),w);
        const details={};
        if(name==='LookAtYou') {
            p.slots[3].name='head'+Math.round(8*(1-w));
            p.slots[2].name='coat'+Math.round(8*(1-w));
            tiltHead(p,7*w);
        } else if(name==='Acknowledge') {
            const nod=Math.sin(Math.PI*smooth((t-.50)/.86))+.48*Math.sin(Math.PI*smooth((t-1.39)/.76));
            tiltHead(p,-14*nod);
        } else if(name==='ReadTerminal') {
            const focus=smooth((i-7)/18)*smooth((count-1-i)/20);
            tiltHead(p,-(12+2*Math.sin(t*4))*focus);
            details.terminal={open:focus,progress:i/(count-1)};
        } else {
            // The seat carries the hips while the shins swing below the knees.
            details.ground=(1-w)*Math.min(...home.feet.map(f=>f[1]))+w*seatGround;
            for(let leg=0;leg<2;leg++) {
                const v=p.slots[leg].verts;
                // Fold the thighs toward the viewer's side of the box. Both
                // shoes clear the deck while the coat stays against the lid.
                for(let row=1;row<v.length/4;row++) {
                    const bend=Math.min(row/2,1)*w;
                    for(const col of [0,2]) {
                        v[4*row+col]+=7*bend;
                        v[4*row+col+1]+=10*bend;
                    }
                }
                const kneeX=(v[8]+v[10])/2, kneeY=(v[9]+v[11])/2;
                const a=.23*w*Math.sin(2*Math.PI*t/1.5+leg*Math.PI);
                for(let j=12;j<v.length;j+=2) {
                    const dx=v[j]-kneeX,dy=v[j+1]-kneeY;
                    v[j]=kneeX+dx*Math.cos(a)-dy*Math.sin(a);
                    v[j+1]=kneeY+dx*Math.sin(a)+dy*Math.cos(a);
                }
            }
        }
        emit(p,name,null,details);
    }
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
for(let trip=0;trip<9;trip++) {
    pause();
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
    if(next!=='Relax') activity(next);
}
pause();
fs.writeFileSync(destination,JSON.stringify(frames));
console.log(frames.length,frames[0].slots.map(a=>a.name));
