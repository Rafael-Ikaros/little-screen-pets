# 普瑞赛斯 · 基建风格全身模型

当前实屏版采用六片腿脚贴图，分别绑定前后腿的大腿、小腿和鞋。右端收步后站稳 16 帧（0.40 秒），原地换向。左端也在脚步停住后换向。停步看镜头是单独的互动。[40 FPS 完整动作预览](board-preview.webm) · [5.5 秒双向掉头](settled-turn-40fps.webm)

## 早期动作研究与对照

[40 FPS 完整漫步](preview.webm)在 240 × 240 甲板上展示普瑞赛斯的随机漫步和互动。站姿高约 180 px。[坐下、打盹和醒来原速片段](nap-preview.webm)保留了靠近箱子与离开的脚步。种子 1735 的完整录像中，10.63 秒开始坐下打盹，20.38 秒重新迈步，28.18 秒触发正脸彩蛋，58.70 秒开始普通坐下休息。

[与艾雅法拉同步对比](seat-comparison.webm)分别对齐坐下、晃腿和起身的第一帧。两人均在 3.10 秒内晃腿两次。下方是近侧腿的两倍放大图，黄点标出膝盖，蓝点标出踝骨点，粉色菱形标出普瑞赛斯的靴口。

[起身与站姿对比](stance-comparison.webm)从左到右依次为艾雅法拉、上一版普瑞赛斯和本版普瑞赛斯。三列按起身的第一帧对齐，均以 40 FPS 原速播放。下半屏放大了两只鞋；站稳时，本版和艾雅法拉的后鞋底都比前鞋底高一个屏幕像素。

每五次停靠会随机排入一次普通停留和四种互动，同一种活动不会连续抽中。走到箱边坐下后，有 45% 的机会在晃腿结束后开始打盹。她会垂头合眼，在坐姿中醒来，再起身继续走。

动作交接从艾雅法拉漫步程序的同一套 Spine 播放逻辑逐帧采样，包括起步、互动后收势，以及 0.40 秒的站坐转换。坐下时按普瑞赛斯的腿长和箱盖高度调整髋部与鞋底，晃腿使用艾雅法拉的脚踝动作。读终端沿用倾听动作的入场和收势。打盹时的头部、眼睑和呼吸为普瑞赛斯另行编排。

[停步看向镜头的原速对比](look-preview.webm)中，她先抬眼，随后转头，正视镜头约半秒，再先移开目光、转回侧面。转头以侧脸和正脸两张原画为端点，过渡时对齐眼角、瞳孔、嘴和下颌轮廓。下半屏放大了脸部。

角色造型依照普瑞赛斯第 15 章立绘改绘为 Q 版。艾雅法拉基建版提供人物比例参考，以及 `Relax`、`Move` 的运动参考。采样原骨骼的脸、髋、大腿、小腿与脚的位置和角度后，将它们映射到普瑞赛斯自己的分层贴图。完整步态周期为 1.20 秒。行走时根据支撑脚的位移推进角色。换向沿用艾雅法拉漫步版的动作交接方式：先用约 0.30 秒收步，站稳后在同一位置翻向，然后待机。

彩蛋按播放时间独立抽取。电脑预览的第一次触发在 9 至 32 秒之间，此后每次退场到下次出现间隔 35 至 90 秒。小人身上闪过 4 帧紫灰竖纹，随即消失，空甲板停留 0.75 秒。紫灰色的细竖纹突然铺满屏幕，夹着横向错位的窄带，随后约半秒内逐渐变暗。普瑞赛斯的双眼从暗处显现，紧接着整张近脸占满屏幕。彩蛋共 2.40 秒，结束时恢复触发瞬间的姿势。

定格取自 DDF000 上传的[《我不准你忘记我》53.30 秒](https://www.bilibili.com/video/BV1j5HozdENk/?t=53.3)。[小屏裁图](closeup-bv1j5hozdenk.png)按参考截图对齐双眼，保留完整画面高度，让两侧散发、高领和胸前交叉的发束都进入方屏。干扰纹理参考同一视频约 44 秒的画面，按小屏分辨率生成。

## 模型文件

当前板上版把慢走、停步看镜头和箱边打盹放进同一套随机动作。她从左侧走到箱边约需 2 秒，回程经过箱子后在甲板尽头收住脚步、原地换向，走回左端再换向。完整回程共 220 个播放帧。[外闪解码的 5.5 秒回程](settled-turn-40fps.webm)。两处停靠点都可以看向镜头，眼睛先动，头稍稍跟上。打盹时会在半闭处停一下，睡醒时先睁开一条缝，再抬头。[三档眼形对照](eyelid-study.png) · [打盹和醒来 40 FPS 原速片段](nap-wake-40fps.webm)

[外闪包](patrol.bin)搭配[普瑞赛斯专用播放器](../../../firmware/images/priestess-patrol-128mhz.hex)使用。板上每轮打乱对视、读终端、点头、坐下晃腿和坐着打盹五种互动，每种出现一次。两轮交界会避开刚播过的互动。中间穿插一至两段走动或待机，需要箱子时她会先走到箱边。[解码预览](board-preview.webm)沿一条覆盖全部动作的路线播放。

板上第一次彩蛋在启动后随机等待 120–240 秒，之后从每次彩蛋结束重新计时。到期时会让当前动作播完，如果人还在箱边，会先走回左侧再触发。要重新编译专用固件，在仓库根目录运行 `python tools/prepare_priestess_project.py`，用 Keil 打开生成的 `firmware/Priestess.uvprojx` 构建。

[电视雪花突脸原速片段](glitch-preview.webm)直接从外闪包解码，包含触发前后的桌宠动作。[新旧彩蛋并排对比](egg-comparison.webm)从彩蛋触发时同步播放。左侧的小人直接消失，右侧的小人先闪过一次竖纹。

[打包校验](patrol.json)覆盖 1,850 帧。外闪素材共 7,312,857 字节，载荷 CRC32 为 `361EFF4B`。[实板记录](device-test.json)覆盖 120.047 秒、4,785 帧，含 5 次完整回程、2 次普通坐下起身和 3 次打盹后起身。平均 39.86 FPS，零超时、零播放错误。启动以来最慢一帧读取与绘制耗时 11.086 ms，每帧预算为 25 ms。复现需要在下列依赖之外安装 `lz4==4.4.5`，再运行 `python tools/bake_priestess_patrol.py path/to/spine-canvas.js`。

- `rig.json`、`rig.atlas`、`rig.png` 是一套 Spine 3.8 JSON 模型，包含基建风格的基础动作及已经采样的过渡。渲染时，下颌贴在高领上沿，后发在衣领后面，脸和前发盖住领边。终端投影、闭眼和正脸特写也在预览渲染器中完成。
- `priestess-layers.psd` 是供 Live2D Cubism 后续建模的分层原画，含头部、披肩上身的正侧两种视图及两条腿。当前播放采用 Spine。
- `parts.png` 是 Q 版改绘的部件原画，`review.json` 记录视频解码结果和站立脚鞋底测量值。

## 复现

在仓库根目录运行。需要 Node.js、Python、NumPy、Pillow、SciPy、带 VP9 编码的 OpenCV，以及 [Spine 3.8 的 Canvas 运行时](https://github.com/EsotericSoftware/spine-runtimes/blob/3.8/spine-ts/build/spine-canvas.js)。前两条命令从随仓库附带的艾雅法拉基建骨骼重新生成模型，后两条从模型生成预览。

```powershell
New-Item -ItemType Directory -Force firmware/output | Out-Null
node tools/sample_base_locomotion.cjs path/to/spine-canvas.js firmware/output/base-motion.json
python tools/build_priestess_base.py firmware/output/base-motion.json
node tools/sample_priestess_patrol.cjs path/to/spine-canvas.js firmware/output/priestess-poses.json 1735
python tools/render_priestess_base.py firmware/output/priestess-poses.json --nap-preview
```

省略 `1735` 可重新抽取种子，改变走动距离、坐下后是否打盹及彩蛋出现时刻。`--nap-preview` 单独导出第一次打盹前后的画面，生成随机短片时可省略这个参数。电脑预览用于模型与原速动作审核，板上行为由专用固件调度。
