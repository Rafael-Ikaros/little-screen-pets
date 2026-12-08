# 《Bad Apple!!》 · v4 纯视频样例

完整《Bad Apple!!》黑白影绘 PV（あにら，`sm8628149`），无音频。源片为 480 × 360、219.1 秒，按 `contain` 适配裁成 240 × 180 居中，上下各留 30 px 黑色边框，以 **24 FPS** 采样编码为顺序循环的 `EYJADLT1 v4` 外闪包。

- [外闪解码预览](preview.webm)：由最终 `video.bin` 逐帧解码生成（VP8 WebM，24 FPS，5,259 帧，219.125 秒，无音频）。
- [v4 视频包](video.bin)：`6,843,182` 字节（占 16 MiB 外置 NOR 素材区 40.9%），含 1,699 个 LZ4 压缩关键帧、3,414 个差分帧和 146 个保持帧。Payload CRC32 为 `0xB78771B9`，整包 CRC32 为 `0xF40F6601`。
- [打包明细与校验](video.json) · [实板四圈遥测记录](device-test.json)

## 实板表现

配合通用 v1–v4 固件 [patrol-128mhz.hex](../../firmware/images/patrol-128mhz.hex) 在 GD32E230C8（128 MHz、32 MHz LCD SPI1、GD25Q128E）上连续运行四圈稳态测试结果如下：

- 连续采样 **880.84 秒**共 **21,064 帧**，跨越 4 次 `5258 -> 0` 首尾回环，墙钟平均 **23.91 FPS**（相对 24.00 FPS 偏差约 -0.36%，位于片内 IRC8M RC 振荡器容差内）。
- 累计 **`deadline_misses = 0`**、**`errors = 0`**、**`status = 0`**；绘制耗时峰值 `30.52 ms`（低于 24 FPS 帧预算 `41.67 ms`），实屏目视流畅。
- 发出软件复位（`SYSRESETREQ`）后，含片上对 `6.84 MiB` 载荷的开机 CRC32 校验，至首帧绘制就绪约 **5.45 秒**。

## 烧录使用

在仓库根目录连接 DAP-Link（外部 5 V 供电，仅接 GND / SWDIO / SWCLK），将 `assets/bad-apple/video.bin` 写入外置 NOR 的 `0x00010000`，再向 GD32 片内写入通用播放器 [patrol-128mhz.hex](../../firmware/images/patrol-128mhz.hex)：

```powershell
$tool = @("tools/nor_flash_tool.py", "--service", "tools/nor_flash_fast.bin")
python @tool info
python @tool backup nor-backup.bin --verify
python @tool write assets/bad-apple/video.bin --address 0x10000 --backup nor-backup.bin --confirm-write --verify crc32
```

片内固件烧录完成后复位，之后单独接 5 V 即可自动循环播放。

## 归属

原曲与设定出自《东方Project》（ZUN / 上海爱丽丝幻乐团），经典黑白影绘 PV 制作者为 あにら（Anira，原发布 `sm8628149`）。此样例仅作非商业硬件播放器演示与格式验证。
