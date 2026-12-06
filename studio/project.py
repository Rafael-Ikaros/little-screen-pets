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
    raw["assets"] = {slot: data_url(_read_resource(target.parent, path), "image/png")
                     for slot, path in raw["assets"].items()}
    if raw["sequences"]:
        raw["sequences"] = data_url(_read_resource(target.parent, raw["sequences"]), "application/zip")
    return Project.model_validate(raw)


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
