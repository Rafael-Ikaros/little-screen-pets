# 小屏桌宠工坊 · Windows 便携版

适用于 Windows 10 或 11 x64。完整解压 ZIP 至有写权限的目录，然后双击 `Start Studio.cmd`。运行环境随包附带，工作台在浏览器打开。关闭启动窗口会停止本地工坊。

内置演示可直接编辑和导出。也可导入自己的透明 PNG 序列 ZIP，含 `idle/`、`walk/`，可选 `gesture/`。每个动作内按编号排序，建议所有帧使用相同画布和原点。可替换背景，调整源帧率、步速、站位和转身停留。

桌宠模式导出 `pet.bin`，外闪预览以 240 × 240、40 FPS 播放。选择「纯视频循环」可以导入浏览器支持的 MP4、WebM，或 GIF 等动图和 PNG 序列 ZIP。选好片段、构图和帧率后导出 `video.bin`，在「外闪解码」查看包内画面和速度。视频模式默认 24 FPS，保存工程时会保留原始文件。

两种模式都可下载 JSON 校验报告和配套的 `patrol-128mhz.hex`。已保存工程在 `studio-projects/`，生成的预览和外闪包在 `firmware/output/studio/`。

[烧录步骤与配对说明](https://github.com/Rafael-Ikaros/little-screen-pets#烧录)适用于需要上板的用户。包内附写入脚本和 RAM 服务文件，实际写入时需另行准备 pyOCD 和调试器。

便携版使用自制演示素材。PNG 序列可由用户自行导入。运行时依赖的开源许可随组件附带。
