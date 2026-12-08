"""Launch with python -m studio.server from the Little Screen Pets repository."""

import argparse
import asyncio
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import hashlib
from io import BytesIO
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Timer
from time import time
from typing import Literal
from uuid import uuid4
import webbrowser

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field
import uvicorn

from .demo_sequence import build_demo_sequence_zip
from .pipeline import ACTION_NAMES, FIRMWARE, OUTPUT, ROOT, export, make_scene
from .project import HEX_ID, SLOTS, Project, VideoProject, data_url, list_projects, load_project, materials, save_project
from .sequences import local_eyja_sequence_zip, local_eyja_source
from .video import router as video_router

UI = Path(__file__).with_name("ui")
SIBLING = ROOT.parent / "GD32E230-LaoWang"
SAMPLE_DIR = SIBLING / "Project/output/ikaros-crown"
SAMPLE_VIDEOS = {
    "ikaros": SAMPLE_DIR / "ikaros-patrol-40fps.webm",
    "eyja": ROOT / "assets/eyja/patrol/preview.webm",
}
DEMO_ZIP = "cream-rabbit.zip"
PET_ARTIFACTS = {"preview.webm", "pet.bin", "pet.json"}
ARTIFACTS = PET_ARTIFACTS | {"video.bin", "video.json"}
PROJECTS = ROOT / "studio-projects"
EXPORT_RETENTION = 7 * 24 * 60 * 60
EXPORT_KEEP = 12
CLIP_LABELS = {0: "待机", 1: "行走与换向", 5: "专属动作"}
log = logging.getLogger(__name__)
jobs = {}


class FrameRequest(BaseModel):
    project: Project | None = None
    scene_id: str | None = Field(None, max_length=64)
    clip: int | None = None
    frame: int = 0
    onion: bool = False


def prune_exports(root, now):
    exports = []
    allowed = ARTIFACTS | {"status.json"}
    for status in root.glob("*/status.json"):
        folder = status.parent
        if (not HEX_ID.fullmatch(folder.name) or folder.resolve().parent != root.resolve() or
                folder.is_symlink() or status.is_symlink()):
            continue
        try:
            exports.append((status.stat().st_mtime, folder))
        except FileNotFoundError:
            continue
    for modified, folder in sorted(exports, reverse=True)[EXPORT_KEEP:]:
        if now - modified < EXPORT_RETENTION:
            continue
        try:
            files = list(folder.iterdir())
            if any(path.name not in allowed or not path.is_file() or path.is_symlink() for path in files):
                continue
            for path in files:
                path.unlink(missing_ok=True)
            folder.rmdir()
        except OSError:
            log.info("Could not expire export %s", folder.name)


@asynccontextmanager
async def lifespan(app):
    OUTPUT.mkdir(parents=True, exist_ok=True)
    prune_exports(OUTPUT, time())
    app.state.scenes = OrderedDict()
    app.state.scene_lock = Lock()
    with TemporaryDirectory(prefix=".video-", dir=OUTPUT) as temporary, ThreadPoolExecutor(max_workers=1) as worker:
        app.state.worker = worker
        app.state.video_workspace = Path(temporary)
        app.state.video_jobs = {}
        app.state.prune_exports = lambda: prune_exports(OUTPUT, time())
        try:
            yield
        finally:
            pending = list(app.state.video_jobs.values())
            for job in pending:
                job.cancel.set()
            await asyncio.gather(*(job.task for job in pending if job.task), return_exceptions=True)


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
app.include_router(video_router)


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


def run_job(job_id, request, assets, sequences, transforms):
    def progress(message):
        jobs[job_id] = {"status": "running", "message": message}

    destination = OUTPUT / job_id
    try:
        details = export(destination, request.preset, request.options, assets, sequences, progress,
                         transforms=transforms)
        result = finished(job_id, details)
        (destination / "status.json").write_text(json.dumps(result), encoding="utf8")
        jobs.pop(job_id, None)
        prune_exports(OUTPUT, time())
    except (OSError, RuntimeError, ValueError) as exc:
        log.exception("Studio export failed")
        jobs[job_id] = {"status": "error", "message": str(exc)}
    except Exception:
        log.exception("Unexpected Studio export failure")
        jobs[job_id] = {"status": "error", "message": "导出失败，请查看工坊终端"}


@app.get("/")
def index():
    return FileResponse(UI / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/presets")
def presets():
    has_ikaros = has_ikaros_rig()
    result = {"has_ikaros_rig": has_ikaros, "default_preset": "ikaros" if has_ikaros else "eyja",
              "video": {"label": "纯视频循环"}}
    if local_eyja_source() is None:
        result["eyja"] = {"label": "奶油兔 · 内置示例", "source_zip": f"/samples/{DEMO_ZIP}"}
    else:
        result["eyja"] = {"label": "纯烬艾雅法拉", "source_zip": "/samples/eyja.zip", **local_sample("eyja")}
    if has_ikaros:
        ikaros = {"label": "伊卡洛斯", **local_sample("ikaros")}
        reference_timeline = SAMPLE_DIR / "patrol-review.json"
        if "reference_preview" in ikaros and reference_timeline.is_file():
            try:
                ikaros["reference_frames"] = json.loads(reference_timeline.read_text(encoding="utf8"))["frames"]
            except (OSError, ValueError, KeyError, TypeError):
                log.info("Could not read the local Ikaros reference timeline")
        if (OUTPUT / "ikaros-demo-wing.png").is_file():
            ikaros["replacement_png"] = "/samples/ikaros-demo-wing.png"
        result["ikaros"] = ikaros
    return result


def has_ikaros_rig():
    required = ("tools/ikaros_patrol_actor.py", "tools/preview_ikaros_patrol.py", "assets/ikaros/classic-v2/background.png")
    try:
        if not all((SIBLING / path).is_file() for path in required):
            return False
        from .ikaros import SOURCE

        return SOURCE.is_file()
    except (ImportError, OSError):
        return False


def local_sample(name):
    item = {}
    if SAMPLE_VIDEOS[name].is_file():
        item["reference_preview"] = f"/samples/{name}.webm"
    folder = OUTPUT / f"{name}-demo"
    if not all((folder / filename).is_file() for filename in PET_ARTIFACTS):
        return item
    try:
        saved = json.loads((folder / "status.json").read_text(encoding="utf8"))
        item.update(
            example_preview=saved["preview"],
            example_package=saved["package"],
            example_report=saved["report"],
            example_bytes=saved["bytes"],
            example_frames=saved["frames"],
            events=saved["events"],
            crc32=saved.get("crc32"),
            max_wire_us=saved.get("max_wire_us"),
            max_wire_bytes=saved.get("max_wire_bytes"),
            flash_address=saved.get("flash_address"),
            firmware=saved.get("firmware", FIRMWARE.name),
            motion=saved.get("motion"),
        )
    except (OSError, ValueError, KeyError, TypeError):
        log.info("Could not read the local %s example export", name)
    return item


@app.get("/samples/{preset}.webm")
def preview_sample(preset: Literal["ikaros", "eyja"]):
    path = SAMPLE_VIDEOS[preset]
    if not path.is_file():
        raise HTTPException(404, "本地缺少原素材参考视频")
    return FileResponse(path, media_type="video/webm")


@app.get("/samples/eyja.zip")
def sequence_sample():
    source = local_eyja_source()
    if source is None:
        raise HTTPException(404, "本地缺少样例帧序列")
    try:
        return zip_download(local_eyja_sequence_zip(source), "eyja-sequences.zip")
    except (OSError, ValueError) as exc:
        raise _project_error(exc) from exc


@app.get(f"/samples/{DEMO_ZIP}")
def demo_sequence_sample():
    return zip_download(build_demo_sequence_zip(), DEMO_ZIP)


def zip_download(content, name):
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    return Response(content, media_type="application/zip", headers=headers)


@app.get("/samples/ikaros-demo-wing.png")
def replacement_sample():
    path = OUTPUT / "ikaros-demo-wing.png"
    if not path.is_file():
        raise HTTPException(404, "换装样例尚未生成")
    return FileResponse(path, media_type="image/png")


@app.get("/api/parts/{slot}.png")
def sample_part(slot: str):
    if slot not in SLOTS["ikaros"] or not has_ikaros_rig():
        raise HTTPException(404, "找不到此部件")
    from .ikaros import default_texture

    try:
        return Response(default_texture(slot), media_type="image/png")
    except FileNotFoundError as exc:
        raise HTTPException(404, "本地没有安装伊卡洛斯样例素材") from exc


def _project_error(exc):
    return HTTPException(400, str(exc))


@app.get("/api/projects")
def projects():
    return {"projects": list_projects(PROJECTS)}


@app.get("/api/projects/{project_id}", response_model=Project | VideoProject)
def open_project(project_id: str):
    try:
        return load_project(PROJECTS, project_id)
    except FileNotFoundError as exc:
        raise HTTPException(404, "找不到此工程或其中的素材") from exc
    except (ValueError, OSError) as exc:
        raise _project_error(exc) from exc


@app.post("/api/projects", response_model=Project)
def store_project(request: Project):
    try:
        return save_project(PROJECTS, request)
    except (ValueError, OSError) as exc:
        raise _project_error(exc) from exc


def scene_for(request):
    scenes = app.state.scenes
    project = request.project
    if project is None:
        key = request.scene_id
    else:
        require_preset(project.preset)
        spec = project.model_dump_json(exclude={"name", "id"})
        if project.preset == "eyja" and project.sequences is None:
            spec += str(local_eyja_source())
        key = hashlib.sha256(spec.encode("utf8")).hexdigest()
        if key not in scenes:
            assets, source, transforms = materials(project)
            scenes[key] = (make_scene(project.preset, project.options, assets, source, transforms), project.preset)
            if len(scenes) > 4:
                scenes.popitem(last=False)
    if key not in scenes:
        raise HTTPException(404, "实时画面已过期，请重新载入工程")
    scenes.move_to_end(key)
    scene, preset = scenes[key]
    return key, scene, preset


def _frame_png(rgb):
    encoded = BytesIO()
    Image.fromarray(rgb).save(encoded, format="PNG", compress_level=1)
    return data_url(encoded.getvalue(), "image/png")


def require_preset(preset):
    if preset == "ikaros" and not has_ikaros_rig():
        raise HTTPException(409, "本地缺少伊卡洛斯模板或 OpenCV。请选择逐帧序列模板。")


@app.post("/api/render-frame")
def render_frame(request: FrameRequest):
    try:
        with app.state.scene_lock:
            key, scene, preset = scene_for(request)
            clip = request.clip if request.clip in scene.clips else next(iter(scene.clips))
            count = scene.clips[clip]
            index = min(max(0, request.frame), count - 1)
            rgb, meta = scene.frame(clip, index + 1)
            adjacent = {}
            if request.onion and index > 0:
                adjacent["previous"] = _frame_png(scene.frame(clip, index)[0])
            if request.onion and index + 1 < count:
                adjacent["next"] = _frame_png(scene.frame(clip, index + 2)[0])
        action_labels = {**CLIP_LABELS, 5: "扇翼" if preset == "ikaros" else CLIP_LABELS[5]}
        clip_details = [{"id": clip_id, "frames": length,
                         "action": ACTION_NAMES[clip_id % 8],
                         "label": f"{'朝右' if clip_id < 8 else '朝左'} · {action_labels[clip_id % 8]}"}
                        for clip_id, length in sorted(scene.clips.items())]
        return {**meta, **adjacent, "scene_id": key, "image": _frame_png(rgb), "clip": clip,
                "frame": index, "frames": count, "fps": 40, "clips": clip_details}
    except (ValueError, OSError) as exc:
        raise _project_error(exc) from exc


@app.post("/api/jobs", status_code=202)
def create_job(request: Project):
    require_preset(request.preset)
    try:
        assets, source, transforms = materials(request)
    except ValueError as exc:
        raise _project_error(exc) from exc
    job_id = uuid4().hex
    jobs[job_id] = {"status": "queued", "message": "等待导出…"}
    app.state.worker.submit(run_job, job_id, request, assets, source, transforms)
    return {"id": job_id}


def output_file(job_id, filename):
    if job_id not in ("ikaros-demo", "eyja-demo") and not HEX_ID.fullmatch(job_id):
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
    headers = {"Cache-Control": "no-cache"} if job_id.endswith("-demo") else None
    return FileResponse(path, filename=filename if filename != "preview.webm" else None, headers=headers)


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
