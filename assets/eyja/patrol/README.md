# 纯烬艾雅法拉 · 基建漫步与随机施法

站姿按 180 px 定标。她会在两个站位之间慢走，到达端点时收步，站稳片刻再换向。待机时偶尔抬眼、侧耳或招手，坐下后会晃腿、打盹，再睁眼起身。板子自行选择下一段动作。收杖后有 14–24 秒的随机冷却，当前动作结束后再施法。部分技能只存一个朝向，抽中时会先走到对应站位。拿杖和收杖各有 24 帧过渡。

[原速预览](preview.webm)记录一次编排示例。[外闪包](patrol.bin)含 1,932 个经过逐帧重建校验的帧记录，大小为 16,607,350 字节。[打包明细](patrol.json)

## 重新导出

准备 Node.js、Python 和 Spine 3.8 的浏览器版运行时，随后在仓库根目录运行下列命令。原始 RGB 帧在 `firmware/output/patrol-frames`，输出覆盖本目录的 `patrol.bin` 和 `patrol.json`。

```powershell
python -m pip install numpy pillow opencv-python lz4==4.4.5
python tools/bake_eyja_patrol.py --runtime 路径/spine-canvas.js
python tools/build_patrol_pack.py --release
```

骨骼与纹理来自纯烬艾雅法拉的[基建素材](https://github.com/fexli/ArknightsResource/tree/main/spine/char_1016_agoat2/build_char_1016_agoat2/Spine)和[正面战斗素材](https://github.com/fexli/ArknightsResource/tree/main/spine/char_1016_agoat2/char_1016_agoat2)。导出使用 [Spine 3.8 Canvas 运行时](https://github.com/EsotericSoftware/spine-runtimes/blob/3.8/spine-ts/build/spine-canvas.js)。
