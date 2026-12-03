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
function emit(p,action,stance=null) {
    if(frames.length>=due) {
        const held=frames[frames.length-1];
        for(let tick=0;tick<44;tick++) frames.push({...held,eggTick:tick});
        due=frames.length+waitFrames(35,90);
    }
    frames.push({x,heading,action,stance,feet:p.feet,slots:p.slots});
}
const home=pose('Relax',0);
function pause() {
    const count=40+Math.floor(rand()*46);
    for(let i=0;i<count;i++) emit(mix(home,pose('Relax',i/fps),smooth(i/8)*smooth((count-1-i)/8)),'Relax');
}
for(let trip=0;trip<9;trip++) {
    pause();
    const room=heading===1?184-x:x-55;
    const goal=Math.min(room-3,30+rand()*64);
    let previous=home, stance=1, stop=-1;
    const start=x;
    for(let i=0;i<180;i++){
        const moving=pose('Move',(i%48)/fps);
        const weight=smooth(i/12)*(stop<0?1:1-smooth((i-stop)/12));
        const p=mix(home,moving,weight);
        const other=1-stance;
        if(p.feet[other][1]<p.feet[stance][1]-.3)stance=other;
        x+=heading*(previous.feet[stance][0]-p.feet[stance][0]);
        emit(p,'Move',stance);
        previous=p;
        if(stop<0 && Math.abs(x-start)>=goal)stop=i;
        if(stop>=0 && i-stop>=12)break;
    }
    // Eyja's patrol packs end a walk with park(), then the target-facing Relax pose.
    const distance=heading===1?184-x:x-55;
    if(distance<30 || (distance<85 && rand()<.55)) {
        heading*=-1;
        emit(home,'Relax');
    }
}
pause();
fs.writeFileSync(destination,JSON.stringify(frames));
console.log(frames.length,frames[0].slots.map(a=>a.name));
