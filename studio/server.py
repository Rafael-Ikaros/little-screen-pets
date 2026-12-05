"""Launch with python -m studio.server from the Little Screen Pets repository."""

import argparse
import base64
from binascii import Error as EncodingError
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
from threading import Timer
from typing import Literal
from uuid import uuid4
import webbrowser

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import uvicorn

from .pipeline import FIRMWARE, OUTPUT, ROOT, export

OVERRIDES = {"body", "near_leg", "far_leg", "wing"}
UI = Path(__file__).with_name("ui")
SAMPLE_DIR = ROOT.parent / "GD32E230-LaoWang/Project/output/ikaros-crown"
SAMPLE_VIDEOS = {
    "ikaros": SAMPLE_DIR / "ikaros-patrol-40fps.webm",
    "eyja": ROOT / "assets/eyja/patrol/preview.webm",
}
IKAROS_FALLBACK = ROOT / "assets/ikaros/quiet-wings/random-demo.webm"
ARTIFACTS = {"preview.webm", "pet.bin", "pet.json"}
log = logging.getLogger(__name__)
jobs = {}


class JobRequest(BaseModel):
    preset: Literal["ikaros", "eyja"]
    walk_speed: float = Field(1, ge=.6, le=1.4)
    stride: float = Field(1, ge=.75, le=1.15)
    wing: float = Field(1, ge=0, le=1.3)
    wing_timing: float = Field(1, ge=.7, le=1.4)
    assets: dict[str, str] = Field(default_factory=dict)
    sequences: str | None = None


@asynccontextmanager
async def lifespan(app):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=1) as worker:
        app.state.worker = worker
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)


def decode_data_url(value, suffix, max_bytes):
    header, separator, payload = value.partition(",")
    if not separator or not header.startswith("data:") or not header.endswith(";base64"):
        raise ValueError("无法读取上传的文件")
    if len(payload) > 4 * ((max_bytes + 2) // 3):
        raise ValueError(f"单个 {suffix} 文件上限为 {max_bytes // 1_048_576} MB")
    decoded = base64.b64decode(payload, validate=True)
    if len(decoded) > max_bytes:
        raise ValueError("上传的文件超过大小限制")
    magic = {"PNG": b"\x89PNG\r\n\x1a\n", "ZIP": b"PK\x03\x04"}
    if not decoded.startswith(magic[suffix]):
        raise ValueError(f"上传的文件不是有效的 {suffix}")
    return decoded


def finished(job_id, details):
    base = f"/exports/{job_id}"
    return {
        "status": "ready",
        "message": "逐帧校验通过 · 预览来自外闪包解码",
        "preview": f"{base}/preview.webm",
        "package": f"{base}/pet.bin",
        "report": f"{base}/pet.json",
        **details,
    }


def run_job(job_id, request, assets, sequences):
    def progress(message):
        jobs[job_id] = {"status": "running", "message": message}

    destination = OUTPUT / job_id
    try:
        options = request.model_dump(exclude={"preset", "assets", "sequences"})
        details = export(destination, request.preset, options, assets, sequences, progress)
        result = finished(job_id, details)
        (destination / "status.json").write_text(json.dumps(result), encoding="utf8")
        jobs[job_id] = result
    except (OSError, RuntimeError, ValueError) as exc:
        log.exception("Studio export failed")
        jobs[job_id] = {"status": "error", "message": str(exc)}
    except Exception:
        log.exception("Unexpected Studio export failure")
        jobs[job_id] = {"status": "error", "message": "导出失败，请查看工坊终端"}


@app.get("/")
def index():
    return FileResponse(UI / "index.html")


@app.get("/api/presets")
def presets():
    result = {}
    for name, path in SAMPLE_VIDEOS.items():
        item = {"preview": f"/samples/{name}.webm"} if (
            path.is_file() or name == "ikaros" and IKAROS_FALLBACK.is_file()
        ) else {}
        status = OUTPUT / f"{name}-demo/status.json"
        if status.is_file():
            saved = json.loads(status.read_text(encoding="utf8"))
            item.update(
                preview=saved["preview"],
                example_preview=saved["preview"],
                example_package=saved["package"],
                example_report=saved["report"],
                example_bytes=saved["bytes"],
                example_frames=saved["frames"],
                events=saved["events"],
            )
        result[name] = item
    if (OUTPUT / "eyja-sequences.zip").is_file():
        result["eyja"]["source_zip"] = "/samples/eyja.zip"
    if (OUTPUT / "ikaros-demo-wing.png").is_file():
        result["ikaros"]["replacement_png"] = "/samples/ikaros-demo-wing.png"
    return result


@app.get("/samples/{preset}.webm")
def preview_sample(preset: Literal["ikaros", "eyja"]):
    path = SAMPLE_VIDEOS[preset]
    if preset == "ikaros" and not path.is_file():
        path = IKAROS_FALLBACK
    if not path.is_file():
        raise HTTPException(404, "样例预览尚未生成")
    return FileResponse(path, media_type="video/webm")


@app.get("/samples/eyja.zip")
def sequence_sample():
    path = OUTPUT / "eyja-sequences.zip"
    if not path.is_file():
        raise HTTPException(404, "样例帧序列尚未生成")
    return FileResponse(path, filename=path.name)


@app.get("/samples/ikaros-demo-wing.png")
def replacement_sample():
    path = OUTPUT / "ikaros-demo-wing.png"
    if not path.is_file():
        raise HTTPException(404, "换装样例尚未生成")
    return FileResponse(path, media_type="image/png")


@app.get("/api/parts/{slot}.png")
def sample_part(slot: str):
    if slot not in OVERRIDES:
        raise HTTPException(404, "找不到此部件")
    from .ikaros import default_texture

    try:
        return Response(default_texture(slot), media_type="image/png")
    except FileNotFoundError as exc:
        raise HTTPException(404, "本地没有安装伊卡洛斯样例素材") from exc


@app.post("/api/jobs", status_code=202)
def create_job(request: JobRequest):
    try:
        if request.assets.keys() - OVERRIDES:
            raise ValueError("发现不支持的部件插槽")
        if (request.preset == "ikaros" and request.sequences) or (request.preset == "eyja" and request.assets):
            raise ValueError("请使用当前工程对应的导入方式")
        assets = {slot: decode_data_url(value, "PNG", 8 << 20) for slot, value in request.assets.items()}
        source = decode_data_url(request.sequences, "ZIP", 64 << 20) if request.sequences else None
    except (ValueError, EncodingError) as exc:
        raise HTTPException(400, str(exc)) from exc
    job_id = uuid4().hex
    jobs[job_id] = {"status": "queued", "message": "等待导出…"}
    app.state.worker.submit(run_job, job_id, request, assets, source)
    return {"id": job_id}


def output_file(job_id, filename):
    if job_id not in ("ikaros-demo", "eyja-demo") and (
        len(job_id) != 32 or any(c not in "0123456789abcdef" for c in job_id)
    ):
        raise HTTPException(404)
    path = OUTPUT / job_id / filename
    if not path.is_file():
        raise HTTPException(404)
    return path


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    entry = jobs.get(job_id)
    if entry is not None:
        return entry
    return json.loads(output_file(job_id, "status.json").read_text(encoding="utf8"))


@app.get("/exports/{job_id}/{filename}")
def artifact(job_id: str, filename: str):
    if filename not in ARTIFACTS:
        raise HTTPException(404)
    path = output_file(job_id, filename)
    return FileResponse(path, filename=filename if filename != "preview.webm" else None)


@app.get("/player.hex")
def player():
    return FileResponse(FIRMWARE, filename=FIRMWARE.name)


app.mount("/ui", StaticFiles(directory=UI, check_dir=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open", action="store_true", help="Open the Studio in the default browser")
    args = parser.parse_args()
    if args.open:
        opener = Timer(.75, webbrowser.open, args=(f"http://127.0.0.1:{args.port}",))
        opener.daemon = True
        opener.start()
    uvicorn.run(app, host="127.0.0.1", port=args.port)
