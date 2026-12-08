"""Focused v4 host codec and input tests."""

import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile
import zlib

import numpy as np
from PIL import Image, features

from tools import build_video_pack as video


ROOT = Path(__file__).resolve().parents[2]
RED = (255, 0, 0)
BLUE = (0, 0, 255)
GREEN = (0, 255, 0)


def solid(rgb):
    return np.broadcast_to(np.array(rgb, dtype=np.uint8), (video.SIDE, video.SIDE, 3)).copy()


def frame_entry(data, index):
    _, _, table, _ = struct.unpack_from("<4I", data, video.CLIP_OFFSET)
    return struct.unpack_from("<2I", data, table + 8 * index)


def fix_crc(data):
    struct.pack_into("<I", data, 48, zlib.crc32(data[64:]))
    return data


class VideoPackTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.output = self.root / "video.bin"

    def test_browser_png_order_fps_and_discrete_tail(self):
        directory = self.root / "frames"
        directory.mkdir()
        for index, rgb in ((12, BLUE), (2, RED), (10, GREEN)):
            Image.new("RGB", (240, 240), rgb).save(directory / f"{index:08d}.png")

        report = video.build_video_pack(directory, self.output, fps=15, seamless=True)
        result = video.decode_video_pack(self.output)
        self.assertEqual((result.fps, result.frame_count), (15, 3))
        self.assertEqual(report["duration_us"], 200_000)
        self.assertEqual(report["source_timing"]["sampling"], "one_frame_per_image")
        self.assertFalse(report["seamless"])
        self.assertIn("complete sequence", report["warnings"][0])
        for rgb, expected in zip(result.frames, (RED, GREEN, BLUE), strict=True):
            np.testing.assert_array_equal(rgb, solid(expected))

    def test_adaptive_palette_improves_comparable_rgb_error_and_restores_loop_palette(self):
        rng = np.random.default_rng(24)
        indices = rng.integers(0, 256, (240, 240), dtype=np.uint8)
        values = np.arange(256).reshape(16, 16)
        low = ((values % 16) << 5) | (values // 16)
        high = (31 << 11) | low
        first = video.v3.expanded_rgb(low.ravel()[indices]).astype(np.uint8)
        second = solid((0, 65, 66))
        third = video.v3.expanded_rgb(high.ravel()[indices]).astype(np.uint8)
        frames = [first, second, third, first]

        global_report = video.build_video_pack(iter(frames), self.output, palette_mode="global", fps=24)
        adaptive = video.build_video_pack(iter(frames), self.output, fps=24, seamless=True)
        self.assertGreater(global_report["rmse"], adaptive["rmse"])
        self.assertEqual(adaptive["scene_start_frames"], [0, 2, 3])
        self.assertTrue(adaptive["seamless"])
        self.assertEqual(adaptive["frames"], 4)
        self.assertEqual(adaptive["loop"], "seamless_hold_first_slot")
        data = self.output.read_bytes()
        offset0, flags0 = frame_entry(data, 0)
        offset3, flags3 = frame_entry(data, 3)
        self.assertTrue(flags0 & video.PALETTE and flags3 & video.PALETTE)
        self.assertEqual(data[offset0:offset0 + 512], data[offset3:offset3 + 512])
        decoded = list(video.decode_video_pack(self.output).frames)
        np.testing.assert_array_equal(decoded[0], decoded[-1])
        error = np.stack(decoded).astype(np.int32) - np.stack(frames)
        self.assertAlmostEqual(adaptive["rmse"], np.sqrt(np.square(error).mean()))
        self.assertTrue(video.verify_video_pack(self.output)["seamless"])

    def test_native_duration_and_long_discrete_sequence(self):
        rgb = solid(RED)
        count = 1200
        report = video.build_video_pack((rgb for _ in range(count)), self.output, fps=24)
        self.assertEqual(report["duration_us"], 50_000_000)
        self.assertEqual(report["frame_types"]["compressed_key"], 1)
        self.assertEqual(report["frame_types"]["hold"], count - 1)
        self.assertEqual(report["rmse"], 0)
        self.assertEqual(video.verify_video_pack(self.output)["frame_count"], count)

        # Construct a compact >71-minute fixture using the real encoded key.
        long_count = 4296
        original = self.output.read_bytes()
        offset, flags = frame_entry(original, 0)
        payload = original[offset:offset + (flags & ~video.FRAME_FLAGS)]
        table = video.CLIP_OFFSET + 16
        start = table + 8 * long_count
        data = bytearray(original[:table]) + bytearray(8 * long_count) + payload
        struct.pack_into("<I", data, 20, 1)
        struct.pack_into("<I", data, 44, len(data))
        struct.pack_into("<4I", data, video.CLIP_OFFSET, 0, long_count, table, 0)
        struct.pack_into("<2I", data, table, start, flags)
        self.output.write_bytes(fix_crc(data))
        self.assertEqual(video._duration_field(long_count, 1), 0)
        self.assertEqual(video.verify_video_pack(self.output)["duration_us"], 4_296_000_000)
        struct.pack_into("<I", data, video.CLIP_OFFSET + 12, 1)
        self.output.write_bytes(fix_crc(data))
        with self.assertRaisesRegex(ValueError, "clip directory"):
            video.verify_video_pack(self.output)

    def test_threshold_and_spi_budget(self):
        first = solid((0, 0, 0))
        second = first.copy()
        second[0, 0, 1] = 4
        third = second.copy()
        third[0, 0, 1] = 8
        background = [first, second, third]
        baseline = video.build_video_pack(iter(background), self.output, fps=30)
        denoised = video.build_video_pack(iter(background), self.output, fps=30, delta_threshold=4)
        self.assertEqual(baseline["frame_types"]["delta"], 2)
        self.assertEqual(denoised["frame_types"]["delta"], 1)
        self.assertEqual(denoised["frame_types"]["hold"], 1)
        self.assertEqual(baseline["rmse"], 0)
        self.assertGreater(denoised["rmse"], 0)
        result = list(video.decode_video_pack(self.output).frames)
        self.assertEqual([int(frame[0, 0, 1]) for frame in result], [0, 0, 8])
        for fps in (1, 15, 24, 25, 30, 40, 60):
            with self.subTest(fps=fps):
                report = video.build_video_pack(iter([first, first]), self.output, fps=fps)
                self.assertEqual(report["max_wire_us"], 28_802.75)
                self.assertEqual(report["over_budget_frames"], int(fps > 30))
                self.assertEqual([p["frame"] for p in report["over_budget_positions"]],
                                 [0] if fps > 30 else [])
                self.assertEqual(video.decode_video_pack(self.output).fps, fps)

    def test_raw_key_and_capacity_failure_leave_existing_output(self):
        rng = np.random.default_rng(1)
        arr = video.v3.expanded_rgb(rng.integers(0, 256, (240, 240), dtype=np.uint16)).astype(np.uint8)
        report = video.build_video_pack(iter([arr, arr]), self.output)
        self.assertEqual(report["frame_types"]["raw_key"], 1)
        original = self.output.read_bytes()
        with patch.object(video, "LIMIT", 2048):
            with self.assertRaisesRegex(video.VideoCapacityError, "capacity .*frame 0 .*lower FPS"):
                video.build_video_pack(iter([arr, arr]), self.output)
        self.assertEqual(self.output.read_bytes(), original)

    def test_decoder_rejects_bad_crc_flags_offsets_and_loop_palette(self):
        source = iter([solid(RED), solid(BLUE), solid(RED)])
        video.build_video_pack(source, self.output, seamless=True)
        data = self.output.read_bytes()
        mutated = bytearray(data)
        mutated[-1] ^= 1
        self.output.write_bytes(mutated)
        with self.assertRaisesRegex(ValueError, "CRC32"):
            video.decode_video_pack(self.output)

        _, _, table, _ = struct.unpack_from("<4I", data, video.CLIP_OFFSET)
        for position, value, message in [
            (table + 8 + 4, video.PALETTE, "Expected a key"),
            (table + 8, 1, "out of bounds"),
        ]:
            mutated = bytearray(data)
            struct.pack_into("<I", mutated, position, value)
            self.output.write_bytes(fix_crc(mutated))
            with self.assertRaisesRegex(ValueError, message):
                video.verify_video_pack(self.output)

        mutated = bytearray(data)
        last, flags = frame_entry(data, 2)
        self.assertTrue(flags & video.PALETTE)
        payload = mutated[last:last + (flags & ~video.FRAME_FLAGS)]
        payload[510] ^= 1  # An unused palette entry still affects the seamless contract.
        struct.pack_into("<I", mutated, table + 16, len(mutated))
        mutated.extend(payload)
        struct.pack_into("<I", mutated, 44, len(mutated))
        self.output.write_bytes(fix_crc(mutated))
        with self.assertRaisesRegex(ValueError, "endpoints differ"):
            video.verify_video_pack(self.output)

    def test_multiclip_order_and_corrupt_compressed_batch(self):
        original = video.build_video_pack(iter([solid(RED), solid(BLUE)]), self.output)
        self.assertEqual(original["frame_types"]["compressed_key"], 2)
        data = self.output.read_bytes()
        first_payload = video.CLIP_OFFSET + 16 + 16
        table0, table1 = video.CLIP_OFFSET + 32, video.CLIP_OFFSET + 48
        data_start = table1 + 16
        compiled = bytearray(data[:video.CLIP_OFFSET]) + bytearray(64) + data[first_payload:]
        struct.pack_into("<I", compiled, 28, 2)
        struct.pack_into("<I", compiled, 44, len(compiled))
        struct.pack_into("<4I", compiled, video.CLIP_OFFSET, 1, 2, table1, 83_333)
        struct.pack_into("<4I", compiled, video.CLIP_OFFSET + 16, 0, 2, table0, 83_333)
        for index, table in enumerate((table0, table1)):
            offset, flags = frame_entry(data, index)
            struct.pack_into("<2I", compiled, table, offset - first_payload + data_start, flags)
        self.output.write_bytes(fix_crc(compiled))
        report = video.verify_video_pack(self.output)
        self.assertEqual((report["clip_count"], report["frames"]), (2, 4))
        self.assertEqual([tuple(rgb[0, 0]) for rgb in video.decode_video_pack(self.output).frames],
                         [RED, RED, BLUE, BLUE])

        first, _ = struct.unpack_from("<2I", compiled, table0)
        struct.pack_into("<H", compiled, first + video.PALETTE_BYTES, video.v3.COMPRESSED)
        self.output.write_bytes(fix_crc(compiled))
        with self.assertRaisesRegex(ValueError, "Invalid stored batch length"):
            video.verify_video_pack(self.output)

    def test_zip_sequence_and_fit_offsets(self):
        archive = self.root / "frames.zip"
        png = self.root / "one.png"
        Image.new("RGB", (240, 120), RED).save(png)
        with ZipFile(archive, "w") as output:
            output.write(png, "frames/10.png")
            output.write(png, "frames/2.png")
        report = video.build_video_pack(archive, self.output, fit="contain", background="#0000FF", dy=15)
        rgb = next(video.decode_video_pack(self.output).frames)
        self.assertEqual(report["frames"], 2)
        self.assertEqual(tuple(rgb[60, 120]), BLUE)
        self.assertEqual(tuple(rgb[80, 120]), RED)

    def test_timed_image_formats_and_tail_preservation(self):
        for name, fmt in (("timed.gif", "GIF"), ("timed.png", "PNG"), ("timed.webp", "WEBP")):
            if fmt == "WEBP" and not features.check("webp"):
                continue
            with self.subTest(format=fmt):
                path = self.root / name
                red, green, blue = (Image.new("RGB", (24, 24), color) for color in (RED, GREEN, BLUE))
                options = {"lossless": True} if fmt == "WEBP" else {}
                head, remainder = (red, [green, blue, red])
                if fmt == "PNG":
                    head, remainder = (red, [red, green, blue, red])
                    options["default_image"] = True
                head.save(path, format=fmt, save_all=True, append_images=remainder,
                          duration=[100, 50, 230, 20], **options)
                report = video.build_video_pack(path, self.output, fps=20)
                result = [tuple(rgb[0, 0]) for rgb in video.decode_video_pack(self.output).frames]
                self.assertEqual(result, [RED, RED, GREEN, BLUE, BLUE, BLUE, BLUE, BLUE, RED])
                self.assertEqual(report["source_timing"]["final_selected_frame_policy"], "preserved_in_extra_slot")
                self.assertEqual(report["frames"], 9)
                trimmed = video.build_video_pack(path, self.output, fps=20, start_sec=0.09, end_sec=0.18)
                result = [tuple(rgb[0, 0]) for rgb in video.decode_video_pack(self.output).frames]
                self.assertEqual(result, [RED, GREEN, BLUE])
                self.assertTrue(trimmed["source_timing"]["trimmed_at_end"])
                self.assertEqual(trimmed["source_timing"]["final_selected_frame_policy"],
                                 "preserved_in_extra_slot")

    def test_progress_cancellation_has_no_partial_output(self):
        class Cancelled(Exception):
            pass

        original = b"previous build"
        self.output.write_bytes(original)
        rgb = solid(RED)
        for message in ("Preparing output frame 33", "Analyzing scene at frame 33",
                        "Analyzing palette for frames 33", "Encoding frame 33", "Verifying frame 33"):
            with self.subTest(message=message):
                def cancel(progress):
                    if progress.startswith(message):
                        raise Cancelled

                with self.assertRaises(Cancelled):
                    video.build_video_pack((rgb for _ in range(40)), self.output, progress=cancel)
                self.assertEqual(self.output.read_bytes(), original)
                self.assertEqual(list(self.root.glob(".video-pack-*")), [])

    def test_cli_build_verify_and_decode(self):
        gif = self.root / "source.gif"
        Image.new("RGB", (16, 16), BLUE).save(
            gif, save_all=True, append_images=[Image.new("RGB", (16, 16), RED)], duration=100,
        )
        cli = [sys.executable, "-B", str(ROOT / "tools" / "build_video_pack.py")]
        report = json.loads(subprocess.check_output(
            cli + [str(gif), "-o", str(self.output), "--fps", "15"], text=True,
        ))
        decoded = self.root / "decoded"
        checked = json.loads(subprocess.check_output(
            cli + [str(self.output), "--verify", "--decode-dir", str(decoded)], text=True,
        ))
        self.assertEqual(checked["frames"], len(list(decoded.glob("*.png"))))
        self.assertEqual(report["crc32"], f"{zlib.crc32(self.output.read_bytes()):08X}")
        self.assertEqual(report["crc32_payload"], checked["crc32_payload"])


if __name__ == "__main__":
    unittest.main()
