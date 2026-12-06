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


def request(base, path, data=None):
    headers = {}
    if data is not None:
        data = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    try:
        with HTTP.open(Request(base + path, data=data, headers=headers), timeout=20) as response:
            return response.read()
    except HTTPError as exc:
        raise ValueError(f"HTTP {exc.code} for {path}: {exc.read().decode(errors='replace')}") from exc


def api(base, path, data=None):
    return json.loads(request(base, path, data))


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

    check(b"/ui/app.js" in request(base, "/"), "Studio UI was not served")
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
    deadline = time.monotonic() + 180
    while True:
        job = api(base, f"/api/jobs/{job_id}")
        if job["status"] == "ready":
            break
        check(job["status"] in {"queued", "running"}, f"Export failed: {job}")
        check(time.monotonic() < deadline, f"Export timed out: {job['message']}")
        time.sleep(.5)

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


def ebml_elements(content):
    """Read the length-delimited elements written by the portable WebM encoder."""
    end = len(content)
    pos = 0
    while pos < end:
        id_width = 9 - content[pos].bit_length()
        check(id_width <= 4 and pos + id_width < end, "Invalid WebM element ID")
        element = int.from_bytes(content[pos:pos + id_width])
        pos += id_width
        size_width = 9 - content[pos].bit_length()
        check(size_width <= 8 and pos + size_width <= end, "Invalid WebM element size")
        size = int.from_bytes(content[pos:pos + size_width]) & ((1 << (size_width * 7)) - 1)
        pos += size_width
        check(pos + size <= end, "Truncated WebM element")
        yield element, content[pos:pos + size]
        pos += size


def verify_timestamps(webm, frames):
    segment = dict(ebml_elements(memoryview(webm)))[0x18538067]
    timestamps = []
    for key, payload in ebml_elements(segment):
        if key == 0x1549A966:  # Segment Info
            info = dict(ebml_elements(payload))
            check(int.from_bytes(info[0x2AD7B1]) == 1_000_000, "WebM timestamp scale was not 1 ms")
        if key == 0x1F43B675:  # Cluster
            entries = list(ebml_elements(payload))
            clock = next(int.from_bytes(value) for element, value in entries if element == 0xE7)
            for element, block in entries:
                if element == 0xA3:  # SimpleBlock
                    check(len(block) > 4 and block[0] == 0x81 and not block[3] & 0x06,
                          "Expected an unlaced block for the single video track")
                    timestamps.append(clock + struct.unpack_from(">h", block, 1)[0])
    check(frames > 1 and timestamps == list(range(0, frames * 25, 25)),
          f"Expected {frames} consecutive 25 ms WebM timestamps, found {len(timestamps)}")
    print(f"WebM {len(webm):,} bytes; {frames} frames at 25 ms intervals", flush=True)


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
(async () => {
  let result;
  try {
    const response = await fetch("/preview.webm");
    if (!response.ok) throw Error("Preview HTTP status " + response.status);
    const url = URL.createObjectURL(await response.blob());
    const loaded = when("loadeddata");
    video.src = url;
    await loaded;
    const seeked = when("seeked");
    const target = Math.min(1.025, video.duration / 2);
    video.currentTime = target;
    await seeked;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    const ctx = canvas.getContext("2d");
    ctx.drawImage(video, 0, 0);
    const pixels = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    const hasPicture = pixels.some((value, index) => index % 4 !== 3 && value !== pixels[index % 4]);
    result = {width: video.videoWidth, height: video.videoHeight, hasPicture,
              duration: video.duration, currentTime: video.currentTime, target, browser: navigator.userAgent};
  } catch (error) {
    result = {error: String(error)};
  }
  await fetch("/result", {method: "POST", body: JSON.stringify(result)});
})();
</script>"""


def verify_browser(browser, webm, frames, work, env):
    finished = Event()
    result = {}

    class Probe(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/":
                payload, media = BROWSER_PROBE, "text/html"
            elif self.path == "/preview.webm":
                payload, media = webm, "video/webm"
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
                check(finished.wait(45), "Chromium did not report a decoded frame within 45 seconds")
                check(result.get("width") == result.get("height") == 240
                      and result["hasPicture"]
                      and abs(result["duration"] - frames * .025) < .002
                      and abs(result["currentTime"] - result["target"]) < .002,
                      f"Chromium video playback or seeking failed: {result}")
            print(f"Chromium decoded and sought WebM ({result['browser']})", flush=True)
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
            webm, frames = live_and_export(base, launcher)
            verify_timestamps(webm, frames)
            verify_browser(browser, webm, frames, work, env)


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
