"""Compare the installed walk and look with a quieter, same-direction stop."""
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from build_patrol_pack import CLIP, FRAME, decode_delta, expanded_rgb
from render_priestess_base import OUT, render


def smooth(t):
    t = max(0, min(1, t))
    return t*t*(3-2*t)


def slow_walk(poses, speed=0.65, heading=1):
    # Resample world travel and vertices on the same clock to preserve foot plants.
    moving = poses[:-1]
    for time in np.linspace(0, len(moving)-1, round((len(moving)-1)/speed)+1):
        i = int(time)
        a, b = moving[i], moving[min(i+1, len(moving)-1)]
        w = time-i
        def mix(left, right):
            return (np.asarray(left)*(1-w)+np.asarray(right)*w).tolist()
        yield {**a, 'heading': heading, 'x': mix(a['x'], b['x']),
               'feet': mix(a['feet'], b['feet']),
               'slots': [{**s, 'verts': mix(s['verts'], t['verts'])}
                         for s, t in zip(a['slots'], b['slots'])]}


def quiet_glance(rest, x):
    for i in range(152):
        # Breathing at 40 Hz. Only the head view is exposed on twos.
        p = dict(rest[i % len(rest)], x=x, heading=1)
        t = i/40
        head_t = (i//2)*2/40
        gaze = smooth((t-.48)/.15)*(1-smooth((t-1.55)/.23))
        face = .41*smooth((head_t-.65)/.36)*(1-smooth((head_t-1.66)/.48))
        if face or gaze:
            p['look'] = {'face': face, 'gaze': gaze}
        yield p


def installed_frames(clip_ids):
    data = (OUT/'patrol.bin').read_bytes()
    colors = expanded_rgb(np.frombuffer(data, '<u2', 256, 64)).astype(np.uint8)
    for clip in clip_ids:
        _, count, table, _ = CLIP.unpack_from(data, 576+16*clip)
        for i in range(count):
            start, flags = FRAME.unpack_from(data, table+8*i)
            if not i:
                pixels = np.frombuffer(data, np.uint8, 57600, start).reshape(240,240).copy()
                continue
            if flags:
                decode_delta(data[start:start+flags], pixels)
            yield cv2.cvtColor(colors[pixels], cv2.COLOR_RGB2BGR)


def preview(runtime):
    with TemporaryDirectory() as work:
        tmp = Path(work)
        subprocess.run(['node', Path(__file__).with_name('sample_priestess_patrol.cjs'),
                        runtime, tmp, '1735', '--board'], check=True)
        read = lambda i: json.loads((tmp/f'{i}.json').read_text())
        walk = list(slow_walk(read(1)))
        rest = read(8)[1:-1]
        poses = [walk[0]]*20 + walk
        poses.extend(quiet_glance(rest,122))
        # Carry on in the same direction. No instant flip on arriving at the case.
        poses.extend(dict(p, x=p['x']+39) for p in walk)
        poses.extend([poses[-1]]*24)
        scene = tmp/'quiet.json'
        scene.write_text(json.dumps(poses))
        raw = tmp/'quiet.rgb'
        with raw.open('wb') as fp:
            render(scene, rgb_output=fp)
        right = np.fromfile(raw, dtype=np.uint8).reshape(len(poses),240,240,3)
        old = list(installed_frames([1,10,8,9]))
        left = [old[0]]*20 + old
        # Keep breathing after the shorter board route ends.
        idle = list(installed_frames([0]))
        code = cv2.VideoWriter_fourcc(*'VP90')
        dest = OUT/'quiet-walk-comparison.webm'
        writer = cv2.VideoWriter(str(dest), code, 40, (488,240))
        if not writer.isOpened():
            raise RuntimeError('VP9 unavailable')
        divider = np.full((240,8,3), 28, np.uint8)
        for i, rgb in enumerate(right):
            board = left[i] if i<len(left) else idle[(i-len(left))%len(idle)]
            writer.write(np.hstack((board, divider, cv2.cvtColor(rgb,cv2.COLOR_RGB2BGR))))
        writer.release()
        cap = cv2.VideoCapture(str(dest))
        assert cap.get(5)==40 and sum(1 for _ in iter(lambda: cap.read()[0], False))==len(poses)
        cap.release()
        print('frames', len(poses), 'walk frames old/new', len(read(1))-1, len(walk),
              'travel', walk[-1]['x']-walk[0]['x'])


if __name__=='__main__':
    preview(Path(sys.argv[1]))
