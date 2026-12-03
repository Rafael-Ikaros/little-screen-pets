# 普瑞赛斯 · 基建风格全身模型

[40 FPS 原速预览](preview.webm)在 240 × 240 甲板上展示普瑞赛斯漫步、停步换向和突然凑近镜头。站姿高约 181 px。这段录像使用种子 1718，第一次换向在 3.33 秒，正脸彩蛋在 27.18 秒。

角色造型依照普瑞赛斯第 15 章立绘改绘为 Q 版。艾雅法拉基建版提供人物比例参考，以及 `Relax`、`Move` 的运动参考。采样原骨骼的脸、髋、大腿、小腿与脚的位置和角度后，将它们映射到普瑞赛斯自己的分层贴图。完整步态周期为 1.20 秒。行走时根据支撑脚的位移推进角色。换向沿用艾雅法拉漫步版的动作交接方式：先用约 0.30 秒收步，站稳后在同一位置翻向，然后待机。

彩蛋按播放时间独立抽取。第一次在 9 至 32 秒之间，此后每次退场到下次出现间隔 35 至 90 秒。镜头迅速推近并切到角色原画的正脸和披肩。1.10 秒后回到触发瞬间的姿势，接着走动或待机。

## 模型文件

- `rig.json`、`rig.atlas`、`rig.png` 是一套独立的 Spine 3.8 JSON 模型，包含 `Relax`、`Move`、`Turn`。生成预览时使用 Spine 3.8 运行时实际加载并播放了该模型。
- `priestess-layers.psd` 是供 Live2D Cubism 后续建模的分层原画，含头部、披肩上身的正侧两种视图及两条腿。当前播放采用 Spine。
- `parts.png` 是 Q 版改绘的部件原画，`review.json` 记录视频解码结果和站立脚鞋底测量值。

## 复现

在仓库根目录运行。需要 Node.js、Python、NumPy、Pillow、SciPy、带 VP9 编码的 OpenCV，以及 [Spine 3.8 的 Canvas 运行时](https://github.com/EsotericSoftware/spine-runtimes/blob/3.8/spine-ts/build/spine-canvas.js)。前两条命令从随仓库附带的艾雅法拉基建骨骼重新生成模型，后两条从模型生成预览。

```powershell
New-Item -ItemType Directory -Force firmware/output | Out-Null
node tools/sample_base_locomotion.cjs path/to/spine-canvas.js firmware/output/base-motion.json
python tools/build_priestess_base.py firmware/output/base-motion.json
node tools/sample_priestess_patrol.cjs path/to/spine-canvas.js firmware/output/priestess-poses.json 1718
python tools/render_priestess_base.py firmware/output/priestess-poses.json
```

省略 `1718` 可重新抽取种子，改变走动距离、停留时间和彩蛋出现时刻。当前文件用于模型与原速动作审核，实板帧率待测。
