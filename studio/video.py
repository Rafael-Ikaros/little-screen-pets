"""Receive local video sources, compile them and serve a BIN-decoded preview."""

import asyncio
from dataclasses import dataclass, field
from io import BytesIO
import json
import logging
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from typing import Literal
from uuid import uuid4

import anyio
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from PIL import Image
from pydantic import Field, ValidationError, model_validator

from .pipeline import OUTPUT, ROOT
from .preview_webm import write_vp8_webm
from .project import HEX_ID, VideoOptions, VideoProject, save_video_project, video_source_path
from .video_demo import demo_gif


router = APIRouter()
log = logging.getLogger(__name__)
PROJECTS = ROOT / "studio-projects"
STILL_SOURCES = {".gif", ".apng", ".png", ".webp", ".zip"}
MEDIA_SOURCES = STILL_SOURCES | {".mp4", ".m4v", ".webm", ".mov", ".mkv"}


class VideoJobSpec(VideoOptions):
    filename: str = Field("demo.gif", min_length=1, max_length=255)
    source_type: Literal["browser", "file", "demo"]
    # Each frame needs an 8-byte directory entry even if it holds the image.
    frame_count: int | None = Field(None, ge=2, le=0xFF0000 // 8)

    @model_validator(mode="after")
    def check_source(self):
        if self.source_type == "browser" and self.frame_count is None:
            raise ValueError("浏览器抽帧需要帧数")
        if self.source_type == "file" and Path(self.filename).suffix.lower() not in STILL_SOURCES:
            raise ValueError("请选择动图或 PNG 序列 ZIP，视频容器请先在浏览器抽帧")
        return self


@dataclass
class VideoJob:
    id: str
    spec: VideoJobSpec
    work: Path
    status: str = "uploading"
    message: str = "等待视频素材"
    uploaded_frames: int = 0
    busy: bool = False
    touched: float = field(default_factory=monotonic)
    cancel: Event = field(default_factory=Event)
    task: asyncio.Task | None = None

    @property
    def source(self):
        if self.spec.source_type == "browser":
            return self.work / "frames"
        ext = ".gif" if self.spec.source_type == "demo" else Path(self.spec.filename).suffix.lower()
        return self.work / ("source" + ext)

    def progress(self, message):
        if self.cancel.is_set():
            raise ValueError("已取消视频导出")
        self.message = message


async def write_upload(request, target, limit=None):
    size = 0
    async with await anyio.open_file(target, "wb") as dest:
        async for chunk in request.stream():
            size += len(chunk)
            if limit is not None and size > limit:
                raise HTTPException(413, "单帧超出 240 × 240 PNG 的上传上限")
            await dest.write(chunk)
    if not size:
        raise HTTPException(400, "上传文件为空")


def check_dimensions(image):
    if image.size != (240, 240) or image.is_animated:
        raise ValueError("浏览器抽帧应为 240 × 240 的静态 PNG")


def check_browser_png(path):
    with Image.open(path, formats=["PNG"]) as im:
        check_dimensions(im)
        im.verify()


def quantize_png(data):
    import numpy as np
    from tools.build_patrol_pack import build_palette, expanded_rgb, rgb565

    with Image.open(BytesIO(data), formats=["PNG"]) as image:
        check_dimensions(image)
        frame = np.asarray(image.convert("RGB"))
    palette, lookup, _ = build_palette((frame[None, ...],))
    colors = expanded_rgb(palette[lookup[rgb565(frame)]]).astype(np.uint8)
    out = BytesIO()
    Image.fromarray(colors).save(out, format="PNG")
    return out.getvalue()


@router.post("/api/video/quantize")
async def quantize_frame(request: Request):
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 1 << 20:
            raise HTTPException(413, "单帧超出 240 × 240 PNG 的上传上限")
        body.extend(chunk)
    try:
        preview = await anyio.to_thread.run_sync(quantize_png, body)
        return Response(preview, media_type="image/png")
    except (OSError, ValueError, SyntaxError) as exc:
        raise HTTPException(400, str(exc)) from exc


def active_job(request, job_id):
    job = request.app.state.video_jobs.get(job_id)
    if job is None or job.cancel.is_set():
        raise HTTPException(404, "视频任务已结束或不存在")
    return job


def discard_work(job):
    shutil.rmtree(job.work, ignore_errors=True)


@router.post("/api/video/jobs", status_code=201)
async def new_video_job(spec: VideoJobSpec, request: Request):
    jobs = request.app.state.video_jobs
    # A tab closed during upload will not send a cancel request.
    for orphan in list(jobs.values()):
        if orphan.status in {"uploading", "error"} and not orphan.busy and monotonic() - orphan.touched > 86400:
            discard_work(orphan)
            jobs.pop(orphan.id, None)
    job_id = uuid4().hex
    job = VideoJob(job_id, spec, request.app.state.video_workspace / job_id)
    job.work.mkdir()
    if spec.source_type == "browser":
        job.source.mkdir()
    jobs[job_id] = job
    return {"id": job_id}


async def ingest(job, request, target, index=None):
    if job.status != "uploading" or job.busy:
        raise HTTPException(409, "当前任务正在处理其他数据")
    job.busy = True
    temporary = target.with_suffix(".part")
    try:
        await write_upload(request, temporary, (1 << 20) if index is not None else None)
        if index is not None:
            await anyio.to_thread.run_sync(check_browser_png, temporary)
        if job.cancel.is_set():
            raise HTTPException(409, "任务已取消")
        temporary.replace(target)
        if index is not None:
            job.uploaded_frames = max(job.uploaded_frames, index + 1)
        return {"id": job.id, "uploaded_frames": job.uploaded_frames}
    except (ValueError, OSError, SyntaxError) as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        temporary.unlink(missing_ok=True)
        job.busy = False
        job.touched = monotonic()
        if job.cancel.is_set():
            discard_work(job)


@router.put("/api/video/jobs/{job_id}/frames/{index}")
async def receive_frame(job_id: str, index: int, request: Request):
    job = active_job(request, job_id)
    if job.spec.source_type != "browser" or not 0 <= index < job.spec.frame_count:
        raise HTTPException(400, "帧编号或输入类型无效")
    if index > job.uploaded_frames:
        raise HTTPException(409, f"请从第 {job.uploaded_frames} 帧继续上传")
    return await ingest(job, request, job.source / f"{index:08d}.png", index)


@router.put("/api/video/jobs/{job_id}/source")
async def receive_source(job_id: str, request: Request):
    job = active_job(request, job_id)
    if job.spec.source_type != "file":
        raise HTTPException(400, "该任务使用浏览器抽帧或内置动画")
    return await ingest(job, request, job.source)


def export_video(job):
    from tools.build_video_pack import build_video_pack, decode_video_pack

    if job.spec.source_type == "demo":
        job.source.write_bytes(demo_gif())
    options = job.spec.model_dump(include=set(VideoOptions.model_fields))
    if job.spec.source_type == "browser":
        # The browser applied the time interval and geometry while extracting these exact frames.
        options.update(fit="contain", dx=0, dy=0, scale=1, start_sec=0, end_sec=None)
    result = job.work / "result"
    result.mkdir()
    package = result / "video.bin"
    report = build_video_pack(job.source, package, **options, progress=job.progress)
    job.progress("正在从 video.bin 逐帧解码预览")
    decoded = decode_video_pack(package)
    if (decoded.fps, decoded.frame_count) != (job.spec.fps, report["frames"]):
        raise ValueError("外闪包的时间轴与导出设置不一致")

    def checked_frames():
        for index, frame in enumerate(decoded.frames):
            if index % 32 == 0:
                job.progress("正在从 video.bin 逐帧解码预览")
            yield frame

    with (result / "preview.webm").open("wb") as dest:
        write_vp8_webm(dest, checked_frames(), (240, 240), fps=decoded.fps)
    report["source"] = {"filename": job.spec.filename, "source_type": job.spec.source_type,
                        **job.spec.model_dump(include=set(VideoOptions.model_fields))}
    (result / "video.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    base = f"/exports/{job.id}"
    return {"id": job.id, "status": "ready", "message": "逐帧校验通过，预览已从 video.bin 解码",
            "preview": f"{base}/preview.webm", "package": f"{base}/video.bin",
            "report": f"{base}/video.json", "firmware": "/player.hex", "flash_address": "0x00010000",
            "bytes": package.stat().st_size, "frames": decoded.frame_count, "fps": decoded.fps,
            "crc32": report["crc32_payload"], "max_wire_us": report["max_wire_us"],
            "over_budget_frames": report["over_budget_frames"]}


async def compile_in_worker(app, job):
    try:
        job.status = "running"
        job.progress("正在编译视频外闪包")
        summary = await asyncio.get_running_loop().run_in_executor(app.state.worker, export_video, job)
        if not job.cancel.is_set():
            result = job.work / "result"
            (result / "status.json").write_text(json.dumps(summary, ensure_ascii=False), encoding="utf8")
            result.replace(OUTPUT / job.id)
            app.state.video_jobs.pop(job.id, None)
            app.state.prune_exports()
    except Exception as exc:
        if not job.cancel.is_set():
            log.exception("Video export failed")
            job.status = "error"
            job.message = str(exc) or "视频导出失败"
    finally:
        job.touched = monotonic()
        discard_work(job)
        if job.cancel.is_set():
            app.state.video_jobs.pop(job.id, None)


@router.post("/api/video/jobs/{job_id}/compile", status_code=202)
async def compile_video(job_id: str, request: Request):
    if HEX_ID.fullmatch(job_id) and (OUTPUT / job_id / "video.bin").is_file():
        return {"id": job_id}
    job = active_job(request, job_id)
    if job.status in {"queued", "running"}:
        return {"id": job_id}
    if job.status != "uploading" or job.busy:
        raise HTTPException(409, "请等待上传完成或新建任务")
    if job.spec.source_type == "browser" and job.uploaded_frames != job.spec.frame_count:
        raise HTTPException(409, f"已收到 {job.uploaded_frames}/{job.spec.frame_count} 帧")
    if job.spec.source_type == "file" and not job.source.is_file():
        raise HTTPException(409, "请先上传原始文件")
    job.status = "queued"
    job.message = "等待编译"
    job.task = asyncio.create_task(compile_in_worker(request.app, job))
    return {"id": job.id}


@router.get("/api/video/jobs/{job_id}")
async def video_status(job_id: str, request: Request):
    job = request.app.state.video_jobs.get(job_id)
    if job is not None:
        return {"id": job.id, "status": job.status, "message": job.message, "uploaded_frames": job.uploaded_frames}
    if HEX_ID.fullmatch(job_id):
        folder = OUTPUT / job_id
        if (folder / "video.bin").is_file():
            return json.loads((folder / "status.json").read_text(encoding="utf8"))
    raise HTTPException(404, "找不到视频任务")


@router.delete("/api/video/jobs/{job_id}", status_code=204)
async def cancel_video(job_id: str, request: Request):
    job = request.app.state.video_jobs.get(job_id)
    if job:
        job.cancel.set()
        if job.task is None or job.task.done():
            if not job.busy:
                discard_work(job)
            request.app.state.video_jobs.pop(job_id, None)
    return Response(status_code=204)


@router.get("/samples/video-demo.gif")
def video_demo():
    return Response(demo_gif(), media_type="image/gif")


@router.post("/api/video/projects")
async def store_video_project(request: Request, manifest: str, media: Literal["upload", "keep", "demo"]):
    try:
        project = VideoProject.model_validate_json(manifest)
        with TemporaryDirectory(dir=request.app.state.video_workspace) as temp:
            incoming = None
            if media == "upload":
                suffix = Path(project.filename or "").suffix.lower()
                if suffix not in MEDIA_SOURCES:
                    raise ValueError("请选择支持的视频、动图或 PNG 序列 ZIP")
                incoming = Path(temp) / ("source" + suffix)
                await write_upload(request, incoming)
            return await anyio.to_thread.run_sync(save_video_project, PROJECTS, project, media, incoming)
    except (ValidationError, ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/api/projects/{project_id}/source")
def project_source(project_id: str):
    try:
        return FileResponse(video_source_path(PROJECTS, project_id))
    except (ValueError, OSError) as exc:
        raise HTTPException(404, "找不到视频工程的源文件") from exc
