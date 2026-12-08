"""Editable project manifests and their local PNG/ZIP resources."""

import base64
import hashlib
import json
from pathlib import Path
import re
from threading import Lock
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


SLOTS = {"ikaros": {"background", "body", "ahoge", "near_leg", "far_leg", "wing"},
         "eyja": {"background", "body"}}
HEX_ID = re.compile(r"[0-9a-f]{32}")
_MANIFEST_LOCK = Lock()


class Transform(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    dx: float = Field(0, ge=-480, le=480)
    dy: float = Field(0, ge=-480, le=480)
    scale: float = Field(1, ge=.05, le=5)
    rotation: float = Field(0, ge=-360, le=360)
    visible: bool = True


class Project(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    id: str | None = Field(None, pattern=r"^[0-9a-f]{32}$")
    name: str = Field("桌宠工程", min_length=1, max_length=80)
    preset: Literal["ikaros", "eyja"]
    options: dict[str, float | int | str] = Field(default_factory=dict)
    assets: dict[str, str] = Field(default_factory=dict)
    transforms: dict[str, Transform] = Field(default_factory=dict)
    sequences: str | None = None

    @model_validator(mode="before")
    @classmethod
    def read_motion_options(cls, data):
        if not isinstance(data, dict):
            return data
        old = {key: data[key] for key in ("walk_speed", "stride", "wing", "wing_timing") if key in data}
        if not old:
            return data
        return {**{key: value for key, value in data.items() if key not in old},
                "options": {**old, **data.get("options", {})}}

    @model_validator(mode="after")
    def check_resources(self):
        allowed = SLOTS[self.preset]
        if self.transforms.keys() - allowed or self.assets.keys() - allowed:
            raise ValueError("发现不支持的部件插槽")
        if self.preset == "ikaros" and self.sequences:
            raise ValueError("PNG 序列属于逐帧工程")
        if self.preset == "eyja" and self.assets.keys() - {"background"}:
            raise ValueError("逐帧工程的角色素材由序列 ZIP 提供")
        return self


class VideoOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    fps: int = Field(24, ge=1, le=60)
    fit: Literal["cover", "contain"] = "cover"
    dx: float = Field(0, ge=-480, le=480)
    dy: float = Field(0, ge=-480, le=480)
    scale: float = Field(1, ge=.05, le=5)
    background: str = Field("#000000", pattern=r"^#[a-fA-F0-9]{6}$")
    start_sec: float = Field(0, ge=0)
    end_sec: float | None = Field(None, gt=0)
    palette_mode: Literal["adaptive", "global"] = "adaptive"
    delta_threshold: int = Field(0, ge=0, le=4)
    seamless: bool = False

    @model_validator(mode="after")
    def check_interval(self):
        if self.end_sec is not None and self.end_sec <= self.start_sec:
            raise ValueError("片段结束时间必须晚于起点")
        return self


class VideoProject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(None, pattern=r"^[0-9a-f]{32}$")
    name: str = Field("纯视频循环", min_length=1, max_length=80)
    preset: Literal["video"] = "video"
    options: VideoOptions = Field(default_factory=VideoOptions)
    filename: str | None = Field(None, max_length=255)
    source_url: str | None = None


def material_bytes(value, media, limit):
    header, separator, payload = value.partition(",")
    if not separator or not header.startswith("data:") or not header.endswith(";base64"):
        raise ValueError("无法读取上传的文件")
    if len(payload) > 4 * ((limit + 2) // 3):
        raise ValueError(f"单个 {media} 文件上限为 {limit // 1_048_576} MiB")
    content = base64.b64decode(payload, validate=True)
    signatures = {"PNG": (b"\x89PNG\r\n\x1a\n",), "ZIP": (b"PK\x03\x04", b"PK\x05\x06")}
    if len(content) > limit or not content.startswith(signatures[media]):
        raise ValueError(f"上传的文件不是受支持的 {media}")
    return content


def data_url(content, media):
    return f"data:{media};base64,{base64.b64encode(content).decode('ascii')}"


def materials(project):
    parts = {key: material_bytes(value, "PNG", 8 << 20) for key, value in project.assets.items()}
    source = material_bytes(project.sequences, "ZIP", 64 << 20) if project.sequences else None
    transforms = {key: value.model_dump() for key, value in project.transforms.items()}
    return parts, source, transforms


def _manifest_path(root, project_id):
    if not HEX_ID.fullmatch(project_id):
        raise FileNotFoundError(project_id)
    folder = root / project_id
    if folder.resolve().parent != root.resolve():
        raise FileNotFoundError(project_id)
    return folder / "project.json"


def _read_resource(folder, name):
    resource = folder / name
    if resource.resolve().parent != (folder / "assets").resolve():
        raise ValueError("工程素材路径无效")
    return resource.read_bytes()


def save_project(root: Path, project):
    assets, source, _ = materials(project)
    project_id = project.id or uuid4().hex
    target = _manifest_path(root, project_id)
    resources = target.parent / "assets"

    with _MANIFEST_LOCK:
        if target.is_file() and json.loads(target.read_text(encoding="utf8")).get("preset") == "video":
            raise ValueError("此工程使用纯视频模板")
        resources.mkdir(parents=True, exist_ok=True)
        if resources.resolve().parent != target.parent.resolve():
            raise ValueError("工程素材目录无效")

        def save_asset(content, extension):
            name = f"{hashlib.sha256(content).hexdigest()}.{extension}"
            path = resources / name
            if not path.exists():
                temporary = path.with_suffix(".tmp")
                temporary.write_bytes(content)
                temporary.replace(path)
            return f"assets/{name}"

        paths = {slot: save_asset(content, "png") for slot, content in assets.items()}
        zip_path = save_asset(source, "zip") if source else None
        manifest = {**project.model_dump(exclude={"assets", "sequences"}), "id": project_id,
                    "version": 1, "assets": paths, "sequences": zip_path}
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
        temporary.replace(target)
    return project.model_copy(update={"id": project_id})


def load_project(root: Path, project_id):
    target = _manifest_path(root, project_id)
    raw = json.loads(target.read_text(encoding="utf8"))
    if raw.pop("version", None) != 1:
        raise ValueError("无法打开该版本的工坊工程")
    if raw["preset"] == "video":
        source = raw.pop("source")
        return VideoProject(**raw, source_url=f"/api/projects/{project_id}/source" if source else None)
    raw["assets"] = {slot: data_url(_read_resource(target.parent, path), "image/png")
                     for slot, path in raw["assets"].items()}
    if raw["sequences"]:
        raw["sequences"] = data_url(_read_resource(target.parent, raw["sequences"]), "application/zip")
    return Project.model_validate(raw)


def video_source_path(root, project_id):
    target = _manifest_path(root, project_id)
    raw = json.loads(target.read_text(encoding="utf8"))
    source = raw.get("source")
    if raw.get("preset") != "video" or not source:
        raise FileNotFoundError(project_id)
    path = target.parent / source
    if path.resolve().parent != (target.parent / "assets").resolve() or not path.is_file():
        raise FileNotFoundError(project_id)
    return path


def save_video_project(root, project, media, incoming=None):
    project_id = project.id or uuid4().hex
    target = _manifest_path(root, project_id)
    resources = target.parent / "assets"
    with _MANIFEST_LOCK:
        previous = json.loads(target.read_text(encoding="utf8")) if target.is_file() else {}
        if previous and previous.get("preset") != "video":
            raise ValueError("此工程使用桌宠模板")
        if media == "keep" and not previous:
            raise ValueError("请重新选择源文件或内置示例")
        resources.mkdir(parents=True, exist_ok=True)
        if resources.resolve().parent != target.parent.resolve():
            raise ValueError("工程素材目录无效")
        old_source = previous.get("source")
        source = old_source if media == "keep" else None
        filename = previous.get("filename") if media == "keep" else None
        if incoming is not None:
            source = f"assets/{uuid4().hex}{incoming.suffix}"
            incoming.replace(target.parent / source)
            filename = project.filename
        try:
            manifest = {**project.model_dump(exclude={"source_url"}), "id": project_id,
                        "filename": filename, "source": source, "version": 1}
            temporary = target.with_suffix(".tmp")
            temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
            temporary.replace(target)
        except OSError:
            if incoming is not None:
                (target.parent / source).unlink(missing_ok=True)
            raise
        # A browser may keep the previous file open on Windows. Retry on later saves.
        for old_path in resources.iterdir():
            if HEX_ID.fullmatch(old_path.stem) and f"assets/{old_path.name}" != source and old_path.is_file():
                try:
                    old_path.unlink(missing_ok=True)
                except PermissionError:
                    pass
        return load_project(root, project_id)


def list_projects(root: Path):
    projects = []
    for path in root.glob("*/project.json"):
        if not HEX_ID.fullmatch(path.parent.name):
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf8"))
            projects.append((path.stat().st_mtime, {"id": path.parent.name, "name": raw["name"],
                                                 "preset": raw["preset"]}))
        except (OSError, ValueError, KeyError):
            continue
    return [item for _, item in sorted(projects, key=lambda entry: entry[0], reverse=True)]
