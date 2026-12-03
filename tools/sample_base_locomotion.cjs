const fs=require('fs'),path=require('path'),vm=require('vm');
const ctx=vm.createContext({console,Float32Array,Uint8Array,Int16Array,ArrayBuffer,DataView,Math});
vm.runInContext(fs.readFileSync(process.argv[2],'utf8'),ctx);
const spine=ctx.spine,stem=path.join(__dirname,'../assets/eyja/patrol/original/build_char_1016_agoat2');
const atlas=new spine.TextureAtlas(fs.readFileSync(stem+'.atlas','utf8'),()=>new spine.FakeTexture({width:1024,height:1024}));
const data=new spine.SkeletonBinary(new spine.AtlasAttachmentLoader(atlas)).readSkeletonData(new Uint8Array(fs.readFileSync(stem+'.skel')));
const tracks={};
for(const name of ['Move','Relax','Interact','Sit']){
 const actor=new spine.Skeleton(data), state=new spine.AnimationState(new spine.AnimationStateData(data));
 const anim=data.findAnimation(name);state.setAnimation(0,name,true);
 const frames=[];
 for(let i=0;i<=Math.ceil(anim.duration*120);i++){
   if(i)state.update(anim.duration/Math.ceil(anim.duration*120));
   state.apply(actor);actor.updateWorldTransform();
   frames.push(Object.fromEntries(actor.bones.filter(b=>/^F_(Face$|Body$|Hip$|[LR]_(Foot|Leg|Thigh|Calf|Knee|Ankle)$)/.test(b.data.name)).map(b=>[b.data.name,[b.worldX,b.worldY,Math.atan2(b.c,b.a)*180/Math.PI].map(v=>+v.toFixed(4))])));
 }
 tracks[name]={seconds:anim.duration,frames};
}
fs.writeFileSync(process.argv[3],JSON.stringify(tracks));
