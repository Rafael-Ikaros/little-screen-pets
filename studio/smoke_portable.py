"""Unzip the Windows package and verify the launcher, export, and Chromium decoding."""

import argparse
import base64
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
from threading import Event, Thread
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
from zipfile import ZipFile
import zlib

from build_portable import CHECKSUM, MAX_BYTES, PAYLOAD, PYTHON_VERSION, sha256


HTTP = build_opener(ProxyHandler({}))
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def unpack(archive, root):
    check(archive.stat().st_size < MAX_BYTES, "ZIP exceeded the 35 MiB limit")
    sums = archive.with_name(CHECKSUM).read_text(encoding="ascii").split()
    check(sums == [sha256(archive), archive.name], "ZIP failed SHA-256 verification")
    with ZipFile(archive) as bundle:
        source_files = set()
        for name in bundle.namelist():
            if name.startswith("python/"):
                check("cv2" not in name.split("/"), "OpenCV was included in the package")
            else:
                source_files.add(name)
        check(source_files == set(PAYLOAD.values()),
              f"Unexpected project files in ZIP: {source_files ^ set(PAYLOAD.values())}")
        bundle.extractall(root)


def get_browser(explicit):
    if explicit is not None:
        check(explicit.is_file(), f"Browser executable does not exist: {explicit}")
        return explicit.resolve()
    for base in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        directory = os.environ.get(base)
        if directory:
            for relative in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
                path = Path(directory) / relative
                if path.is_file():
                    return path
    raise ValueError("Microsoft Edge or Google Chrome is required for smoke. Use --browser to specify an executable.")


def windows_only_env():
    system = Path(os.environ["SystemRoot"])
    env = {
        name: value for name, value in os.environ.items()
        if not name.upper().startswith(("PYTHON", "VIRTUAL_ENV", "UVICORN_", "CONDA"))
    }
    env["PATH"] = os.pathsep.join(map(str, (system / "System32", system)))
    return env


@contextmanager
def running(argv, cwd, env, log):
    with log.open("wb") as output:
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdout=output,
                                   stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        try:
            yield process
        except Exception:
            print(f"--- {log.name} ---\n{log.read_text(encoding='utf-8', errors='replace')[-8000:]}")
            raise
        finally:
            if process.poll() is None:
                taskkill = Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"
                subprocess.run([str(taskkill), "/PID", str(process.pid), "/T", "/F"], env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
                               creationflags=NO_WINDOW)
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=15)


def request(base, path, data=None, *, method=None):
    headers = {}
    if data is not None:
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    try:
        with HTTP.open(Request(base + path, data=data, headers=headers, method=method), timeout=20) as response:
            return response.read()
    except HTTPError as exc:
        raise ValueError(f"HTTP {exc.code} for {path}: {exc.read().decode(errors='replace')}") from exc


def api(base, path, data=None, *, method=None):
    return json.loads(request(base, path, data, method=method))


def wait_for_export(base, path, label):
    deadline = time.monotonic() + 180
    while True:
        job = api(base, path)
        if job["status"] == "ready":
            return job
        check(job["status"] in {"queued", "running"}, f"{label} export failed: {job}")
        check(time.monotonic() < deadline, f"{label} export timed out: {job}")
        time.sleep(.5)


def live_and_export(base, launcher):
    deadline = time.monotonic() + 30
    while True:
        check(launcher.poll() is None, f"Launcher exited during startup ({launcher.returncode})")
        try:
            presets = api(base, "/api/presets")
            break
        except (URLError, TimeoutError):
            check(time.monotonic() < deadline, "Studio HTTP startup timed out")
            time.sleep(.2)

    index = request(base, "/")
    check(b"/ui/app.js" in index, "Studio UI was not served")
    check(b"/ui/video.js" in index and request(base, "/ui/video.js"), "Studio video UI was not served")
    check(presets["has_ikaros_rig"] is False and "ikaros" not in presets,
          "Private preset was exposed in the portable app")
    preset = presets["default_preset"]
    demo_url = presets[preset]["source_zip"]
    check(demo_url == "/samples/cream-rabbit.zip", f"Unexpected bundled demo URL: {demo_url}")
    with ZipFile(BytesIO(request(base, demo_url))) as demo:
        check(all(any(name.startswith(f"{clip}/") and name.endswith(".png") for name in demo.namelist())
                  for clip in ("idle", "walk", "gesture")), "Bundled demo ZIP is missing action frames")
    project = {"name": "Portable smoke", "preset": preset}
    frame = api(base, "/api/render-frame", {"project": project, "frame": 1, "onion": True})
    prefix, encoded = frame["image"].split(",", 1)
    png = base64.b64decode(encoded, validate=True)
    check(prefix == "data:image/png;base64" and png[:8] == b"\x89PNG\r\n\x1a\n"
          and struct.unpack_from(">II", png, 16) == (240, 240)
          and frame["fps"] == 40 and frame["frame"] == 1 and bool(frame["scene_id"]),
          "Live frame was not a 240 x 240 PNG at 40 FPS")

    job_id = api(base, "/api/jobs", project)["id"]
    job = wait_for_export(base, f"/api/jobs/{job_id}", "v3")

    report = api(base, job["report"])
    packed = request(base, job["package"])
    header = struct.unpack_from("<8s14I", packed)
    crc32 = zlib.crc32(packed[64:])
    check(header[:7] == (b"EYJADLT1", 3, 240, 240, 40, 6, 16)
          and header[10:12] == (len(packed), crc32)
          and int(job["crc32"], 16) == crc32
          and report["sha256"] == hashlib.sha256(packed).hexdigest()
          and job["fps"] == report["fps"] == 40 and job["frames"] == report["frames"],
          "v3 BIN header, payload CRC32, or export report did not match")
    firmware = request(base, "/player.hex")
    check(firmware.startswith(b":") and firmware.rstrip().endswith(b":00000001FF"),
          "The player endpoint did not serve the packaged Intel HEX")
    print(f"Live PNG 240x240; v3 BIN {len(packed):,} bytes; CRC32 {crc32:08X}", flush=True)
    return request(base, job["preview"]), job["frames"]


def video_export(base):
    fps = 24
    job_id = api(base, "/api/video/jobs", {"source_type": "demo", "filename": "demo.gif", "fps": fps})["id"]
    path = f"/api/video/jobs/{job_id}"
    request(base, f"{path}/compile", method="POST")
    job = wait_for_export(base, path, "v4")
    report = api(base, job["report"])
    packed = request(base, job["package"])
    header = struct.unpack_from("<8s14I", packed)
    crc32 = zlib.crc32(packed[64:])
    check(header[:6] == (b"EYJADLT1", 4, 240, 240, fps, 6)
          and header[8:10] == (64, 576) and header[6] == report["clip_count"] == 1
          and header[10:12] == (len(packed), crc32)
          and int(job["crc32"], 16) == int(report["crc32_payload"], 16) == crc32
          and int(report["crc32"], 16) == zlib.crc32(packed)
          and job["bytes"] == report["bytes"] == len(packed)
          and report["version"] == 4
          and job["fps"] == report["fps"] == fps and job["frames"] == report["frames"] > 1,
          "v4 demo BIN header, payload CRC32, or export report did not match")
    clip_id, clip_frames, _, duration_us = struct.unpack_from("<4I", packed, header[9])
    check(clip_id == 0 and clip_frames == job["frames"] and
          abs(duration_us * fps - clip_frames * 1_000_000) * 2 <= fps,
          "v4 demo BIN clip directory does not match its frame count or duration")
    print(f"v4 GIF demo: BIN {len(packed):,} bytes; CRC32 {crc32:08X}", flush=True)
    return request(base, job["preview"]), job["frames"]


def ebml_elements(content):
    """Read the length-delimited elements written by the portable WebM encoder."""
    end = len(content)
    pos = 0
    while pos < end:
        offset = pos
        id_width = 9 - content[pos].bit_length()
        check(id_width <= 4 and pos + id_width < end, "Invalid WebM element ID")
        element = int.from_bytes(content[pos:pos + id_width])
        pos += id_width
        size_width = 9 - content[pos].bit_length()
        check(size_width <= 8 and pos + size_width <= end, "Invalid WebM element size")
        size = int.from_bytes(content[pos:pos + size_width]) & ((1 << (size_width * 7)) - 1)
        pos += size_width
        check(pos + size <= end, "Truncated WebM element")
        yield element, offset, content[pos:pos + size]
        pos += size


def ebml_fields(content):
    return {element: payload for element, _, payload in ebml_elements(content)}


def verify_timestamps(webm, frames, fps=40):
    segment = ebml_fields(memoryview(webm))[0x18538067]
    elements = list(ebml_elements(segment))
    fields = {element: payload for element, _, payload in elements}
    offsets = {element: offset for element, offset, _ in elements}
    info = ebml_fields(fields[0x1549A966])
    scale = int.from_bytes(info[0x2AD7B1])
    check(scale == (1_000_000 if fps == 40 else 1_000), "Unexpected WebM timestamp scale")
    ticks_per_second = 1_000_000_000 // scale
    duration = struct.unpack(">d", info[0x4489])[0] / ticks_per_second
    check(abs(duration - frames / fps) < 1e-9, f"Unexpected WebM duration: {duration} s")

    track = ebml_fields(ebml_fields(fields[0x1654AE6B])[0xAE])
    default_duration = int.from_bytes(track[0x23E383])
    check(abs(default_duration * fps - 1_000_000_000) * 2 <= fps,
          "WebM DefaultDuration does not match the frame rate")

    seek_positions = {}
    for _, _, payload in ebml_elements(fields[0x114D9B74]):
        seek = ebml_fields(payload)
        seek_positions[int.from_bytes(seek[0x53AB])] = int.from_bytes(seek[0x53AC])
    check(seek_positions == {element: offsets[element] for element in (0x1549A966, 0x1654AE6B, 0x1C53BB6B)},
          "WebM SeekHead does not point to Info, Tracks and Cues")

    timestamps = []
    clusters = []
    for key, offset, payload in elements:
        if key == 0x1F43B675:  # Cluster
            entries = list(ebml_elements(payload))
            clock = int.from_bytes(ebml_fields(payload)[0xE7])
            first_block = len(timestamps)
            for element, _, block in entries:
                if element == 0xA3:  # SimpleBlock
                    check(len(block) > 4 and block[0] == 0x81 and block[3] & 0x86 == 0x80,
                          "Expected an unlaced keyframe for the single video track")
                    timestamps.append(clock + struct.unpack_from(">h", block, 1)[0])
            check(first_block < len(timestamps) and timestamps[first_block] == clock,
                  "WebM Cluster must start with its indexed keyframe")
            clusters.append((clock, offset))
    check(frames > 1 and len(timestamps) == frames
          and all(abs(pts * fps - index * ticks_per_second) * 2 <= fps
                  for index, pts in enumerate(timestamps)),
          f"Expected {frames} WebM timestamps at {fps} FPS, found {len(timestamps)}")

    cues = []
    for _, _, payload in ebml_elements(fields[0x1C53BB6B]):
        cue = ebml_fields(payload)
        positions = ebml_fields(cue[0xB7])
        check(int.from_bytes(positions[0xF7]) == 1, "WebM cue references the wrong track")
        cues.append((int.from_bytes(cue[0xB3]), int.from_bytes(positions[0xF1])))
    check(cues == clusters, "WebM cues do not point to the Cluster keyframes")
    print(f"WebM {len(webm):,} bytes; {frames} frames at {fps} FPS; {len(cues)} cues", flush=True)


# A fresh Chromium profile loads the downloaded preview as a video, seeks and reads
# decoded RGB pixels. The probe posts a result over localhost, with no browser driver.
BROWSER_PROBE = b"""<!doctype html><meta charset="utf-8"><video muted preload="auto"></video>
<script>
const video = document.querySelector("video");
function when(event) {
  return new Promise((resolve, reject) => {
    video.addEventListener(event, resolve, { once: true });
    video.addEventListener("error", () => reject(Error(video.error.message)), { once: true });
  });
}
function seekFrame(expected, target) {
  const seeked = when("seeked");
  const presented = new Promise((resolve, reject) => {
    let callback;
    const timeout = setTimeout(() => {
      video.cancelVideoFrameCallback(callback);
      reject(Error("No decoded frame for timestamp " + expected));
    }, 8000);
    function onFrame(_, metadata) {
      if (Math.abs(metadata.mediaTime - expected) < .000002) {
        clearTimeout(timeout);
        resolve(metadata.mediaTime);
      } else {
        callback = video.requestVideoFrameCallback(onFrame);
      }
    }
    callback = video.requestVideoFrameCallback(onFrame);
  });
  video.currentTime = target;
  return Promise.all([seeked, presented]);
}
async function decode(name, {frames, fps}) {
  const response = await fetch("/preview/" + name);
  if (!response.ok) throw Error("Preview HTTP status " + response.status + " for " + name);
  const url = URL.createObjectURL(await response.blob());
  try {
    const loaded = when("loadeddata");
    video.src = url;
    await loaded;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    const ctx = canvas.getContext("2d");
    const first = Math.min(frames - 1, Math.max(1, Math.floor(Math.min(1.025 * fps, frames / 2))));
    const seeks = [];
    for (const index of new Set([first, frames - 1, 1])) {
      const target = (index + .25) / fps;
      const [, mediaTime] = await seekFrame(index / fps, target);
      ctx.drawImage(video, 0, 0);
      const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
      const hasPicture = pixels.some((value, i) => i % 4 !== 3 && value !== pixels[i % 4]);
      seeks.push({index, mediaTime, hasPicture, currentTime: video.currentTime, target});
    }
    return {width: video.videoWidth, height: video.videoHeight, duration: video.duration, seeks};
  } finally {
    URL.revokeObjectURL(url);
  }
}
(async () => {
  let result;
  try {
    const previews = await (await fetch("/previews")).json();
    const decoded = {};
    for (const [name, metadata] of Object.entries(previews)) {
      try {
        decoded[name] = await decode(name, metadata);
      } catch (error) {
        throw Error(name + ": " + error);
      }
    }
    result = {decoded, browser: navigator.userAgent};
  } catch (error) {
    result = {error: String(error)};
  }
  await fetch("/result", {method: "POST", body: JSON.stringify(result)});
})();
</script>"""


def verify_browser(browser, previews, work, env):
    finished = Event()
    result = {}

    class Probe(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/":
                payload, media = BROWSER_PROBE, "text/html"
            elif self.path == "/previews":
                payload = json.dumps({name: {"frames": frames, "fps": fps}
                                      for name, (_, frames, fps) in previews.items()}).encode()
                media = "application/json"
            elif self.path.startswith("/preview/") and self.path[9:] in previews:
                payload, media = previews[self.path[9:]][0], "video/webm"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            if self.path != "/result":
                self.send_error(404)
                return
            result.update(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(204)
            self.end_headers()
            finished.set()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Probe) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/"
            command = [str(browser), "--headless=new", "--disable-gpu", "--no-first-run",
                       "--no-proxy-server", f"--user-data-dir={work / 'chromium-profile'}", url]
            with running(command, work, env, work / "chromium.log"):
                check(finished.wait(45), "Chromium did not report decoded frames within 45 seconds")
                check("decoded" in result, f"Chromium video playback or seeking failed: {result}")
                for name, (_, frames, fps) in previews.items():
                    video = result["decoded"][name]
                    check(video["width"] == video["height"] == 240
                          and abs(video["duration"] - frames / fps) < .002
                          and any(seek["index"] == frames - 1 for seek in video["seeks"])
                          and all(seek["hasPicture"]
                                  and abs(seek["currentTime"] - seek["target"]) < .002
                                  and abs(seek["mediaTime"] - seek["index"] / fps) < .000002
                                  for seek in video["seeks"]),
                          f"Chromium video playback or seeking failed for {name}: {video}")
            print(f"Chromium decoded and sought {', '.join(previews)} WebM ({result['browser']})", flush=True)
        finally:
            server.shutdown()
            thread.join()


def smoke(archive, browser):
    env = windows_only_env()
    system32 = Path(os.environ["SystemRoot"]) / "System32"
    check(shutil.which("python.exe", path=env["PATH"]) is None, "System Python is accessible on smoke PATH")
    with tempfile.TemporaryDirectory(prefix="studio-smoke-") as temporary:
        work = Path(temporary)
        root = work / "Studio \u4fbf\u643a"
        unpack(archive, root)
        python = root / "python/python.exe"
        version = subprocess.check_output([str(python), "-B", "--version"], cwd=work, env=env,
                                          text=True, timeout=20, creationflags=NO_WINDOW).strip()
        check(version == f"Python {PYTHON_VERSION}", f"Unexpected embedded interpreter: {version}")
        print(f"{version} from extracted ZIP; {archive.stat().st_size:,} bytes", flush=True)

        with socket.socket() as socket_probe:
            socket_probe.bind(("127.0.0.1", 0))
            port = socket_probe.getsockname()[1]
        command = [str(system32 / "cmd.exe"), "/d", "/c", "call", str(root / "Start Studio.cmd"),
                   "--port", str(port)]
        base = f"http://127.0.0.1:{port}"
        with running(command, work, env, work / "studio.log") as launcher:
            v3_webm, v3_frames = live_and_export(base, launcher)
            v4_webm, v4_frames = video_export(base)
        previews = {"v3": (v3_webm, v3_frames, 40), "v4": (v4_webm, v4_frames, 24)}
        for webm, frames, fps in previews.values():
            verify_timestamps(webm, frames, fps)
        verify_browser(browser, previews, work, env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path, help="Portable ZIP next to its SHA256SUMS.txt")
    parser.add_argument("--browser", type=Path, help="Path to Edge or Chrome, if not in a standard location")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("smoke must run on Windows")
    try:
        smoke(args.zip.resolve(), get_browser(args.browser))
    except (OSError, ValueError, KeyError, struct.error, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Portable smoke failed: {exc}\n")
    print("Portable smoke passed")


if __name__ == "__main__":
    main()
