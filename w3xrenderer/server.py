from __future__ import annotations

import base64
import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import queue

from fastapi import Body, FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image

from . import palette as pal
from . import i18n
from . import preview_cache
from . import rendering
from . import scenes as scene_presets
from . import shp as shp_pipeline
from . import textures as tex
from .core import (
    ROOT, data_root, list_mesh_parts, load_app_config, output_root, resolve_config_path,
    save_user_config, texture_png,
)
from .projects import (
    DIRECTION_OVERRIDES, create_project, exists, get_clip, idle_clip, list_projects, load_app_config_safe,
    load_mapping_rules, load_project, normalize_project, ordered_clips, save_mapping_rules,
    save_project, palette_fixed_mode, sync_palette_fixed,
)
from .sequence import generate_sequence_ini

STATIC_DIR = ROOT / "w3xrenderer" / "static"
app = FastAPI(title="W3X → RA2 渲染工作台", version="0.1.0")
if STATIC_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def _no_cache_ui(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/static/") or path in ("/", "/index.html"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
    return response


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _load(pid: str) -> dict:
    try:
        return normalize_project(load_project(pid))
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="project not found")


def _closed_worker(pid: str):
    try:
        rendering.close_worker(pid)
    except Exception:
        pass


def deep_merge(base, patch):
    out = copy.deepcopy(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _data_url(im: Image.Image) -> str:
    return rendering._save_base64_png(im)


def _decode_data_url(s: str) -> bytes:
    if not s:
        raise ValueError("empty image")
    if "," in s and s.startswith("data:"):
        s = s.split(",", 1)[1]
    return base64.b64decode(s)


def _safe_filename(name: str) -> str:
    s = re.sub(r'[<>:"/\\|?*]+', "_", name or "unit").strip(" .")
    return s or "unit"


# ---------------------------------------------------------------------------
# Static site
# ---------------------------------------------------------------------------

@app.get("/")
def index():
    index_file = STATIC_DIR / "index.html"
    if index_file.is_file():
        return FileResponse(str(index_file))
    return Response("<h1>W3X render workbench: frontend not built</h1>", media_type="text/html")


# ---------------------------------------------------------------------------
# Settings / filesystem
# ---------------------------------------------------------------------------

@app.get("/api/settings")
def api_settings():
    cfg = load_app_config()
    raw_paths = {
        "blender": cfg.get("blender", ""),
            "makeskn_exe": cfg.get("makeskn_exe", "bin/MakeSKN.exe"),
            "imageshaper_exe": cfg.get("imageshaper_exe", "bin/ImageShaper/ImageShaper.exe"),
            "m3_to_glb_exe": cfg.get("m3_to_glb_exe", "bin/m3-to-glb/m3-to-glb.exe"),
            "m3_texture_dir": cfg.get("m3_texture_dir", ""),
            "vxl_palette": cfg.get("vxl_palette", ""),
        "data_root": cfg.get("data_root", "data"),
        "output_root": cfg.get("output_root", "output"),
    }
    resolved_paths = {
        key: (str(resolve_config_path(value)) if value else "")
        for key, value in raw_paths.items()
    }
    return {
        "mapping": load_mapping_rules(),
        "assetTypes": ["vehicle", "infantry", "building", "air"],
        "directions": {"vehicle": [8, 32, 64, 128], "infantry": [8], "building": [4],
                       "air": [8, 32, 64, 128]},
        "directionOverrides": DIRECTION_OVERRIDES,
        "baseScenes": scene_presets.list_scenes(),
        "baseSceneDefaults": scene_presets.defaults_by_asset(),
        "defaults": cfg.get("defaults", {}),
        "render": cfg.get("render", {}),
        "language": i18n.current_language(),
        "languages": i18n.languages(),
        "paths": {**raw_paths, "resolved": resolved_paths},
        "setupComplete": bool(cfg.get("setupComplete", False)),
    }


@app.get("/api/i18n")
def api_i18n():
    return {
        "language": i18n.current_language(),
        "languages": i18n.languages(),
        "entries": i18n.entries(),
    }


@app.put("/api/settings/paths")
def api_settings_paths(payload: dict = Body(...)):
    def value_of(key: str, label: str, required: bool = True) -> str:
        raw = str(payload.get(key) or "").strip().strip('"')
        if not raw:
            if required:
                raise HTTPException(400, f"请填写 {label}")
            return ""
        return raw

    blender = value_of("blender", "Blender 可执行文件")
    makeskn = value_of("makeskn_exe", "MakeSKN 可执行文件")
    imageshaper = value_of("imageshaper_exe", "ImageShaper 可执行文件")
    m3_to_glb = value_of("m3_to_glb_exe", "M3 转换器")
    m3_texture_dir = value_of("m3_texture_dir", "SC2 贴图目录", required=False)
    vxl_palette = value_of("vxl_palette", "VXL 色盘文件", required=False)
    data_dir = value_of("data_root", "数据目录", required=False) or "data"
    output_dir = value_of("output_root", "输出目录", required=False) or "output"
    old_language = i18n.current_language()
    language = str(payload.get("language") or old_language).strip()
    if language not in i18n.SUPPORTED:
        language = old_language
    try:
        parallel_workers = int(payload.get("parallel_workers", 2))
    except (TypeError, ValueError):
        parallel_workers = 2
    parallel_workers = max(1, min(8, parallel_workers))
    for key, label, raw in (
        ("blender", "Blender 可执行文件", blender),
        ("makeskn_exe", "MakeSKN 可执行文件", makeskn),
        ("imageshaper_exe", "ImageShaper 可执行文件", imageshaper),
        ("m3_to_glb_exe", "M3 转换器", m3_to_glb),
    ):
        p = resolve_config_path(raw)
        if not p.is_file():
            raise HTTPException(400, f"{label}不存在：{p}")
    data_path = resolve_config_path(data_dir)
    try:
        data_path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(400, f"无法创建数据目录：{data_path}（{exc}）")
    if not data_path.is_dir():
        raise HTTPException(400, f"数据目录不是文件夹：{data_path}")
    output_path = resolve_config_path(output_dir)
    try:
        output_path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(400, f"无法创建输出目录：{output_path}（{exc}）")
        if not output_path.is_dir():
            raise HTTPException(400, f"输出目录不是文件夹：{output_path}")
        m3_texture_path = None
        if m3_texture_dir:
            m3_texture_path = resolve_config_path(m3_texture_dir)
            if not m3_texture_path.is_dir():
                raise HTTPException(400, f"SC2 贴图目录不存在：{m3_texture_path}")
        if vxl_palette:
            vxl_palette_path = resolve_config_path(vxl_palette)
            if not vxl_palette_path.is_file():
                raise HTTPException(400, f"VXL 色盘文件不存在：{vxl_palette_path}")

    old = load_app_config()
    old_blender = str(resolve_config_path(old.get("blender", ""))) if old.get("blender") else ""
    old_data = str(resolve_config_path(old.get("data_root", "data")))
    new_blender = str(resolve_config_path(blender))
    new_data = str(data_path)
    old_workers = int((old.get("render") or {}).get("parallel_workers", 2) or 2)
    try:
        save_user_config({
            "blender": blender,
            "makeskn_exe": makeskn,
                "imageshaper_exe": imageshaper,
                "m3_to_glb_exe": m3_to_glb,
                    "m3_texture_dir": m3_texture_dir,
                    "vxl_palette": vxl_palette,
            "data_root": data_dir,
            "output_root": output_dir,
            "render": {"parallel_workers": parallel_workers},
            "language": language,
            "setupComplete": True,
        })
    except OSError as exc:
        raise HTTPException(400, f"无法保存设置：{exc}")

    data_root_changed = old_data != new_data
    blender_changed = old_blender != new_blender
    if data_root_changed:
        preview_cache.cancel_all()
    if data_root_changed or blender_changed or old_workers != parallel_workers:
        rendering.close_all_workers()
    return {
        "ok": True, "settings": api_settings(),
        "dataRootChanged": data_root_changed,
        "languageChanged": old_language != language,
    }


@app.put("/api/settings/mapping")
def api_settings_mapping(payload: dict = Body(...)):
    try:
        save_mapping_rules(payload)
    except Exception as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "mapping": load_mapping_rules()}


@app.get("/api/fs/list")
def api_fs_list(path: str = Query(default="")):
    if not path:
        drives = []
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            p = Path(letter + ":\\")
            if p.exists():
                drives.append({"name": p.drive, "path": str(p)})
        home = Path.home()
        return {"path": str(home), "parent": "", "dirs": drives, "files": [], "w3x_count": None}
    p = Path(path)
    if not p.exists() or not p.is_dir():
        raise HTTPException(400, "directory not found: " + path)
    dirs = []
    files = []
    try:
        for c in sorted(p.iterdir(), key=lambda x: x.name.lower()):
            if c.is_dir():
                dirs.append({"name": c.name, "path": str(c)})
            elif c.is_file() and c.suffix.lower() in tex.IMAGE_SUFFIXES:
                try:
                    size = c.stat().st_size
                except OSError:
                    size = None
                files.append({"name": c.name, "path": str(c), "size": size})
    except OSError as exc:
        raise HTTPException(400, str(exc))
    parent = str(p.parent) if p.parent != p else ""
    return {"path": str(p), "parent": parent, "dirs": dirs[:500], "files": files[:500], "w3x_count": None}


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------

@app.get("/api/projects")
def api_projects():
    return {"projects": list_projects()}


class ScanPayload(dict):
    pass


@app.post("/api/projects/scan")
def api_scan(payload: dict = Body(...)):
    path = (payload.get("path") or "").strip().strip('"')
    asset_type = payload.get("assetType") or "vehicle"
    if not path:
        raise HTTPException(400, "请填写模型目录")
    try:
        p = create_project(Path(path), asset_type, payload.get("name"),
                           container_file=payload.get("containerFile"),
                           container_id=payload.get("containerId"),
                           base_scene=payload.get("baseScene"))
        preview_cache.cancel(p["id"])
        _closed_worker(p["id"])
        return {"project": p}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/projects/{pid}/save")
def api_project_save(pid: str):
    p = _load(pid)
    save_project(p)
    preview_cache.cancel(pid)
    return {"ok": True, "project": p}


@app.get("/api/projects/{pid}")
def api_project(pid: str):
    return {"project": _load(pid)}


@app.get("/api/projects/{pid}/parts")
def api_project_parts(pid: str):
    p = _load(pid)
    if p.get("sourceKind") in ("m3", "vxl", "vox"):
        return {"parts": [], "ignoredMeshes": p.get("ignoredMeshes") or []}
    work_file = Path(p["workDir"]) / p.get("primaryContainerFile", "")
    if not work_file.is_file():
        raise HTTPException(404, "主容器文件不存在")
    parts = list_mesh_parts(work_file, p.get("primaryContainer", ""))
    textured = {m for t in p.get("textures", []) for m in t.get("mesh_ids", [])}
    ignored = set(p.get("ignoredMeshes") or [])
    for part in parts:
        part["ignored"] = part["mesh_id"] in ignored
        part["textured"] = part["mesh_id"] in textured
    return {"parts": parts, "ignoredMeshes": sorted(ignored)}


@app.patch("/api/projects/{pid}")
def api_project_patch(pid: str, payload: dict = Body(...)):
    p = _load(pid)
    allowed = {"canvas", "houseColor", "materials", "clips", "directions", "supersample",
               "building", "palette", "output", "warnings", "name", "sceneRotation", "modelRotationX", "modelRotationY", "modelRotationZ", "rotationMode",
                   "baseScene", "fullShadow", "ignoredMeshes", "houseBlend", "m3HouseChannel",
                   "hd2d", "hd2dOutlineWidth", "hd2dColorThreshold", "hd2dMode", "hd2dPostStyle", "vxlSmooth",
                   "turretMode", "m3AutoSplitTurret", "houseEnabled"}
    patch = {k: v for k, v in payload.items() if k in allowed}
    before_house = p.get("houseColor")
    p = deep_merge(p, patch)
    normalize_project(p)
    if p.get("houseColor") != before_house and _uses_fixed_import_palette(p):
        p["houseColor"] = pal.TURRET_HOUSE_COLOR
    if p.get("houseColor") != before_house:
        pal.apply_house_ramp(p["palette"]["colors"], p["houseColor"],
                             clear_reserved=p.get("sourceKind") not in ("vxl", "vox"))
        if p.get("vxlRenderPalette"):
            pal.apply_house_ramp(p["vxlRenderPalette"], p["houseColor"], clear_reserved=False)
        p["palette"]["houseBase"] = p["houseColor"]
    save_project(p)
    preview_cache.cancel(pid)
    return {"project": p}


@app.post("/api/projects/{pid}/preview")
def api_preview(pid: str, payload: dict = Body(default={})):
    p = _load(pid)
    part = "turret" if str(payload.get("part") or "").lower() == "turret" else "body"
    include_shadow = bool(payload.get("includeShadow", p.get("output", {}).get("includeShadows", True)))
    house_on = bool(payload.get("houseOn", True))
    no_cache = bool(payload.get("noCache", False))
    quality = "final" if payload.get("quality") == "final" else "draft"
    if p.get("sourceKind") in ("vxl", "vox") and quality != "final":
        # VXL uses a different lighting rig and dense voxel meshes; keep the
        # interactive preview body-only.  The final export still renders the
        # dedicated shadow frames.
        include_shadow = False
    if quality == "final":
        # A final single-frame request must not sit behind the background
        # whole-animation cache.  The cache is disposable; cancel it first.
        preview_cache.cancel(pid)
    try:
        if p.get("assetType") == "building":
            dcount = 32 if part == "turret" else 8
            direction = max(0, min(dcount - 1, int(payload.get("directionIndex", 0))))
            state = payload.get("state") or "normal"
            layer = tex.damage_layer_for_state(p, state)
            preview_project = p if part == "turret" else {**p, "_previewDirectionCount": dcount}
            layers = rendering.render_preview_layers(
                preview_project, None, direction, 0, include_shadow, house_on, layer, quality=quality, part=part
            )
            data = rendering.preview_layers_payload(layers)
            return {
                "image": data["image"], "body": data["body"], "shadow": data["shadow"],
                "width": data["width"], "height": data["height"],
                "include_shadow": data["include_shadow"],
                "state": state, "directionIndex": direction, "directionCount": dcount, "part": part,
                "layer": layer, "quality": quality, "cached": False,
                "cache": {"active": False},
            }
        clip = get_clip(p, payload.get("clipUid")) or idle_clip(p)
        if clip is None:
            raise rendering.BlenderError("这个资产没有可用的 W3DAnimation")
        direction = int(payload.get("directionIndex", 0))
        dcount = 32 if part == "turret" else rendering.effective_direction_count(p, clip)
        direction = max(0, min(dcount - 1, direction))
        frame = int(payload.get("sourceFrame", clip.get("sourceStart", 0)))
        frame = max(int(clip.get("sourceStart", 0)), min(int(clip.get("sourceEnd", frame)), frame))
        cached = False
        target = None
        if quality == "draft" and not no_cache and part == "body":
            target = preview_cache.ensure(p, clip, direction, house_on)
            data = preview_cache.get_frame(target, frame)
            if data is not None:
                cached = True
            else:
                # Even when the UI hides the shadow, the cache stores both
                # layers so toggling later does not need another render.
                layers = rendering.render_preview_layers(
                    p, clip, direction, frame, True, house_on, None, quality="draft", part=part
                )
                data = rendering.preview_layers_payload(layers)
                preview_cache.store_frame(target, frame, data)
        else:
            layers = rendering.render_preview_layers(
                p, clip, direction, frame, include_shadow, house_on, None, quality=quality, part=part
            )
            data = rendering.preview_layers_payload(layers)
        if not include_shadow and data.get("shadow"):
            data = dict(data)
            data["image"] = data["body"]
            data["shadow"] = None
            data["include_shadow"] = False
        return {
            "image": data["image"], "body": data["body"], "shadow": data.get("shadow"),
            "width": data["width"], "height": data["height"],
            "include_shadow": data.get("include_shadow", include_shadow),
            "clipUid": clip["uid"], "directionIndex": direction, "sourceFrame": frame,
            "directionCount": dcount, "clip": clip, "quality": quality, "cached": cached, "part": part,
            "cache": preview_cache.status(pid),
        }
    except Exception as exc:
        detail = str(exc)
        if isinstance(exc, rendering.BlenderError):
            raise HTTPException(500, detail)
        raise HTTPException(500, detail)


@app.get("/api/projects/{pid}/preview-cache")
def api_preview_cache(pid: str):
    _load(pid)
    return preview_cache.status(pid)


@app.post("/api/projects/{pid}/top-view")
def api_top_view(pid: str, payload: dict = Body(default={})):
    p = _load(pid)
    house_on = bool(payload.get("houseOn", True))
    part = "turret" if str(payload.get("part") or "").lower() == "turret" else "body"
    top_span = payload.get("topSpan")
    try:
        preview_cache.cancel(pid)
        if p.get("assetType") == "building":
            dcount = 32 if part == "turret" else 8
            direction = max(0, min(dcount - 1, int(payload.get("directionIndex", 0))))
            state = payload.get("state") or "normal"
            layer = tex.damage_layer_for_state(p, state)
            preview_project = p if part == "turret" else {**p, "_previewDirectionCount": dcount}
            data = rendering.render_top_view(
                preview_project, None, direction, 0, house_on=house_on,
                top_span=top_span, damage_layer=layer, part=part,
            )
            return {
                **data, "clipUid": None, "directionIndex": direction,
                "directionCount": dcount, "sourceFrame": 0, "part": part,
            }
        clip = get_clip(p, payload.get("clipUid")) or idle_clip(p)
        if clip is None:
            raise rendering.BlenderError("这个资产没有可用的 W3DAnimation")
        direction = int(payload.get("directionIndex", 0))
        dcount = 32 if part == "turret" else rendering.effective_direction_count(p, clip)
        direction = max(0, min(dcount - 1, direction))
        frame = int(payload.get("sourceFrame", clip.get("sourceStart", 0)))
        frame = max(int(clip.get("sourceStart", 0)), min(int(clip.get("sourceEnd", frame)), frame))
        data = rendering.render_top_view(
            p, clip, direction, frame, house_on=house_on, top_span=top_span, part=part,
        )
        return {
            **data, "clipUid": clip["uid"], "directionIndex": direction,
            "directionCount": dcount, "sourceFrame": frame, "part": part,
        }
    except Exception as exc:
        raise HTTPException(500, str(exc))


@app.post("/api/projects/{pid}/side-view")
def api_side_view(pid: str, payload: dict = Body(default={})):
    p = _load(pid)
    house_on = bool(payload.get("houseOn", True))
    part = "turret" if str(payload.get("part") or "").lower() == "turret" else "body"
    try:
        preview_cache.cancel(pid)
        if p.get("assetType") == "building":
            dcount = 32 if part == "turret" else 8
            direction = max(0, min(dcount - 1, int(payload.get("directionIndex", 0))))
            state = payload.get("state") or "normal"
            layer = tex.damage_layer_for_state(p, state)
            preview_project = p if part == "turret" else {**p, "_previewDirectionCount": dcount}
            data = rendering.render_side_view(
                preview_project, None, direction, 0, house_on=house_on,
                damage_layer=layer, part=part,
            )
            return {
                **data, "clipUid": None, "directionIndex": direction,
                "directionCount": dcount, "sourceFrame": 0, "part": part,
            }
        clip = get_clip(p, payload.get("clipUid")) or idle_clip(p)
        if clip is None:
            raise rendering.BlenderError("这个资产没有可用的 W3DAnimation")
        direction = int(payload.get("directionIndex", 0))
        dcount = 32 if part == "turret" else rendering.effective_direction_count(p, clip)
        direction = max(0, min(dcount - 1, direction))
        frame = int(payload.get("sourceFrame", clip.get("sourceStart", 0)))
        frame = max(int(clip.get("sourceStart", 0)), min(int(clip.get("sourceEnd", frame)), frame))
        data = rendering.render_side_view(
            p, clip, direction, frame, house_on=house_on, part=part,
        )
        return {
            **data, "clipUid": clip["uid"], "directionIndex": direction,
            "directionCount": dcount, "sourceFrame": frame, "part": part,
        }
    except Exception as exc:
        raise HTTPException(500, str(exc))


@app.get("/api/projects/{pid}/sequence")
def api_sequence(pid: str):
    p = _load(pid)
    return {"text": generate_sequence_ini(p)}


# ---------------------------------------------------------------------------
# Textures and mask layers
# ---------------------------------------------------------------------------

def _base_texture_file(project: dict, texture: dict) -> Path | None:
    raw = tex.channel_path(texture, "diffuse")
    if not raw or not Path(raw).is_file():
        return None
    try:
        return texture_png(project["id"], texture["key"], Path(raw), opaque=True)
    except Exception:
        return None


@app.get("/api/projects/{pid}/textures")
def api_textures(pid: str):
    p = _load(pid)
    allowed = tex.layers_for_project(p)
    out = []
    for t in p.get("textures", []):
        base = _base_texture_file(p, t)
        channels = tex.channel_info(t)
        base_version = ""
        diffuse_raw = tex.channel_path(t, "diffuse")
        if diffuse_raw and Path(diffuse_raw).is_file():
            try:
                st = Path(diffuse_raw).stat()
                base_version = f"opaque1:{st.st_mtime_ns}:{st.st_size}"
            except OSError:
                base_version = ""
        layers = {}
        for layer in allowed:
            layers[layer] = tex.mask_path(pid, t["key"], layer).is_file()
        size = None
        if base is not None:
            try:
                with Image.open(base) as im:
                    size = [im.width, im.height]
            except Exception:
                pass
        out.append({
            "key": t["key"],
            "mesh_ids": t.get("mesh_ids") or [],
            "diffuse_name": channels["diffuse"]["name"] or t.get("diffuse_name") or t["key"],
            "normal_name": channels["normal"]["name"],
            "spec_name": channels["spec"]["name"],
            "emissive_name": channels["emissive"]["name"],
            "recolor_name": channels["recolor"]["name"],
            "recolor_available": channels["recolor"]["exists"],
            "has_diffuse": channels["diffuse"]["exists"],
            "size": size,
            "base_available": base is not None,
            "base_version": base_version,
            "channels": channels,
            "manual_channels": t.get("manual_channels"),
            "damage_diffuse": tex.damage_diffuse_info(t),
            "layers": layers,
            "layer_labels": {k: tex.LAYER_LABELS.get(k, k) for k in allowed},
        })
    return {"textures": out, "layers": allowed, "labels": {k: tex.LAYER_LABELS.get(k, k) for k in allowed}}


def _texture_pick_directory(project: dict, texture: dict, channel: str) -> str:
    """Use the automatic source texture folder as the native picker start."""
    info = tex.channel_info(texture)
    order = [channel, "diffuse", "normal", "spec", "emissive", "recolor"]
    for ch in order:
        raw = str((info.get(ch) or {}).get("auto_path") or "").strip()
        if raw:
            parent = Path(raw).parent
            if parent.is_dir():
                return str(parent)
    for candidate in (
        Path(project.get("workDir") or "") / "textures",
        Path(project.get("sourceDir") or ""),
    ):
        if candidate.is_dir():
            return str(candidate)
    return ""


@app.post("/api/projects/{pid}/textures/{key}/channels/{channel}/pick")
def api_texture_channel_pick(pid: str, key: str, channel: str):
    """Open the operating system file picker for a material channel."""
    p = _load(pid)
    if channel not in tex.CHANNEL_FIELDS:
        raise HTTPException(400, "unknown texture channel: " + channel)
    t = next((x for x in p.get("textures", []) if x.get("key") == key), None)
    if not t:
        raise HTTPException(404, "texture not found")
    start = _texture_pick_directory(p, t, channel)
    script = (
        "import sys\n"
        "import tkinter as tk\n"
        "from tkinter import filedialog\n"
        "root = tk.Tk()\n"
        "root.withdraw()\n"
        "try:\n"
        "    root.attributes('-topmost', True)\n"
        "except Exception:\n"
        "    pass\n"
        "path = filedialog.askopenfilename(\n"
        "    initialdir=sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] else None,\n"
        "    title='选择贴图文件',\n"
        "    filetypes=[('图片', '*.dds *.png *.tga *.psd *.jpg *.jpeg *.bmp'), ('所有文件', '*.*')])\n"
        "root.destroy()\n"
        "print(path or '')\n"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-c", script, start],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=600,
        )
    except Exception as exc:
        raise HTTPException(500, "无法打开系统文件选择框：" + str(exc))
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise HTTPException(500, "系统文件选择框失败：" + detail[:500])
    selected = (result.stdout or "").strip().splitlines()[-1].strip() if (result.stdout or "").strip() else ""
    return {"path": selected, "cancelled": not bool(selected), "initialDir": start}


@app.get("/api/projects/{pid}/textures/{key}/base")
def api_texture_base(pid: str, key: str):
    p = _load(pid)
    t = next((x for x in p.get("textures", []) if x["key"] == key), None)
    if not t:
        raise HTTPException(404, "texture not found")
    base = _base_texture_file(p, t)
    if base is None:
        raise HTTPException(404, "base texture not available")
    return FileResponse(str(base), media_type="image/png")


@app.get("/api/projects/{pid}/model.glb")
def api_project_model_glb(pid: str, clip: str | None = None):
    """Serve the converted GLB used by the real-time 3D preview."""
    p = _load(pid)
    rel = str(p.get("glbFile") or "")
    path = Path(p.get("workDir") or "") / rel if rel else None
    if not path or not path.is_file():
        source_kind = p.get("sourceKind") or "w3x"
        if source_kind not in ("w3x", "vxl", "vox"):
            raise HTTPException(404, "this project has no GLB preview model")
        safe_clip = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in (clip or "all"))
        path = Path(p.get("workDir") or "") / f"live_preview_{safe_clip}.glb"
        if not path.is_file():
            try:
                worker = rendering.get_worker(p)
                material_map = tex.build_material_map(p, house_color_on=True, damage_layer=None)
                animations = []
                for clip_entry in p.get("clips") or []:
                    if clip and (clip_entry.get("id") or "") != clip:
                        continue
                    if not clip_entry.get("file"):
                        continue
                    animations.append({
                        "name": clip_entry.get("id") or clip_entry.get("actionType") or "",
                        "file": clip_entry.get("file"),
                        "start": int(clip_entry.get("sourceStart", 0) or 0),
                        "end": int(clip_entry.get("sourceEnd", clip_entry.get("sourceStart", 0)) or 0),
                    })
                worker.call("export_glb", {
                    "output": str(path),
                    "material_textures": material_map,
                    "materials": p.get("materials") or {},
                    "animations": animations,
                }, timeout=600)
                rendering.close_worker(p["id"])
            except Exception as exc:
                raise HTTPException(500, "GLB preview export failed: " + str(exc))
    if not path.is_file():
        raise HTTPException(404, "GLB preview model not found")
    return FileResponse(str(path), media_type="model/gltf-binary")


@app.get("/api/projects/{pid}/textures/{key}/state/{state}")
def api_texture_state(pid: str, key: str, state: str):
    """Read-only auto diffuse for normal/light/heavy preview tabs."""
    p = _load(pid)
    if state not in ("normal", "light", "heavy"):
        raise HTTPException(400, "unknown texture state")
    t = next((x for x in p.get("textures", []) if x["key"] == key), None)
    if not t:
        raise HTTPException(404, "texture not found")
    if state == "normal":
        raw = tex.channel_path(t, "diffuse")
    else:
        raw = tex.damage_diffuse_path(t, state)
    if not raw or not Path(raw).is_file():
        raise HTTPException(404, "state texture not found")
    try:
        out = texture_png(pid, f"{key}__diff__{state}", Path(raw), opaque=True)
    except Exception as exc:
        raise HTTPException(400, str(exc))
    return FileResponse(str(out), media_type="image/png")


@app.get("/api/projects/{pid}/textures/{key}/composite/{state}")
def api_texture_composite(pid: str, key: str, state: str):
    """Final state diffuse (auto diff + house mask + manual damage layer)."""
    p = _load(pid)
    if state not in ("normal", "light", "heavy"):
        raise HTTPException(400, "unknown texture state")
    t = next((x for x in p.get("textures", []) if x["key"] == key), None)
    if not t:
        raise HTTPException(404, "texture not found")
    layer = tex.damage_layer_for_state(p, state) if p.get("assetType") == "building" else None
    try:
        out = tex.composite_texture(p, t, house_color_on=True, damage_layer=layer)
    except Exception as exc:
        raise HTTPException(400, str(exc))
    if out is None or not Path(out).is_file():
        raise HTTPException(404, "composite texture not available")
    return FileResponse(str(out), media_type="image/png")


@app.get("/api/projects/{pid}/textures/{key}/layer/{layer}")
def api_texture_layer_get(pid: str, key: str, layer: str):
    p = _load(pid)
    if layer not in tex.layers_for_project(p):
        raise HTTPException(400, "layer not available for this asset type")
    path = tex.mask_path(pid, key, layer)
    if not path.is_file():
        raise HTTPException(404, "layer not present")
    return FileResponse(str(path), media_type="image/png")


@app.put("/api/projects/{pid}/textures/{key}/layer/{layer}")
def api_texture_layer_put(pid: str, key: str, layer: str, payload: dict = Body(...)):
    p = _load(pid)
    if layer not in tex.layers_for_project(p):
        raise HTTPException(400, "layer not available for this asset type")
    try:
        im = Image.open(io.BytesIO(_decode_data_url(payload.get("image", ""))))
        if layer == "house":
            im = im.convert("L")
        else:
            im = im.convert("RGBA")
        out = tex.mask_path(pid, key, layer)
        im.save(out)
        preview_cache.cancel(pid)
        return {"ok": True, "path": str(out)}
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.delete("/api/projects/{pid}/textures/{key}/layer/{layer}")
def api_texture_layer_delete(pid: str, key: str, layer: str):
    p = _load(pid)
    if layer not in tex.layers_for_project(p):
        raise HTTPException(400, "layer not available for this asset type")
    out = tex.mask_path(pid, key, layer)
    out.unlink(missing_ok=True)
    preview_cache.cancel(pid)
    return {"ok": True}


@app.post("/api/projects/{pid}/textures/{key}/fill_recolor")
def api_texture_fill_recolor(pid: str, key: str):
    p = _load(pid)
    t = next((x for x in p.get("textures", []) if x["key"] == key), None)
    if not t:
        raise HTTPException(404, "texture not found")
    try:
        ok = tex.prefill_house_from_recolor(p, t)
        if not ok:
            raise ValueError("该贴图没有可用的 RecolorTexture（RA3 占位或文件缺失）")
        preview_cache.cancel(pid)
        return {"ok": True, "layer": "house"}
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.put("/api/projects/{pid}/textures/{key}/channels/{channel}")
def api_texture_channel(pid: str, key: str, channel: str, payload: dict = Body(...)):
    p = _load(pid)
    if channel not in tex.CHANNEL_FIELDS:
        raise HTTPException(400, "unknown texture channel: " + channel)
    t = next((x for x in p.get("textures", []) if x.get("key") == key), None)
    if not t:
        raise HTTPException(404, "texture not found")
    raw = str(payload.get("path") or "").strip()
    overrides = t.setdefault("channel_overrides", {})
    if raw:
        fp = Path(raw)
        if not fp.is_file():
            raise HTTPException(400, "file not found: " + raw)
        if fp.suffix.lower() not in tex.IMAGE_SUFFIXES:
            raise HTTPException(400, "unsupported image file: " + fp.suffix)
        overrides[channel] = str(fp.resolve())
    else:
        overrides.pop(channel, None)
        if not overrides:
            t.pop("channel_overrides", None)
    save_project(p)
    preview_cache.cancel(pid)
    return {"ok": True, "channels": tex.channel_info(t)}


# ---------------------------------------------------------------------------
# Palette
# ---------------------------------------------------------------------------

def _custom_palette_parts(project: dict):
    """Palette ranges the user edited by hand, which extraction must not clobber."""
    colors = project.get("palette", {}).get("colors") or []
    custom_house = None
    if len(colors) >= 32:
        current = [[int(v) for v in c[:3]] for c in colors[16:32]]
        expected = pal.house_ramp(project.get("houseColor", "#7B2FD1"))
        if current != expected:
            custom_house = [list(c) for c in current]
    custom_emissive = None
    if len(colors) >= 256:
        current = [[int(v) for v in c[:3]] for c in colors[240:256]]
        if any(any(c) for c in current):
            custom_emissive = [list(c) for c in current]
    return custom_house, custom_emissive


def _uses_fixed_import_palette(project: dict) -> bool:
    return bool((project.get("palette") or {}).get("fixed"))


def _palette_from_output_frames(project: dict, groups: list, out_root: Path):
    """Rebuild the SHP palette from the actual exported normal frames.

    The idle-only palette cannot cover colors that appear only in selected
    animations/actions.  The output frames are the final delivery, so derive
    the normal colors from them (sampled for very long exports), keep the
    reserved house/emissive ranges and every non-fixed palette's manual house
    override.
    """
    if _uses_fixed_import_palette(project):
        return None
    frames = []
    for group in groups:
        for frame in group.get("frames") or []:
            if frame.get("kind") == "body" and frame.get("file"):
                frames.append(out_root / frame["file"])
    if not frames:
        return None
    if len(frames) > 128:
        step = (len(frames) - 1) / 127.0
        frames = [frames[int(round(i * step))] for i in range(128)]
        frames = list(dict.fromkeys(frames))
    images = []
    for path in frames:
        if path.is_file():
            images.append(Image.open(path).convert("RGBA"))
    if not images:
        return None
    colors = pal.extract_adaptive_colors(images, limit=len(pal.NORMAL_SLOTS))
    if not colors:
        return None
    house = project.get("houseColor", "#7B2FD1")
    current = (project.get("palette") or {}).get("colors") or []
    if current:
        colors = pal.filter_house_colors(colors, [current])
    custom_house, custom_emissive = _custom_palette_parts(project)
    palette = pal.palette_from_extraction(colors, house)
    if custom_house is not None:
        palette[16:32] = custom_house
    if custom_emissive is not None:
        palette[240:256] = custom_emissive
    old = project.get("palette") or {}
    project["palette"] = {
        **old, "colors": palette, "houseBase": house, "extracted": True,
    }
    return palette


@app.post("/api/projects/{pid}/palette/extract")
def api_palette_extract(pid: str, payload: dict = Body(default={})):
    p = _load(pid)
    try:
        if p.get("palette", {}).get("fixed") or p.get("turretFile"):
            raise ValueError("带炮塔单位使用固定导入色盘，不支持从渲染图取自定义色盘")
        asset = p.get("assetType")
        clip = None if asset == "building" else (get_clip(p, payload.get("clipUid")) or idle_clip(p))
        if asset != "building" and clip is None:
            raise ValueError("没有可用于取色的待机动作")
        total_dirs = rendering.effective_direction_count(p, clip)
        sample_count = min(8, total_dirs)
        step = total_dirs / sample_count
        directions = [int(round(i * step)) % total_dirs for i in range(sample_count)]
        directions = sorted(set(directions))
        mat = tex.build_material_map(p, house_color_on=False, damage_layer=None)
        if not mat and p.get("sourceKind") not in ("m3", "vxl", "vox"):
            raise ValueError("没有可渲染的贴图")
        cache = data_root() / "cache" / "palette_extract" / pid
        cache.mkdir(parents=True, exist_ok=True)
        images = []
        for di in directions:
            raw = cache / ("idle_%03d.png" % di)
            frame = int(clip.get("sourceStart", 0)) if clip else 0
            rendering.render_single_raw(p, mat, clip, di, frame, "body", raw, None,
                                        house_color_on=False, apply_outline=False)
            images.append(rendering.catmull_rom_resize(Image.open(raw), int(p["canvas"]["width"]), int(p["canvas"]["height"])))
            raw.unlink(missing_ok=True)
            if p.get("turretFile"):
                raw_turret = cache / ("turret_%03d.png" % di)
                rendering.render_single_raw(
                    p, mat, clip, di, frame, "body", raw_turret, None,
                    house_color_on=False, apply_outline=False, part="turret",
                )
                images.append(rendering.catmull_rom_resize(
                    Image.open(raw_turret),
                    int(p["canvas"]["width"]), int(p["canvas"]["height"]),
                ))
                raw_turret.unlink(missing_ok=True)
        colors = pal.extract_adaptive_colors(images, limit=len(pal.NORMAL_SLOTS))
        if not colors:
            raise ValueError("渲染图中没有可取色的像素")
        if p.get("sourceKind") in ("vxl", "vox"):
            colors = pal.filter_house_colors(colors, [
                p.get("vxlBasePalette"), p.get("vxlRenderPalette"), p.get("palette", {}).get("colors"),
            ])
        custom_house, custom_emissive = _custom_palette_parts(p)
        palette = pal.palette_from_extraction(colors, p.get("houseColor", "#7B2FD1"))
        if custom_house is not None:
            palette[16:32] = custom_house
        if custom_emissive is not None:
            palette[240:256] = custom_emissive
        p["palette"] = {"colors": palette, "houseBase": p.get("houseColor", "#7B2FD1"), "extracted": True}
        save_project(p)
        return {"palette": p["palette"], "colors": colors, "sampled_directions": directions}
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/projects/{pid}/palette/import")
def api_palette_import(pid: str, payload: dict = Body(...)):
    p = _load(pid)
    try:
        if p.get("palette", {}).get("fixed") or p.get("turretFile"):
            raise ValueError("带炮塔单位使用固定导入色盘，不能导入自定义色盘")
        b = _decode_data_url(payload.get("pal", ""))
        if len(b) < 768:
            raise ValueError("palette file must be at least 768 bytes")
        colors = []
        for i in range(256):
            r, g, bl = b[i * 3], b[i * 3 + 1], b[i * 3 + 2]
            colors.append([min(255, int(round(r * 255 / 63))), min(255, int(round(g * 255 / 63))), min(255, int(round(bl * 255 / 63)))])
        p["palette"] = {"colors": colors, "houseBase": p.get("houseColor", "#7B2FD1"), "extracted": True}
        save_project(p)
        return {"palette": p["palette"]}
    except Exception as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/projects/{pid}/palette/export")
def api_palette_export(pid: str):
    p = _load(pid)
    tmp = data_root() / "cache" / "export_pal" / (p["id"] + ".pal")
    pal.write_pal(tmp, p["palette"]["colors"])
    base = _safe_filename(p.get("output", {}).get("baseName") or p.get("name"))
    return Response(content=tmp.read_bytes(), media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{base}.pal"'})


@app.post("/api/projects/{pid}/housecolor")
def api_housecolor(pid: str, payload: dict = Body(...)):
    p = _load(pid)
    if _uses_fixed_import_palette(p):
        p["houseColor"] = pal.TURRET_HOUSE_COLOR
        save_project(p)
        return {"project": p}
    p["houseColor"] = payload.get("houseColor", "#7B2FD1")
    pal.apply_house_ramp(p["palette"]["colors"], p["houseColor"],
                         clear_reserved=p.get("sourceKind") not in ("vxl", "vox"))
    if p.get("vxlRenderPalette"):
        pal.apply_house_ramp(p["vxlRenderPalette"], p["houseColor"], clear_reserved=False)
    p["palette"]["houseBase"] = p["houseColor"]
    save_project(p)
    return {"project": p}


@app.post("/api/projects/{pid}/palette-fixed")
def api_palette_fixed(pid: str, payload: dict = Body(...)):
    """Set fixed Unit palette mode: auto / on / off."""
    p = _load(pid)
    mode = str(payload.get("mode") or "auto").lower()
    if mode not in ("auto", "on", "off"):
        raise HTTPException(400, "unknown palette fixed mode")
    p.setdefault("palette", {})["fixedMode"] = mode
    sync_palette_fixed(p, reset_colors=True)
    save_project(p)
    preview_cache.cancel(pid)
    return {"project": p}


# ---------------------------------------------------------------------------
# Jobs / full render
# ---------------------------------------------------------------------------

JOBS: dict[str, dict] = {}
JOB_LOCK = threading.Lock()


def _new_job(pid: str, kind: str) -> dict:
    jid = uuid.uuid4().hex[:12]
    job = {"id": jid, "projectId": pid, "kind": kind, "status": "queued", "progress": 0,
           "total": 0, "message": "排队中", "result": None, "error": None,
           "createdAt": time.time(), "startedAt": None, "finishedAt": None,
           "cancel": threading.Event()}
    with JOB_LOCK:
        JOBS[jid] = job
    return job


def _job_public(job: dict) -> dict:
    return {k: v for k, v in job.items() if k != "cancel"}


def _write_png(src: Image.Image, dst: Path, width: int, height: int):
    dst.parent.mkdir(parents=True, exist_ok=True)
    im = rendering.catmull_rom_resize(src, width, height) if src.size != (width, height) else src.convert("RGBA")
    im.save(dst)


def _load_palette_colors(project: dict):
    return project.get("palette", {}).get("colors") or pal.palette_from_extraction([], project.get("houseColor", "#7B2FD1"))


def _palette_has_normal_colors(project: dict) -> bool:
    colors = project.get("palette", {}).get("colors") or []
    for i in list(range(1, 16)) + list(range(32, 240)):
        if i >= len(colors):
            continue
        c = colors[i]
        if isinstance(c, str):
            if c.strip().upper() not in ("#000000", "#000", "#00000000"):
                return True
        elif isinstance(c, (list, tuple)) and any(int(v) > 0 for v in c[:3]):
            return True
    return False


class _RenderPool:
    """Run independent frame renders through several Blender workers.

    EEVEE already uses the GPU for one frame; the extra speed comes from
    independent Blender processes rendering different frames at once.
    """

    def __init__(self, project: dict, count: int | None = None):
        self.count = max(1, int(count or rendering.parallel_worker_count()))
        self.workers = [rendering.get_worker(project, slot=i) for i in range(self.count)]
        self._q = queue.Queue()
        for worker in self.workers:
            self._q.put(worker)

    def map(self, tasks, fn, on_done=None, cancel=None):
        if self.count <= 1:
            results = []
            for task in tasks:
                if cancel is not None and cancel.is_set():
                    break
                result = fn(self.workers[0], task)
                results.append(result)
                if on_done is not None:
                    on_done(result)
            return results
        results = []
        with ThreadPoolExecutor(max_workers=self.count) as executor:
            futures = []
            for task in tasks:
                if cancel is not None and cancel.is_set():
                    break
                worker = self._q.get()
                def run(worker=worker, task=task):
                    try:
                        return fn(worker, task)
                    finally:
                        self._q.put(worker)
                futures.append(executor.submit(run))
            for future in futures:
                result = future.result()
                results.append(result)
                if on_done is not None:
                    on_done(result)
        return results


def _render_vehicle_job(job: dict, p: dict, base_dir: Path, manifest: dict, groups: list, sc):
    clips = ordered_clips(p)
    if not clips:
        raise RuntimeError("没有勾选任何动作")
    out_group = base_dir / "groups" / "main" / "frames"
    out_group.mkdir(parents=True, exist_ok=True)
    mask_dir = base_dir / "groups" / "main" / "masks"
    mask_dir.mkdir(parents=True, exist_ok=True)
    mat = tex.build_material_map(p, house_color_on=True, damage_layer=None)
    w = int(p["canvas"]["width"]); h = int(p["canvas"]["height"])
    tmp = data_root() / "cache" / "render_tmp" / p["id"]
    tmp.mkdir(parents=True, exist_ok=True)
    full_shadow = bool(p.get("fullShadow", p.get("baseScene") == "air"))
    normal_paths = {}

    normal_plan = []
    for clip in clips:
        for di in range(rendering.effective_direction_count(p, clip)):
            for k in range(int(clip["outputFrames"])):
                normal_plan.append((clip, di, k))
    include_shadow = bool(p.get("output", {}).get("includeShadows", True))
    has_turret = bool(
        (p.get("sourceKind") == "vxl" and p.get("turretFile"))
        or (p.get("sourceKind") == "m3" and p.get("m3HasTurret")
            and p.get("m3AutoSplitTurret", True))
    )
    if p.get("sourceKind") == "m3":
        base_clip = idle_clip(p) or clips[0]
        turret_clip = dict(base_clip)
        turret_clip.update({
            "uid": "turret::M3", "directionCount": 32, "outputFrames": 1,
            "sourceStart": 0, "sourceEnd": 0, "rotation": 0.0,
        })
    else:
        turret_clip = {
            "uid": "turret::SHPTurret", "id": "Turret", "actionType": "", "frames": 1,
            "sourceStart": 0, "sourceEnd": 0, "outputFrames": 1,
            "directionCount": 32, "rotation": 0.0,
        }
    total = len(normal_plan)
    if has_turret:
        total += 32
    if include_shadow:
        total += len(normal_plan)
        if has_turret:
            total += 32
    job["total"] = total
    frames = []
    turret_normal_paths = {}
    done = 0
    pool = _RenderPool(p)

    def progress(label: str):
        nonlocal done
        done += 1
        job["progress"] = done
        job["message"] = "%s 帧 %d/%d" % (label, done, total)

    def append_results(results):
        for result in results:
            index = len(frames)
            frames.append({
                "index": index,
                "file": "groups/main/frames/%04d.png" % index,
                **result["meta"],
            })
            if result.get("normalKey") is not None:
                normal_paths[result["normalKey"]] = result["path"]
            if result.get("turretDirection") is not None:
                turret_normal_paths[result["turretDirection"]] = result["path"]

    def render_body(worker, task):
        index, clip, di, k = task
        sf = rendering.source_frame_at(p, clip, k)
        raw = tmp / ("f_%06d.png" % index)
        final = out_group / ("%04d.png" % index)
        mask_path = mask_dir / ("%04d.png" % index)
        rendering.render_single_raw(
            p, mat, clip, di, sf, "body", raw, None, worker=worker,
        )
        _write_png(Image.open(raw), final, w, h)
        rendering.render_house_mask(p, clip, di, sf, mask_path, part="body", worker=worker)
        raw.unlink(missing_ok=True)
        return {
            "path": final, "normalKey": (clip.get("uid"), di, k),
            "meta": {
                "kind": "body", "part": "body",
                "action": clip.get("actionType", ""), "direction": di + 1,
                "directionCount": rendering.effective_direction_count(p, clip),
                "sourceFrame": sf, "clip": clip.get("id", ""),
                "houseMask": mask_path.relative_to(base_dir).as_posix(),
            },
        }

    body_tasks = [(i, clip, di, k) for i, (clip, di, k) in enumerate(normal_plan)]
    body_results = pool.map(
        body_tasks, render_body, on_done=lambda _: progress("车身"),
        cancel=job["cancel"],
    )
    append_results(body_results)
    if job["cancel"].is_set():
        job["status"] = "cancelled"; return

    if has_turret:
        def render_turret(worker, task):
            index, di = task
            raw = tmp / ("t_%03d.png" % di)
            final = out_group / ("%04d.png" % index)
            mask_path = mask_dir / ("%04d.png" % index)
            rendering.render_single_raw(
                p, mat, turret_clip, di, 0, "body", raw, None, part="turret", worker=worker,
            )
            _write_png(Image.open(raw), final, w, h)
            rendering.render_house_mask(
                p, turret_clip, di, 0, mask_path, part="turret", worker=worker,
            )
            raw.unlink(missing_ok=True)
            return {
                "path": final, "turretDirection": di,
                "meta": {
                    "kind": "body", "part": "turret", "action": "Turret",
                    "direction": di + 1, "directionCount": 32, "sourceFrame": 0,
                    "clip": "Turret",
                    "houseMask": mask_path.relative_to(base_dir).as_posix(),
                },
            }

        base_index = len(frames)
        turret_results = pool.map(
            [(base_index + di, di) for di in range(32)],
            render_turret, on_done=lambda _: progress("炮塔"), cancel=job["cancel"],
        )
        append_results(turret_results)
        if job["cancel"].is_set():
            job["status"] = "cancelled"; return

    if include_shadow:
        def render_body_shadow(worker, task):
            index, clip, di, k = task
            raw = tmp / ("s_%06d.png" % index)
            final = out_group / ("%04d.png" % index)
            rendering.render_single_raw(
                p, mat, clip, di, 0, "shadow", raw, None, worker=worker,
            )
            shadow_im = Image.open(raw).convert("RGBA")
            if shadow_im.size != (w, h):
                shadow_im = shadow_im.resize((w, h), Image.Resampling.NEAREST)
            if not full_shadow:
                body_path = normal_paths.get((clip.get("uid"), di, k))
                if body_path is not None and Path(body_path).is_file():
                    shadow_im = rendering.cut_shadow_by_body(shadow_im, Image.open(body_path))
            shadow_im = rendering.binary_shadow_mask(shadow_im)
            shadow_im.save(final)
            raw.unlink(missing_ok=True)
            return {
                "path": final,
                "meta": {
                    "kind": "shadow", "part": "body",
                    "action": clip.get("actionType", ""), "direction": di + 1,
                    "directionCount": rendering.effective_direction_count(p, clip),
                    "sourceFrame": rendering.source_frame_at(p, clip, k),
                    "clip": clip.get("id", ""),
                },
            }

        base_index = len(frames)
        shadow_results = pool.map(
            [(base_index + i, clip, di, k) for i, (clip, di, k) in enumerate(normal_plan)],
            render_body_shadow, on_done=lambda _: progress("车身影子"), cancel=job["cancel"],
        )
        append_results(shadow_results)
        if job["cancel"].is_set():
            job["status"] = "cancelled"; return

    if include_shadow and has_turret:
        def render_turret_shadow(worker, task):
            index, di = task
            raw = tmp / ("ts_%03d.png" % di)
            final = out_group / ("%04d.png" % index)
            rendering.render_single_raw(
                p, mat, turret_clip, di, 0, "shadow", raw, None, part="turret", worker=worker,
            )
            shadow_im = Image.open(raw).convert("RGBA")
            if shadow_im.size != (w, h):
                shadow_im = shadow_im.resize((w, h), Image.Resampling.NEAREST)
            if not full_shadow:
                shadow_im = rendering.cut_shadow_by_body(
                    shadow_im, Image.open(turret_normal_paths[di]),
                )
            shadow_im = rendering.binary_shadow_mask(shadow_im)
            shadow_im.save(final)
            raw.unlink(missing_ok=True)
            return {
                "path": final,
                "meta": {
                    "kind": "shadow", "part": "turret", "action": "Turret",
                    "direction": di + 1, "directionCount": 32, "sourceFrame": 0,
                    "clip": "Turret",
                },
            }

        base_index = len(frames)
        turret_shadow_results = pool.map(
            [(base_index + di, di) for di in range(32)],
            render_turret_shadow, on_done=lambda _: progress("炮塔影子"),
            cancel=job["cancel"],
        )
        append_results(turret_shadow_results)
        if job["cancel"].is_set():
            job["status"] = "cancelled"; return

    groups.append({"id": "main", "kind": "vehicle_single", "direction": None,
                   "frameCount": len(frames), "frames": frames})


def _render_turret_job(job: dict, p: dict, base_dir: Path, manifest: dict, groups: list, sc):
    """Render the separate 32-heading SHP vehicle/building turret stream."""
    include_shadow = bool(p.get("output", {}).get("includeShadows", True))
    out_group = base_dir / "groups" / "turret" / "frames"
    out_group.mkdir(parents=True, exist_ok=True)
    mat = tex.build_material_map(p, house_color_on=True, damage_layer=None)
    w = int(p["canvas"]["width"]); h = int(p["canvas"]["height"])
    tmp = data_root() / "cache" / "render_tmp" / p["id"]
    tmp.mkdir(parents=True, exist_ok=True)
    full_shadow = bool(p.get("fullShadow", p.get("baseScene") == "air"))
    clip = {
        "uid": "turret::SHP", "id": "Turret", "actionType": "", "frames": 1,
        "sourceStart": 0, "sourceEnd": 0, "outputFrames": 1,
        "directionCount": 32, "rotation": 0.0,
    }
    total = 32 * (2 if include_shadow else 1)
    job["total"] = int(job.get("total", 0) or 0) + total
    frames = []
    normal_paths = {}
    done = 0
    pool = _RenderPool(p)

    def progress(label: str):
        nonlocal done
        done += 1
        job["progress"] = int(job.get("progress", 0) or 0) + 1
        job["message"] = "%s 帧 %d/%d" % (label, done, total)

    def render_turret_body(worker, task):
        index, di = task
        raw = tmp / ("t_%03d.png" % di)
        final = out_group / ("%04d.png" % index)
        rendering.render_single_raw(
            p, mat, clip, di, 0, "body", raw, None, part="turret", worker=worker,
        )
        _write_png(Image.open(raw), final, w, h)
        raw.unlink(missing_ok=True)
        return {
            "path": final, "di": di,
            "meta": {
                "kind": "body", "action": "Turret", "part": "turret",
                "direction": di + 1, "directionCount": 32,
            },
        }

    body_results = pool.map(
        [(di, di) for di in range(32)],
        render_turret_body, on_done=lambda _: progress("炮塔"), cancel=job["cancel"],
    )
    for result in body_results:
        index = len(frames)
        frames.append({
            "index": index, "file": "groups/turret/frames/%04d.png" % index,
            **result["meta"],
        })
        normal_paths[result["di"]] = result["path"]
    if job["cancel"].is_set():
        job["status"] = "cancelled"; return

    if include_shadow:
        def render_turret_shadow(worker, task):
            index, di = task
            raw = tmp / ("ts_%03d.png" % di)
            final = out_group / ("%04d.png" % index)
            rendering.render_single_raw(
                p, mat, clip, di, 0, "shadow", raw, None, part="turret", worker=worker,
            )
            shadow_im = Image.open(raw).convert("RGBA")
            if shadow_im.size != (w, h):
                shadow_im = shadow_im.resize((w, h), Image.Resampling.NEAREST)
            if not full_shadow:
                shadow_im = rendering.cut_shadow_by_body(
                    shadow_im, Image.open(normal_paths[di]),
                )
            shadow_im = rendering.binary_shadow_mask(shadow_im)
            shadow_im.save(final)
            raw.unlink(missing_ok=True)
            return {
                "meta": {
                    "kind": "shadow", "action": "Turret", "part": "turret",
                    "direction": di + 1, "directionCount": 32,
                },
            }

        base_index = len(frames)
        shadow_results = pool.map(
            [(base_index + di, di) for di in range(32)],
            render_turret_shadow, on_done=lambda _: progress("炮塔影子"),
            cancel=job["cancel"],
        )
        for result in shadow_results:
            index = len(frames)
            frames.append({
                "index": index, "file": "groups/turret/frames/%04d.png" % index,
                **result["meta"],
            })
        if job["cancel"].is_set():
            job["status"] = "cancelled"; return
    groups.append({
        "id": "turret", "kind": "vehicle_turret", "direction": None,
        "frameCount": len(frames), "frames": frames,
        "turretMode": p.get("turretMode", "vehicle"),
    })


def _render_building_job(job: dict, p: dict, base_dir: Path, manifest: dict, groups: list, sc, direction_index: int = 0):
    directions = 1
    direction = int(direction_index) % 4
    kind = p.get("building", {}).get("kind", "normal")
    w = int(p["canvas"]["width"]); h = int(p["canvas"]["height"])
    tmp = data_root() / "cache" / "render_tmp" / p["id"]
    tmp.mkdir(parents=True, exist_ok=True)
    mat_normal = tex.build_material_map(p, house_color_on=True, damage_layer=None)
    mat_no_house = tex.build_material_map(p, house_color_on=False, damage_layer=None)
    full_shadow = bool(p.get("fullShadow", p.get("baseScene") == "air"))
    if kind == "normal":
        mat_layers = {
            "normal": mat_normal,
            "light": tex.build_material_map(p, house_color_on=True, damage_layer="light"),
            "heavy": tex.build_material_map(p, house_color_on=True, damage_layer="heavy"),
        }
        body_roles = [("normal", None), ("light", "light"), ("heavy", "heavy")]
        shadow_count = 3
    else:
        mat_layers = {
            "normal": mat_normal,
            "empty_damaged": tex.build_material_map(p, house_color_on=True, damage_layer="empty_damaged"),
            "occupied_damaged": tex.build_material_map(p, house_color_on=True, damage_layer="occupied_damaged"),
        }
        body_roles = [("empty_healthy", None), ("empty_damaged", "empty_damaged"),
                      ("occupied_healthy", None), ("occupied_damaged", "occupied_damaged")]
        shadow_count = 4
    total = directions * (len(body_roles) + shadow_count)
    job["total"] = total
    done = 0
    pool = _RenderPool(p)

    def render_direction(worker, di):
        gid = "main"
        frames_dir = base_dir / "groups" / gid / "frames"
        mask_dir = base_dir / "groups" / gid / "masks"
        frames_dir.mkdir(parents=True, exist_ok=True)
        mask_dir.mkdir(parents=True, exist_ok=True)
        frames = []
        for role, layer in body_roles:
            mat = mat_layers.get(layer or "normal", mat_normal)
            raw = tmp / ("b_%d_%s.png" % (di, role))
            rendering.render_single_raw(
                p, mat, None, di, 0, "body", raw, layer, worker=worker,
            )
            final = frames_dir / ("%04d.png" % len(frames))
            _write_png(Image.open(raw), final, w, h)
            mask_path = mask_dir / ("%04d.png" % len(frames))
            rendering.render_house_mask(
                p, None, di, 0, mask_path, damage_layer=layer, part="body", worker=worker,
            )
            raw.unlink(missing_ok=True)
            frames.append({"index": len(frames), "file": "groups/%s/frames/%04d.png" % (gid, len(frames)),
                           "kind": "body", "role": role, "damageLayer": layer, "direction": di + 1,
                           "houseMask": "groups/%s/masks/%04d.png" % (gid, len(frames))})
        raw = tmp / ("s_%d.png" % di)
        rendering.render_single_raw(
            p, mat_no_house, None, di, 0, "shadow", raw, None, worker=worker,
        )
        shadow_im = Image.open(raw).convert("RGBA")
        if shadow_im.size != (w, h):
            shadow_im = shadow_im.resize((w, h), Image.Resampling.NEAREST)
        if not full_shadow:
            body_path = frames_dir / "0000.png"
            if body_path.is_file():
                shadow_im = rendering.cut_shadow_by_body(shadow_im, Image.open(body_path))
        shadow_im = rendering.binary_shadow_mask(shadow_im)
        for s in range(shadow_count):
            final = frames_dir / ("%04d.png" % len(frames))
            _write_png(shadow_im, final, w, h)
            frames.append({"index": len(frames), "file": "groups/%s/frames/%04d.png" % (gid, len(frames)),
                           "kind": "shadow", "role": "shadow_%d" % (s + 1), "direction": di + 1})
        raw.unlink(missing_ok=True)
        return {
            "group": {"id": gid, "kind": "building_main", "direction": di + 1,
                      "frameCount": len(frames), "frames": frames},
            "count": len(frames),
        }

    def on_direction(result):
        nonlocal done
        done += result["count"]
        job["progress"] = done
        job["message"] = "%s 完成" % result["group"]["id"]

    results = pool.map(
        [direction], render_direction, on_done=on_direction,
        cancel=job["cancel"],
    )
    if job["cancel"].is_set():
        job["status"] = "cancelled"
        return
    for result in results:
        groups.append(result["group"])


def _group_shp_name(base: str, group: dict) -> str:
    gid = _safe_filename(str(group.get("id") or "main"))
    if group.get("kind") == "vehicle_single":
        return base + ".shp"
    if group.get("kind") == "vehicle_turret":
        return base + "tur.shp"
    return base + "_" + gid + ".shp"


def _run_render_job(job: dict, project: dict, direction_index: int = 0):
    pid = project["id"]
    try:
        job["status"] = "running"; job["startedAt"] = time.time(); job["message"] = "准备工作副本/Blender Worker"
        job["total"] = 0
        base = _safe_filename(project.get("output", {}).get("baseName") or project.get("name"))
        stamp = time.strftime("%Y%m%d_%H%M%S")
        out_root = output_root() / (base + "_" + stamp)
        out_root.mkdir(parents=True, exist_ok=True)
        # Make sure the worker is loaded before the plan starts.
        rendering.get_worker(project)
        sequence_ini = generate_sequence_ini(project)
        manifest = {
            "projectId": pid, "name": project.get("name"), "assetType": project.get("assetType"),
            "baseName": base, "canvas": project.get("canvas"),
            "houseColor": project.get("houseColor"),
            "houseBlend": project.get("houseBlend", "multiply"),
            "baseScene": project.get("baseScene"),
            "fullShadow": project.get("fullShadow"),
            "turretFile": project.get("turretFile", ""),
            "turretMode": project.get("turretMode", ""),
            "barrelFile": project.get("barrelFile", ""),
            "directions": rendering.direction_count(project),
            "sceneRotation": project.get("sceneRotation", 0.0),
            "rotationMode": project.get("rotationMode", "free"),
            "sequenceIni": sequence_ini,
            "palette": "palette.pal",
            "groups": [],
        }
        groups = []
        if project.get("assetType") == "building":
            _render_building_job(job, project, out_root, manifest, groups, None, direction_index)
            manifest["directions"] = 1
        else:
            _render_vehicle_job(job, project, out_root, manifest, groups, None)
        if (project.get("assetType") == "building" and project.get("sourceKind") == "vxl"
                and project.get("turretFile")):
            _render_turret_job(job, project, out_root, manifest, groups, None)
        if job["cancel"].is_set() or job["status"] == "cancelled":
            return
        if not _uses_fixed_import_palette(project):
            _palette_from_output_frames(project, groups, out_root)
            save_project(project)
        palette_path = out_root / "palette.pal"
        pal.write_pal(palette_path, _load_palette_colors(project))
        shp_files = []
        for idx, group in enumerate(groups):
            if job["cancel"].is_set():
                return
            job["message"] = "生成 SHP %d/%d…" % (idx + 1, len(groups))
            shp_path = out_root / _group_shp_name(base, group)
            frame_paths = [out_root / f["file"] for f in group.get("frames", [])]
            house_masks = [
                out_root / f["houseMask"] if f.get("houseMask") else None
                for f in group.get("frames", [])
            ]
            try:
                info = shp_pipeline.create_shp(
                    palette_path, frame_paths, shp_path, house_masks=house_masks,
                )
            except Exception as exc:
                raise RuntimeError("SHP 生成失败（%s）：%s" % (group.get("id", "main"), exc))
            group["shp"] = shp_path.relative_to(out_root).as_posix()
            group["shpWidth"] = info["width"]
            group["shpHeight"] = info["height"]
            group["shpFrames"] = info["frames"]
            shp_files.append(shp_path)
        ini_path = None
        if sequence_ini:
            ini_path = out_root / (base + ".ini")
            with ini_path.open("w", encoding="utf-8", newline="\r\n") as fh:
                fh.write(sequence_ini)
        manifest["groups"] = groups
        manifest["shpFiles"] = [p.relative_to(out_root).as_posix() for p in shp_files]
        manifest["iniFile"] = ini_path.name if ini_path is not None else None
        (out_root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        job["result"] = {"outputDir": str(out_root), "manifest": str(out_root / "manifest.json"),
                         "frames": sum(g["frameCount"] for g in groups), "palette": str(palette_path),
                         "shpFiles": [str(p) for p in shp_files],
                         "ini": str(ini_path) if ini_path is not None else None}
        job["status"] = "done"; job["message"] = "完成"; job["finishedAt"] = time.time()
    except Exception as exc:
        job["status"] = "failed"; job["error"] = str(exc); job["message"] = "失败"
        job["finishedAt"] = time.time()


@app.post("/api/projects/{pid}/render")
def api_render(pid: str, payload: dict = Body(default={})):
    p = _load(pid)
    preview_cache.cancel(pid)
    save_project(p)
    job = _new_job(pid, "render")
    th = threading.Thread(
        target=_run_render_job,
        args=(job, copy.deepcopy(p), int(payload.get("directionIndex", 0) or 0)),
        daemon=True,
    )
    th.start()
    return {"jobId": job["id"]}


@app.get("/api/jobs/{job_id}")
def api_job(job_id: str):
    with JOB_LOCK:
        job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return {"job": _job_public(job)}


@app.post("/api/jobs/{job_id}/cancel")
def api_job_cancel(job_id: str):
    with JOB_LOCK:
        job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    job["cancel"].set()
    if job["status"] == "queued":
        job["status"] = "cancelled"
    return {"ok": True, "job": _job_public(job)}


@app.on_event("shutdown")
def _shutdown():
    for pid in {key[0] for key in list(rendering._WORKERS.keys())}:
        _closed_worker(pid)
    _cleanup_transient_cache()


def _cleanup_transient_cache():
    """Drop regenerable render/composite caches on shutdown.

    ``cache/work`` is intentionally kept: existing project.json files refer
    to their work copies (source containers, converted GLB, extracted
    textures), so deleting it would break opened projects.  Only the
    regenerated live-preview GLBs inside work are removed.
    """
    cache = data_root() / "cache"
    for name in (
        "previews", "composited", "textures", "render_tmp",
        "palette_extract", "export_pal", "w3d_convert",
        "blender_user", "w3d_blender_user",
    ):
        shutil.rmtree(cache / name, ignore_errors=True)
    work = cache / "work"
    if work.is_dir():
        for path in work.glob("*/live_preview*.glb"):
            try:
                path.unlink()
            except OSError:
                pass


@app.on_event("startup")
def _startup():
    # Recover disk space even if the previous console was closed forcefully
    # and its shutdown handler could not run.
    _cleanup_transient_cache()
