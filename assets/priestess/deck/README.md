# 普瑞赛斯 · 罗德岛甲板

240 × 240 半身桌宠。表情采用主线 15-17「她」中普瑞赛斯的十张剧情差分。呼吸、轻微侧头、眨眼时序和甲板上的微光为桌宠自制。播放器在平静和微笑两种表情间随机切换，间或闭眼、倾听或凝视。

[原速预览](preview.webm)为 18.8 秒、40 FPS，从[外闪资源包](priestess.bin)解码后录制。资源使用 v3 动作格式，适配仓库的 [patrol-128mhz.hex](../../../firmware/images/patrol-128mhz.hex)。[打包记录](priestess.json)包括 1,824 帧的重建校验；板上帧率待实测。

在仓库根目录运行 `python tools/build_priestess.py` 可以从随附的裁切图重新生成资源包、首帧和预览。需要 NumPy 和支持 VP9 输出的 OpenCV。

## 素材来源

角色身份与场景对应关系取自[游戏剧情脚本](https://github.com/fexli/ArknightsResource/blob/main/gamedata/story/obt/main/level_main_15-15_beg.txt)。表情取自 `avg_npc_1718_1` 的 1–10 号差分，背景为 `60_g14_rhodesdeck_glow`。原作美术归《明日方舟》相应权利人所有。[角色差分目录](https://github.com/akgcc/arkdata/tree/ffada4a6d9a330333fed4a463915bf975995c5d6/assets/avg/characters) · [甲板背景](https://github.com/akgcc/arkdata/blob/ffada4a6d9a330333fed4a463915bf975995c5d6/assets/torappu/dynamicassets/avg/backgrounds/60_g14_rhodesdeck_glow.png)
