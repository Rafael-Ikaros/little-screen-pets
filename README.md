# Little Screen Pets · 小屏桌宠

给 GD32E230 小板做的独立桌宠。接上 5 V，角色就会在 240 × 240 的小屏幕上活动。动画存在板载 SPI NOR，电脑只在制作和烧录时使用。

## Windows 便携工坊

从 [GitHub Releases](https://github.com/Rafael-Ikaros/little-screen-pets/releases) 下载 Windows x64 ZIP，完整解压后双击 `Start Studio.cmd`。运行环境随包附带，可在浏览器里使用以下两种模式（不包含私有角色素材）：

- **PNG 桌宠（v3）**：编辑内置自制奶油兔演示或导入自己的透明 PNG 序列，查看 40 FPS 解码预览并导出 `pet.bin`。需要本地角色素材的开发工作流见 [工坊说明](studio/README.md)。
- **纯视频循环（v4）**：导入浏览器支持的 MP4 / WebM / MOV 或 GIF / APNG / 动态 WebP / PNG 序列 ZIP，按 1–60 FPS 裁切抽帧、调整调色板与循环方式，预览并导出 `video.bin`。[导入与导出方法](studio/README.md#纯视频循环) · [v4 二进制格式](docs/video-pack.md)

随包附带通用 v1–v4 播放器固件 [patrol-128mhz.hex](firmware/images/patrol-128mhz.hex)，上电后按外闪包头自动切换桌宠动作或纯视频顺序循环。

| 角色 / 模式 | 上电后会做什么 | 原速预览 | 下载素材 |
| --- | --- | --- | --- |
| 纯烬艾雅法拉 | 在两个站位间走走停停，偶尔互动、坐卧或拿出法杖，随机施放三种技能 | [漫步与施法](assets/eyja/patrol/preview.webm) | [漫步与随机施法包](assets/eyja/patrol/patrol.bin) |
| 伊卡洛斯 | 从 18 段动作中选择，包含轻悬浮和小幅舒展羽翼 | [随机动作](assets/ikaros/quiet-wings/random-demo.webm) · [动作总览](assets/ikaros/quiet-wings/all-18.png) | [小幅羽翼包](assets/ikaros/quiet-wings/ikaros-40-delta.bin) |
| 普瑞赛斯 | 在甲板上走动，对视、读终端、点头、坐下和打盹随机轮换，偶尔出现突脸彩蛋 | [素材包解码预览](assets/priestess/base-style/board-preview.webm) | [全身漫步包](assets/priestess/base-style/patrol.bin) |
| Bad Apple!!（纯视频 v4） | 24 FPS 连续顺序播放完整 219 秒黑白影绘（240 × 180 居中无音频） | [外闪解码预览](assets/bad-apple/preview.webm) | [v4 视频包](assets/bad-apple/video.bin) |

## 实板表现

板型为 GD32E230C8、ST7789 SPI 屏、16 MiB GD25Q128E。三个桌宠版本均使用 **128 MHz 超频配置**，目标 40 FPS；纯视频循环同样在 128 MHz 下按包内帧率（1–60 FPS）播放。以下是开发板上的实测记录，包含定时保持帧。

| 角色 / 模式 | 实测结果 |
| --- | --- |
| 纯烬艾雅法拉 | 连续 150 秒完成 5,999 帧，平均 39.99 FPS。慢走、两端换向及三种施法均零超时，最慢帧 16.675 ms。[完整记录](assets/eyja/patrol/device-test.json) |
| 普瑞赛斯 | 连续 120.047 秒完成 4,785 帧，平均 39.86 FPS。覆盖两端各 5 次掉头、5 次坐下起身，零超时、零播放错误。最慢一帧读数和绘制耗时 11.086 ms。[完整记录](assets/priestess/base-style/device-test.json) |
| 伊卡洛斯 | 约 65 秒覆盖全部 18 个动作，帧率中位数 40.00 FPS。最慢帧 25.193 ms，4 次超过 25 ms，零播放错误。[完整记录](assets/ikaros/quiet-wings/device-test.json) |
| 纯视频循环（v4 · Bad Apple!!） | 目标 24 FPS（5,259 帧，6.84 MiB）。实板连续运行 880.84 秒共 21,064 帧，跨越 4 次首尾回环，墙钟平均 23.91 FPS，零超时、零错误，峰值绘制耗时 30.52 ms；软件复位含整包 CRC32 校验至首帧约 5.45 秒。[完整记录](assets/bad-apple/device-test.json) |

## 烧录

每个项目需要两份文件。将所选角色或视频的 **BIN 写入外置 NOR 的 `0x00010000`**，再把对应 **HEX 写入 GD32 片内 Flash**。切换素材会覆盖当前外闪数据。其中 `patrol-128mhz.hex` 现为通用 v1–v4 播放器。

| 外闪素材 | 配套片内程序 |
| --- | --- |
| 纯烬艾雅法拉 | [patrol-128mhz.hex](firmware/images/patrol-128mhz.hex) |
| 纯视频循环（`video.bin`） | [patrol-128mhz.hex](firmware/images/patrol-128mhz.hex) |
| 普瑞赛斯（全身漫步） | [priestess-patrol-128mhz.hex](firmware/images/priestess-patrol-128mhz.hex) |
| 伊卡洛斯 | [player-v2-128mhz.hex](firmware/images/player-v2-128mhz.hex) |

使用 DAP-Link 时，由外部 5 V 给板子供电，调试器连接 GND、SWDIO、SWCLK，调试器的 3.3 V 供电线悬空。以下示例在仓库根目录运行，使用 Python、pyOCD 和随仓库提供的 RAM 写入程序。先读取芯片信息并确认 JEDEC ID 为 `C84018`。

```powershell
python -m pip install pyocd
$tool = @("tools/nor_flash_tool.py", "--service", "tools/nor_flash_fast.bin")
python @tool info
python @tool backup nor-backup.bin --verify
python @tool write assets/eyja/patrol/patrol.bin --address 0x10000 --backup nor-backup.bin --confirm-write --verify crc32
```

伊卡洛斯使用同一条写入命令，将输入文件换成 `assets/ikaros/quiet-wings/ikaros-40-delta.bin`。外闪校验完成后，用支持 GD32E230C8 的 SWD 下载工具写入对应 HEX 并复位。之后单独接 5 V 即可播放。

## 工程与素材制作

- [firmware](firmware/) 包含播放器源码、Keil 工程和发布镜像。打开 [LittleScreenPets.uvprojx](firmware/LittleScreenPets.uvprojx) 的 `GD32E23x` 目标即可编译。已用 Keil MDK、Arm Compiler 6.24、GD32E23x DFP 1.0.2 和 ARM CMSIS 6.3.0 复现发布 HEX。工程的 RTE 元数据声明 CMSIS 5.8.0，本次构建的编译器包含路径解析到 CMSIS 6.3.0。
- [assets/eyja/patrol](assets/eyja/patrol/) 包含漫步与随机施法版的骨骼、纹理、背景、预览和外闪包。[动作与重新打包说明](assets/eyja/patrol/README.md)
- [assets/ikaros/quiet-wings](assets/ikaros/quiet-wings/) 包含伊卡洛斯最终版的外闪包、预览和实测记录。
- [assets/bad-apple](assets/bad-apple/) 包含《Bad Apple!!》v4 视频包、从 BIN 解码的 24 FPS 预览、打包明细和实板四圈遥测记录。[说明与烧录](assets/bad-apple/README.md)
- [tools](tools/) 包含外闪读写、艾雅法拉素材导出、差分打包和测速工具。

## 鸣谢

小板工程源于 [GD32E230-LaoWang](https://github.com/Rafael-ban/GD32E230-LaoWang)，感谢 MXL8876 提供的原理图与底层实现。CMSIS 与 GD32 库保留各自的版权声明。纯烬艾雅法拉出自《明日方舟》，伊卡洛斯出自《天降之物》，《Bad Apple!!》出自《东方Project》（黑白影绘 PV 为 あにら `sm8628149`）。这是爱好者制作的非官方桌宠与播放示例，角色和原作美术归各自权利人所有。
