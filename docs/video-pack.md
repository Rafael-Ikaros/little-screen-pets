# EYJADLT1 v4 视频包

v4 用于 GD32 240 × 240 屏幕的线性视频循环。视频工具输出一个 BIN，从 16 MiB NOR 的 0x00010000 写入，可用容量为 16,711,680 字节。多字节字段均为小端。

上电时，播放器先校验整个 v4 载荷的 CRC32，再绘制首帧并点亮背光。视频包越大，这段黑屏等待时间越长。

## 二进制布局

| 部分 | 布局 |
| --- | --- |
| 包头 | 64 字节，沿用 v3 的 `<8s14I`。依次为魔数 `EYJADLT1`、版本 4、宽、高、整数 fps（1–60）、批次行数 6、clip 数（1–18）、初始调色板有效色数（1–256）、调色板偏移 64、clip 目录偏移 576、包长、从字节 64 开始的 CRC32、flags、两个保留字段 0。flags 的 bit 0 表示无缝循环，其余 bit 为 0。 |
| 初始调色板 | 256 个小端 RGB565 值，共 512 字节。 |
| Clip 目录 | 每条 `<4I`，从 0 起的 clip ID、帧数（至少 2）、帧表偏移、`duration_us`。每个 clip 的首帧是关键帧。 |
| 帧表 | 每条 `<2I`，包内绝对数据偏移和 `length_flags`。bit 31 是关键帧，bit 30 是调色板更新，bit 29 是压缩关键帧。低 29 位是包含调色板前缀的完整数据长度。bit 30 和 bit 29 必须与 bit 31 一起使用。 |
| 关键帧 | 带 bit 30 时先存 512 字节的完整 RGB565 调色板。原样关键帧接着存 57,600 个行优先的 8 位索引。压缩关键帧接着存 40 个 uint16 长度项和对应批次。 |
| 差分和保持帧 | 差分沿用 v3 的 40 项长度表及每行 run-count、`(x, length, indices)` RLE。无数据的帧保持显示，编码器写偏移 0。 |

长度表的 bit 15 标记 LZ4，低 15 位为该批次实际存储的字节数。批次数据从 80 字节表尾开始依次累加，表项不是偏移。压缩关键帧的每个批次均非空，原样或解码后恰好为 1,440 字节。差分的 0 长度表示跳过该批次，解码上限为 1,620 字节。

## 帧时序和循环

每条记录占一个时隙，含首帧、保持帧以及重复的首尾图。播放按 fps 计时，不能因 clip 结束或回环重置时钟余数。duration_us 为 floor(frames × 1,000,000 / fps)，计算值超出 uint32 时写 0 并由帧数和 fps 推导。

普通回环恢复初始调色板并重绘首帧。无缝回环要求整个包最后一帧显示与首帧一致，且首尾完整调色板相同。播放器跳过首帧重绘，但保留该时隙。编码器在源首尾图完全相同时恢复首帧调色板，首尾不同则保留原片并在报告注明采用普通循环。

## 主机工具

下面三条命令分别编码 PNG 序列、截取 GIF 并生成报告、解码已有的 BIN。

    python tools/build_video_pack.py frames video.bin --fps 15 --palette-mode adaptive
    python tools/build_video_pack.py clip.gif -o video.bin --start 0.2 --end 2.5 --report video.json
    python tools/build_video_pack.py video.bin --verify --decode-dir decoded

PNG 目录和 ZIP 按文件名数字顺序读取，一图一个时隙，默认完整保留。GIF、WebP 和 APNG 按 Pillow 提供的每帧时长处理。容器视频使用系统 FFmpeg 和 ffprobe，或者 OpenCV。带时戳的源在半开区间 [start, end) 内按目标 fps 采样，每个时隙取该时刻正在显示的图，末图若落在采样点之间，编码器会在保留原有时隙的基础上为它追加一个时隙，并在报告中注明。

Python 接口 `decode_video_pack(path)` 返回 fps、frame_count 和单次迭代的 frames，每项为 240 × 240 × 3 uint8 RGB 数组。读取时检查头部与载荷 CRC，遍历时检查帧内容及无缝端点。`verify_video_pack(path)` 会遍历整个包。`build_video_pack(..., progress=callback)` 在解码、场景和调色板分析、编码及复核时用单个字符串通知进度。回调抛出异常时会中断编译并清理临时文件。

报告字段 bytes、fps、frames 分别为包长、实际帧率和帧数，over_budget_frames 为超预算帧数，warnings 记录回退或超预算的提示。crc32 是整包 CRC，crc32_payload 是包头中的载荷 CRC，两者均为 8 位十六进制字符串。rmse 将解码结果与裁切、缩放、合成背景后的目标时间轴 RGB888 逐像素比较，包含 RGB565 量化与可选差分阈值的影响。max_wire_us 和 over_budget_positions 是 32 MHz LCD SPI 上的 RGB565 像素加写窗命令的传输估计。CPU 解压、NOR 读取、DMA 与面板实测耗时需另外测量。
