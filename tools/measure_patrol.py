"""Read the running v3 player's counters over SWD and compare restart sequences."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import struct
import time

from elftools.elf.elffile import ELFFile
from pyocd.core.helpers import ConnectHelper
from pyocd.core.target import Target
from pyocd.probe.pydapaccess.dap_settings import DAPSettings


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "assets/eyja/patrol"
AXF = ROOT / "firmware/output/eyja-40fps/Project.axf"
FIELDS = ("frame_us", "peak_frame_us", "fps_x100", "deadline_misses", "errors",
          "clip", "frame", "status", "flash_id", "package_bytes", "payload_crc32",
          "frames", "startup_seed", "seed_samples", "sequence_count")
CLASSES = ("idle", "walk", "gesture", "interact", "rest", "skill1", "skill2", "skill3")
RING = 32


def inspect_build():
    with AXF.open("rb") as f:
        table = ELFFile(f).get_section_by_name(".symtab")
        stats, = table.get_symbol_by_name("eyja_delta_stats")
        clock, = table.get_symbol_by_name("SystemCoreClock")
        words = len(FIELDS) + RING + 3 * len(CLASSES)
        if stats["st_size"] != 4 * words:
            raise ValueError("Stats layout differs from the linked firmware")
        return stats["st_value"], words, clock["st_value"]


def read_stats(target, address, words):
    values = target.read_memory_block32(address, words)
    s = dict(zip(FIELDS, values))
    i = len(FIELDS)
    ring = values[i:i+RING]
    n = s["sequence_count"]
    s["sequence"] = [ring[j % RING] for j in range(max(0, n-RING), n)]
    i += RING
    for key in ("class_frames", "class_deadline_misses", "class_peak_frame_us"):
        s[key] = values[i:i+len(CLASSES)]
        i += len(CLASSES)
    return s


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uid", required=True)
    parser.add_argument("--seconds", type=int, default=120)
    args = parser.parse_args()
    address, words, clock_address = inspect_build()
    pack = (OUTPUT / "patrol.bin").read_bytes()
    payload_crc = struct.unpack_from("<I", pack, 48)[0]
    seeds = []
    samples = []
    DAPSettings.limit_packets = True
    session = ConnectHelper.session_with_chosen_probe(
        unique_id=args.uid, target_override="cortex_m", frequency=200_000,
        blocking=False, connect_mode="attach", auto_unlock=False, no_config=True,
        **{"cmsis_dap.limit_packets": True, "cache.enable_memory": False, "reset_type": "system"})
    if session is None:
        raise RuntimeError("Debug probe unavailable")
    with session:
        t = session.target
        t.set_vector_catch(0)
        for boot in range(2):
            t.reset()
            time.sleep(1)
            if t.get_state() == Target.State.HALTED:
                t.resume()
            start = time.monotonic()
            while True:
                s = read_stats(t, address, words)
                elapsed = time.monotonic() - start
                if s["status"] or s["errors"]:
                    raise RuntimeError(f"Player error: {s}")
                if s["startup_seed"] and s["sequence_count"] >= 3 and s["frames"]:
                    break
                if elapsed > 40:
                    raise RuntimeError(f"Player failed to start: {s}")
                time.sleep(.25)
            if (s["package_bytes"], s["payload_crc32"], s["flash_id"]) != (len(pack), payload_crc, 0xc84018):
                raise RuntimeError("Board did not load the expected NOR package")
            seeds.append({"seed": s["startup_seed"], "samples": s["seed_samples"], "first": s["sequence"][:3]})
            print("restart", boot+1, seeds[-1], flush=True)
        clocks = {"core_hz": t.read32(clock_address), "rcu_cfg0": hex(t.read32(0x40021004)),
                  "spi0_ctl0": hex(t.read32(0x40013000)), "spi1_ctl0": hex(t.read32(0x40003800))}
        print(clocks, flush=True)
        start = time.monotonic()
        while True:
            before = time.monotonic()
            s = read_stats(t, address, words)
            s["wall_seconds"] = round((before+time.monotonic())/2-start, 4)
            samples.append(s)
            if s["status"] or s["errors"] or s["startup_seed"] != seeds[-1]["seed"]:
                raise RuntimeError(f"Player failed or reset during sampling: {s}")
            if len(samples) % 60 == 1:
                print(s["wall_seconds"], s["frames"], s["fps_x100"], s["deadline_misses"], s["class_frames"], flush=True)
            if s["wall_seconds"] >= args.seconds and (all(s["class_frames"]) or s["wall_seconds"] >= args.seconds+120):
                break
            time.sleep(.25)
    first, last = samples[0], samples[-1]
    elapsed = last["wall_seconds"] - first["wall_seconds"]
    rates = [s["fps_x100"]/100 for s in samples if s["fps_x100"]]
    report = {"software_restarts": seeds, "clocks": clocks, "wall_seconds": elapsed,
              "completed_frames": last["frames"]-first["frames"],
              "wall_fps": (last["frames"]-first["frames"])/elapsed,
              "fps_window_min_median_max": [min(rates), statistics.median(rates), max(rates)],
              "peak_frame_us_since_boot": last["peak_frame_us"], "misses_since_boot": last["deadline_misses"],
              "errors": last["errors"], "status": last["status"],
              "classes_since_boot": {key: dict(zip(("frames","misses","peak_us"),
                  (last[k][i] for k in ("class_frames","class_deadline_misses","class_peak_frame_us"))))
                  for i,key in enumerate(CLASSES)}, "resource_crc32": f"{payload_crc:08X}",
              "firmware_hex_sha256": hashlib.sha256(AXF.with_suffix(".hex").read_bytes()).hexdigest()}
    (ROOT / "firmware/output/patrol-device-samples.json").write_text(json.dumps(samples), encoding="utf8")
    (OUTPUT / "device-test.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf8")
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
