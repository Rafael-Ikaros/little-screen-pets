"""Stream RGB frames as independent VP8 keyframes in a seekable WebM."""

from io import BytesIO
import struct

from PIL import Image

_SEGMENT = 0x18538067
_INFO = 0x1549A966
_TRACKS = 0x1654AE6B
_CLUSTER = 0x1F43B675
_CUES = 0x1C53BB6B
_NANOSECONDS_PER_SECOND = 1_000_000_000
_MAX_BLOCK_OFFSET = 32_767


def _uint_bytes(value, width=0):
    return value.to_bytes(width or max(1, (value.bit_length() + 7) // 8), "big")


def _size(value, width=0):
    # A VINT with all payload bits set is reserved for unknown sizes.
    width = width or max(1, ((value + 1).bit_length() + 6) // 7)
    return (value | (1 << (7 * width))).to_bytes(width, "big")


def _element(element_id, payload):
    return _uint_bytes(element_id) + _size(len(payload)) + payload


def _uint(element_id, value, width=0):
    return _element(element_id, _uint_bytes(value, width))


def _start_master(stream, element_id):
    stream.write(_uint_bytes(element_id))
    size_position = stream.tell()
    stream.write(_size(0, width=8))
    return size_position


def _finish_master(stream, size_position):
    end = stream.tell()
    stream.seek(size_position)
    stream.write(_size(end - size_position - 8, width=8))
    stream.seek(end)


def _seek_head(info, tracks, cues):
    return _element(0x114D9B74, b"".join(
        _element(0x4DBB, _element(0x53AB, _uint_bytes(element_id)) + _uint(0x53AC, offset, width=8))
        for element_id, offset in ((_INFO, info), (_TRACKS, tracks), (_CUES, cues))
    ))


def _segment_info(timestamp_scale, duration):
    return _element(_INFO,
                    _uint(0x2AD7B1, timestamp_scale)
                    + _element(0x4489, struct.pack(">d", duration))
                    + _element(0x4D80, b"Little Screen Pets")
                    + _element(0x5741, b"Little Screen Pets"))


def _video_track(width, height, duration_ns):
    return _element(_TRACKS, _element(0xAE,
                    _uint(0xD7, 1)  # TrackNumber
                    + _uint(0x73C5, 1)  # TrackUID
                    + _uint(0x83, 1)  # TrackType (video)
                    + _uint(0x9C, 0)  # FlagLacing
                    + _uint(0x23E383, duration_ns)  # DefaultDuration in ns
                    + _element(0x86, b"V_VP8")
                    + _element(0xE0, _uint(0xB0, width) + _uint(0xBA, height))))


def _cue(timestamp, cluster_offset):
    positions = _uint(0xF7, 1) + _uint(0xF1, cluster_offset)
    return _element(0xBB, _uint(0xB3, timestamp) + _element(0xB7, positions))


def _vp8_payload(rgb, size):
    image = Image.fromarray(rgb)
    if image.mode != "RGB" or image.size != size:
        raise ValueError("WebM 预览帧的尺寸或 RGB 格式不正确")
    with BytesIO() as buffer:
        image.save(buffer, format="WEBP", lossless=False, quality=90, method=3)
        webp = buffer.getvalue()
    if webp[:4] != b"RIFF" or webp[8:12] != b"WEBP":
        raise ValueError("Pillow 没有生成有效的 WebP 帧")
    offset = 12
    while offset + 8 <= len(webp):
        chunk_id, length = struct.unpack_from("<4sI", webp, offset)
        start = offset + 8
        end = start + length
        if end > len(webp):
            break
        if chunk_id == b"VP8 ":
            return webp[start:end]
        offset = end + (length & 1)  # RIFF chunks are padded to an even length.
    raise ValueError("WebP 帧缺少完整的 VP8 数据")


def write_vp8_webm(stream, frames, size, fps=40):
    """Write to a seekable binary stream, keeping only one frame and the cue index in memory."""
    if type(fps) is not int or not 1 <= fps <= 60:
        raise ValueError("WebM 预览帧率必须是 1 到 60 之间的整数")

    # Keep the legacy 40 FPS timebase. Other rates use microsecond ticks to keep
    # fractional frame intervals precise even when a clip runs for several minutes.
    timestamp_scale = 1_000_000 if fps == 40 else 1_000
    ticks_per_second = _NANOSECONDS_PER_SECOND // timestamp_scale
    frame_duration_ns = (_NANOSECONDS_PER_SECOND + fps // 2) // fps
    stream.write(_element(0x1A45DFA3,
                          _uint(0x4286, 1) + _uint(0x42F7, 1)
                          + _uint(0x42F2, 4) + _uint(0x42F3, 8)
                          + _element(0x4282, b"webm")
                          + _uint(0x4287, 2) + _uint(0x4285, 2)))
    segment_size = _start_master(stream, _SEGMENT)
    segment_start = stream.tell()
    stream.write(_seek_head(0, 0, 0))
    info_position = stream.tell()
    stream.write(_segment_info(timestamp_scale, 0))
    tracks_position = stream.tell()
    stream.write(_video_track(*size, frame_duration_ns))

    cues = []
    cluster_size = None
    cluster_timestamp = 0
    count = 0
    for count, rgb in enumerate(frames, 1):
        # Round the absolute timestamp so there is no cumulative rounding error.
        timestamp = ((count - 1) * ticks_per_second + fps // 2) // fps
        offset = timestamp - cluster_timestamp
        if cluster_size is None or offset >= ticks_per_second or offset > _MAX_BLOCK_OFFSET:
            if cluster_size is not None:
                _finish_master(stream, cluster_size)
            cues.append(_cue(timestamp, stream.tell() - segment_start))
            cluster_size = _start_master(stream, _CLUSTER)
            cluster_timestamp = timestamp
            stream.write(_uint(0xE7, timestamp))
            offset = 0
        # SimpleBlock: track 1, signed timestamp relative to the cluster, keyframe flag.
        block_header = struct.pack(">BhB", 0x81, offset, 0x80)
        stream.write(_element(0xA3, block_header + _vp8_payload(rgb, size)))
    if cluster_size is None:
        raise ValueError("WebM 预览没有可编码的帧")

    _finish_master(stream, cluster_size)
    cues_position = stream.tell()
    stream.write(_element(_CUES, b"".join(cues)))
    _finish_master(stream, segment_size)
    end = stream.tell()
    # Fixed-width seek offsets and the double Duration let us fill these in place.
    stream.seek(segment_start)
    stream.write(_seek_head(info_position - segment_start, tracks_position - segment_start,
                            cues_position - segment_start))
    stream.write(_segment_info(timestamp_scale, count * ticks_per_second / fps))
    stream.seek(end)
