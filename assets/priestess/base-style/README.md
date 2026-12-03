# 普瑞赛斯 · 基建风格全身模型

[40 FPS 原速预览](preview.webm)在 240 × 240 甲板上展示普瑞赛斯的随机漫步和互动。站姿高约 181 px。种子 1718 的录像中，5.93 秒开始坐上器材箱晃腿，13.43 秒打开终端查看信号，19.70 秒转脸看向镜头，25.50 秒点头回应，27.18 秒触发正脸彩蛋。

每五次停靠会随机排入一次普通停留和上面四种互动，同一种活动不会连续抽中。坐下前先走到箱边。坐姿与点头时的重心变化分别取自艾雅法拉基建骨骼的 `Sit` 和 `Interact`。交替晃腿、二段点头、抬眼看人和查阅信号按普瑞赛斯的造型编排。

角色造型依照普瑞赛斯第 15 章立绘改绘为 Q 版。艾雅法拉基建版提供人物比例参考，以及 `Relax`、`Move` 的运动参考。采样原骨骼的脸、髋、大腿、小腿与脚的位置和角度后，将它们映射到普瑞赛斯自己的分层贴图。完整步态周期为 1.20 秒。行走时根据支撑脚的位移推进角色。换向沿用艾雅法拉漫步版的动作交接方式：先用约 0.30 秒收步，站稳后在同一位置翻向，然后待机。

彩蛋按播放时间独立抽取。第一次在 9 至 32 秒之间，此后每次退场到下次出现间隔 35 至 90 秒。镜头迅速推近并切到角色原画的正脸和披肩。1.10 秒后回到触发瞬间的姿势，接着走动或待机。

## 模型文件

- `rig.json`、`rig.atlas`、`rig.png` 是一套独立的 Spine 3.8 JSON 模型，包含 `Relax`、`Move`、`Turn`、`Interact`、`Sit`。预览调度器在这些骨骼姿势上叠加视线、点头和晃腿，渲染器负责终端投影和正脸特写。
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
