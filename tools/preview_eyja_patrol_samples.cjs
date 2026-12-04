// Read-only instrumentation of the accepted patrol generator.
const fs = require('node:fs');
const path = require('node:path');
const Module = require('node:module');

const [stage, seed] = process.argv.slice(2);
const captureBindPose = process.argv.includes('--leg-matrices');
const file = path.join(__dirname, 'eyja_base_scene.cjs');
const renderer = 'const poses = patrol ? patrolClips() : battleView ? battle() : day();';
const source = fs.readFileSync(file, 'utf8');
const [sampler, ...tail] = source.split(renderer);
if (tail.length !== 1) throw new Error('Cannot locate the patrol renderer');

function instrument(code, before, after) {
    if (code.split(before).length !== 2) throw new Error('Cannot instrument: ' + before);
    return code.replace(before, after);
}

let code = instrument(sampler, 'function poseGesture(gesture, t) {',
    'let previewClosure;\nfunction poseGesture(gesture, t) {');
code = instrument(code, 'for (const track of sittingEyes)',
    'previewClosure = closure;\n        for (const track of sittingEyes)');
code = instrument(code, 'const blend=smooth((tick+1)/restFrames);',
    'previewClosure = null;\n        const blend=smooth((tick+1)/restFrames);');
code = instrument(code, 'yield {name,tick,x,originY,heading};',
    'yield {name,tick,x,originY,heading,gesture,ticks,restFrames,closure:previewClosure};');

process.argv.splice(2, Infinity, stage, seed, '--mixed', '--patrol');
const probe = new Module(file, module);
probe.filename = file;
probe._compile(code + `
const stream = patrolClips();
const joints = actor.bones.filter(b => /^F_(Face|Hip|[LR]_(Foot|Leg|Thigh))$/.test(b.data.name));
const frames = Array.from({length:16}, () => []);
let result;
while (!(result = stream.next()).done) {
    const pose = result.value;
    frames[pose.id].push({
        ...pose,
        ${captureBindPose ? `legBones: Object.fromEntries(joints.filter(b=>/_(Thigh|Leg|Foot)$/.test(b.data.name)).map(b=>[b.data.name,
            {index:b.data.index, parent:b.parent.data.name, matrix:[b.a,b.b,b.worldX,b.c,b.d,b.worldY]}])),` : ''}
        joints: Object.fromEntries(joints.map(b => [b.data.name,
            [b.worldX, b.worldY, Math.atan2(b.c, b.a)*180/Math.PI]])),
    });
}
process.stdout.write(JSON.stringify({frames, clips:result.value}));
`, file);
