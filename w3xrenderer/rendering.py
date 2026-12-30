from __future__ import annotations

import base64
import io
import json
import os
import queue
import subprocess
import threading
import time
import traceback
import uuid
from pathlib import Path

import numpy as np
from PIL import Image

from . import palette as pal
from .core import ROOT, data_root, load_app_config, resolve_config_path
from .outline import apply_outline as apply_hd2d_outline
from .postprocess import apply_postprocess as apply_hd2d_postprocess
from .scenes import worker_scene_payload
from .textures import (
    build_material_map, channel_path, composite_texture, damage_layer_for_state,
    layers_for_project, mask_path,
)

MARK = "@@W3X@@"


def _hd2d_enabled(project) -> bool:
    return bool(project.get("hd2d") and project.get("sourceKind") in ("vxl", "vox"))


def _render_palette(project, house_color_on: bool = True):
    if project.get("sourceKind") in ("vxl", "vox"):
        key = "vxlRenderPalette" if house_color_on else "vxlBasePalette"
        colors = project.get(key) or []
        if len(colors) >= 256:
            return colors
    return project.get("palette", {}).get("colors") or []


def _house_mask_map(project: dict) -> dict:
    if project.get("sourceKind") not in ("w3x",):
        return {}
    out = {}
    for texture in project.get("textures") or []:
        path = mask_path(project.get("id", ""), texture.get("key", ""), "house")
        if not path.is_file():
            continue
        for mesh_id in texture.get("mesh_ids") or []:
            out[str(mesh_id)] = str(path)
    return out


def _hd2d_mode(project) -> str:
    if not _hd2d_enabled(project):
        return "classic"
    return project.get("hd2dMode") if project.get("hd2dMode") in ("post", "mesh") else "post"


def _hd2d_post_style(project) -> str:
    style = project.get("hd2dPostStyle")
    return style if style in ("bil9_50_detail", "detail_enhance", "detail_contrast", "normal_surface") else "bil9_50_detail"


def _normal_post_style(project) -> bool:
    return _hd2d_mode(project) == "post" and _hd2d_post_style(project) == "normal_surface"


def _render_aux_pass(worker, payload: dict, output, flag: str) -> None:
    aux = dict(payload)
    aux[flag] = True
    aux["kind"] = "body"
    aux["output"] = str(output)
    worker.call("render", aux, timeout=600)


# ---------------------------------------------------------------------------
# Catmull-Rom (Keys cubic, a=-0.5) resampling
# ---------------------------------------------------------------------------

def _catmull_rom(x):
    x = np.abs(x)
    out = np.zeros_like(x)
    m1 = x < 1.0
    m2 = (x >= 1.0) & (x < 2.0)
    out[m1] = 1.5 * x[m1] ** 3 - 2.5 * x[m1] ** 2 + 1.0
    out[m2] = -0.5 * x[m2] ** 3 + 2.5 * x[m2] ** 2 - 4.0 * x[m2] + 2.0
    return out


def _resample_axis(arr, out_len, axis):
    """Resample a float array along one axis with a Catmull-Rom kernel."""
    src_len = arr.shape[axis]
    if src_len == out_len:
        return arr
    scale = src_len / float(out_len)
    radius = 2.0 * max(1.0, scale)
    taps = int(np.ceil(radius)) + 1
    offs = np.arange(-taps, taps + 1, dtype=np.float64)
    centers = (np.arange(out_len, dtype=np.float64) + 0.5) * scale - 0.5
    src_idx = centers[:, None] + offs[None, :] * max(1.0, scale)
    # The kernel's support is in *source* pixels. For upsampling this is 2
    # source pixels; for downsampling it widens with the scale factor.
    weights = _catmull_rom((src_idx - centers[:, None]) / max(1.0, scale))
    # Drop negligible weights and normalise each output sample.
    weights = np.where(np.abs(weights) < 1e-9, 0.0, weights)
    wsum = weights.sum(axis=1, keepdims=True)
    wsum[np.abs(wsum) < 1e-12] = 1.0
    weights = weights / wsum
    idx = np.clip(np.rint(src_idx).astype(np.int64), 0, src_len - 1)
    # Linear interpolation at the non-integer source position gives smoother
    # results than nearest-neighbour when downsampling.
    i0 = np.clip(np.floor(src_idx).astype(np.int64), 0, src_len - 1)
    i1 = np.clip(i0 + 1, 0, src_len - 1)
    frac = (src_idx - np.floor(src_idx)).astype(np.float32)
    out_shape = list(arr.shape)
    out_shape[axis] = out_len
    out = np.zeros(out_shape, dtype=np.float32)
    # Move target axis to front for simpler indexing.
    a = np.moveaxis(arr, axis, 1)  # (other, src, channels)
    res = np.zeros((a.shape[0], out_len, a.shape[2]), dtype=np.float32)
    for t in range(offs.size):
        w = weights[:, t].astype(np.float32)
        v0 = a[:, i0[:, t], :]
        v1 = a[:, i1[:, t], :]
        f = frac[:, t][None, :, None]
        val = v0 * (1.0 - f) + v1 * f
        res += val * w[None, :, None]
    out = np.moveaxis(res, 1, axis)
    return out.astype(np.float32)


def catmull_rom_resize(im: Image.Image, width: int, height: int) -> Image.Image:
    width = max(1, int(width))
    height = max(1, int(height))
    im = im.convert("RGBA")
    if im.size == (width, height):
        return im
    arr = np.asarray(im, dtype=np.float32) / 255.0
    alpha = arr[..., 3:4]
    prem = arr.copy()
    prem[..., :3] *= alpha
    prem = _resample_axis(prem, width, axis=1)
    prem = _resample_axis(prem, height, axis=0)
    a = np.clip(prem[..., 3:4], 0.0, 1.0)
    rgb = np.where(a > 1e-6, prem[..., :3] / np.maximum(a, 1e-6), 0.0)
    out = np.concatenate([np.clip(rgb, 0.0, 1.0), a], axis=-1)
    out = np.clip(out * 255.0 + 0.5, 0, 255).astype(np.uint8)
    return Image.fromarray(out, "RGBA")


# ---------------------------------------------------------------------------
# Blender worker connection
# ---------------------------------------------------------------------------

class BlenderError(RuntimeError):
    pass


class BlenderWorker:
    def __init__(self, blender_exe: str, worker_script: Path, log_dir: Path | None = None):
        self.blender_exe = blender_exe
        self.worker_script = worker_script
        self.log_dir = log_dir
        self.proc = None
        self._q: queue.Queue = queue.Queue()
        self._thread = None
        self._id = 0
        self._lock = threading.Lock()
        self._log_lines = []

    def start(self, timeout=90):
        cfg = load_app_config()
        user_dir = data_root() / "cache" / "blender_user"
        (user_dir / "config").mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["BLENDER_USER_CONFIG"] = str(user_dir / "config")
        env["BLENDER_USER_SCRIPTS"] = str(user_dir / "scripts")
        env["BLENDER_USER_DATAFILES"] = str(user_dir / "datafiles")
        env["BLENDER_USER_EXTENSIONS"] = str(user_dir / "extensions")
        self.proc = subprocess.Popen(
            [self.blender_exe, "--background", "--factory-startup", "--python", str(self.worker_script)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
        )
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()
        msg = self._queue_get(timeout)
        if msg.get("event") != "ready":
            raise BlenderError("worker did not become ready: %r" % (msg,))

    def _reader(self):
        try:
            for line in self.proc.stdout:
                if line.startswith(MARK):
                    try:
                        self._q.put(json.loads(line[len(MARK):]))
                    except json.JSONDecodeError:
                        pass
                else:
                    self._log_lines.append(line.rstrip())
                    if len(self._log_lines) > 500:
                        self._log_lines = self._log_lines[-300:]
        finally:
            self._q.put({"event": "eof"})

    def _queue_get(self, timeout):
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            tail = "\n".join(self._log_lines[-30:])
            raise BlenderError("Blender worker timed out. Last log:\n" + tail)

    def call(self, cmd, payload=None, timeout=600):
        with self._lock:
            self._id += 1
            cid = self._id
            if self.proc is None or self.proc.poll() is not None:
                raise BlenderError("Blender worker is not running")
            self.proc.stdin.write(json.dumps({"id": cid, "cmd": cmd, "payload": payload or {}}) + "\n")
            self.proc.stdin.flush()
            deadline = time.time() + timeout
            while True:
                remaining = max(1.0, deadline - time.time())
                msg = self._queue_get(remaining)
                if msg.get("event") == "eof":
                    raise BlenderError("Blender worker exited:\n" + "\n".join(self._log_lines[-30:]))
                if msg.get("id") != cid:
                    continue
                if not msg.get("ok", False):
                    raise BlenderError(msg.get("error", "worker error"))
                return msg.get("result")

    def stop(self):
        try:
            if self.proc and self.proc.poll() is None:
                self.call("shutdown", timeout=10)
        except Exception:
            pass
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                self.proc.wait(timeout=5)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass

    def tail_log(self, n=30):
        return "\n".join(self._log_lines[-n:])


# ---------------------------------------------------------------------------
# Per-project worker management + render orchestration
# ---------------------------------------------------------------------------

_WORKERS: dict[tuple[str, int], BlenderWorker] = {}
_LOAD_KEYS: dict[tuple[str, int], str] = {}
_WORKER_LOCK = threading.RLock()
_MATERIAL_LOCK = threading.Lock()


def _blender_exe():
    cfg = load_app_config()
    return str(resolve_config_path(cfg.get("blender", "blender.exe")))


def worker_script_path():
    return ROOT / "blender" / "worker.py"


def _glb_texture_overrides(project: dict, damage_layer: str | None = None) -> dict:
    if project.get("sourceKind") != "m3":
        return {}
    out = {}
    for texture in project.get("textures") or []:
        material = texture.get("glb_material") or texture.get("key")
        channels = {}
        for channel in ("diffuse", "normal", "emissive"):
            if channel == "diffuse":
                # M3/GLB also supports independent painted damage layers and
                # auto damage diffuse maps; house colour is applied separately
                # by the M3 material mask below.
                comp = composite_texture(project, texture, house_color_on=False, damage_layer=damage_layer)
                path = str(comp) if comp else channel_path(texture, channel)
            else:
                path = channel_path(texture, channel)
            if path and Path(path).is_file():
                channels[channel] = path
        if material and channels:
            out[str(material)] = channels
    return out


def _glb_house_masks(project: dict) -> dict:
    if project.get("sourceKind") != "m3":
        return {}
    if project.get("houseEnabled", True) is False:
        return {}
    out = {}
    for texture in project.get("textures") or []:
        material = texture.get("glb_material") or texture.get("key")
        path = mask_path(project.get("id", ""), texture.get("key", ""), "house")
        if material and path.is_file():
            out[str(material)] = str(path)
    return out


def parallel_worker_count() -> int:
    cfg = load_app_config().get("render") or {}
    try:
        count = int(cfg.get("parallel_workers", 2))
    except (TypeError, ValueError):
        count = 2
    return max(1, min(8, count))


def get_worker(project: dict, slot: int = 0) -> BlenderWorker:
    pid = project["id"]
    slot = max(0, int(slot))
    key = (pid, slot)
    all_mesh_ids = sorted({m for t in project.get("textures", []) if channel_path(t, "diffuse") for m in t.get("mesh_ids", [])})
    ignored = set(project.get("ignoredMeshes") or [])
    mesh_ids = [m for m in all_mesh_ids if m not in ignored]
    if all_mesh_ids and not mesh_ids:
        raise BlenderError("所有模型部件都被忽略了")
    glb_overrides = _glb_texture_overrides(project)
    glb_house_masks = _glb_house_masks(project)
    load_key = (project.get("sourceKind", "w3x") + "|" + project.get("primaryContainer", "") +
                "|" + project.get("glbFile", "") + "|" + ",".join(mesh_ids) +
                "|" + project.get("vxlFile", "") + "|" + project.get("hvaFile", "") +
                "|" + project.get("turretFile", "") + "|" + project.get("turretHvaFile", "") +
                "|" + project.get("barrelFile", "") + "|" + project.get("barrelHvaFile", "") +
                "|" + str(project.get("m3AutoSplitTurret", True)) +
                "|" + str(project.get("m3HasTurret", False)) +
                "|" + ("hd2d" if project.get("hd2d") else "classic") +
                "|" + str(project.get("hd2dMode", "post")) +
                "|" + _hd2d_post_style(project) +
                "|" + str(project.get("hd2dColorThreshold", 128)) +
                "|" + str(project.get("vxlSmooth", True)) +
                "|" + str(project.get("houseEnabled", True)) +
                "|" + str(project.get("baseScene", "infantry")) + "|" + ",".join(sorted(ignored)) +
                "|" + json.dumps(glb_overrides, sort_keys=True) +
                "|" + json.dumps(glb_house_masks, sort_keys=True) +
                "|" + str(project.get("inputFormat", "")))
    with _WORKER_LOCK:
        if key in _WORKERS and _LOAD_KEYS.get(key) == load_key:
            w = _WORKERS[key]
            if w.proc is not None and w.proc.poll() is None:
                return w
        if key in _WORKERS:
            try:
                _WORKERS[key].stop()
            except Exception:
                pass
        w = BlenderWorker(_blender_exe(), worker_script_path(), data_root() / "logs")
        w.start()
        primary = project.get("primaryContainerFile")
        if not primary:
            raise BlenderError("project has no primary container file")
        work_dir = Path(project["workDir"])
        source_kind = project.get("sourceKind") or "w3x"
        worker_source_kind = "vxl" if source_kind == "vox" else source_kind
        payload = {
            "container_file": str(work_dir / primary),
            "source_kind": worker_source_kind,
            "container_id": project.get("primaryContainer", ""),
            "mesh_ids": mesh_ids,
            "asset_type": str(project.get("assetType") or "").lower(),
            "elevation": 30.0,
            "lighting": (load_app_config().get("lighting") or {}),
            "scene_preset": worker_scene_payload(project.get("baseScene", "infantry")),
        }
        if source_kind == "m3":
            payload["glb_file"] = str(work_dir / project["glbFile"])
            payload["m3_auto_split_turret"] = bool(
                project.get("m3AutoSplitTurret", True) and project.get("m3HasTurret", False)
            )
            payload["glb_texture_overrides"] = glb_overrides
            payload["glb_house_masks"] = glb_house_masks
        elif source_kind in ("vxl", "vox"):
            if source_kind == "vox":
                payload["vxl_file"] = str(work_dir / project["vxlFile"])
            else:
                payload["vxl_file"] = str(Path(project["sourceDir"]) / project["vxlFile"])
            if project.get("hvaFile"):
                payload["hva_file"] = str(Path(project["sourceDir"]) / project["hvaFile"])
            if project.get("turretFile"):
                payload["turret_file"] = str(Path(project["sourceDir"]) / project["turretFile"])
                if project.get("turretHvaFile"):
                    payload["turret_hva_file"] = str(Path(project["sourceDir"]) / project["turretHvaFile"])
            if project.get("barrelFile"):
                payload["barrel_file"] = str(Path(project["sourceDir"]) / project["barrelFile"])
                if project.get("barrelHvaFile"):
                    payload["barrel_hva_file"] = str(Path(project["sourceDir"]) / project["barrelHvaFile"])
            payload["vxl_palette"] = _render_palette(project)
            payload["vxl_smooth"] = bool(project.get("vxlSmooth", True))
            payload["hd2d"] = bool(project.get("hd2d")) and _hd2d_mode(project) == "mesh"
            payload["hd2d_color_threshold"] = int(project.get("hd2dColorThreshold", 128) or 0)
        else:
            payload["w3d_normal_pivots"] = project.get("inputFormat") == "w3d"
        w.call("load", payload, timeout=180)
        _WORKERS[key] = w
        _LOAD_KEYS[key] = load_key
        return w


def close_worker(project_id: str):
    with _WORKER_LOCK:
        workers = []
        for key in list(_WORKERS):
            if key[0] == project_id:
                workers.append(_WORKERS.pop(key, None))
                _LOAD_KEYS.pop(key, None)
    for w in workers:
        if w:
            w.stop()


def close_all_workers():
    with _WORKER_LOCK:
        workers = list(_WORKERS.values())
        _WORKERS.clear()
        _LOAD_KEYS.clear()
    for w in workers:
        w.stop()


def direction_count(project: dict) -> int:
    if project.get("assetType") in ("vehicle", "air"):
        return int(project.get("directions", 32))
    if project.get("assetType") == "infantry":
        return 8
    return 4


def effective_direction_count(project: dict, clip: dict | None = None) -> int:
    """Action-level direction override, otherwise the project default."""
    if clip is not None:
        try:
            dc = int(clip.get("directionCount")) if clip.get("directionCount") is not None else 0
        except (TypeError, ValueError):
            dc = 0
        if dc > 0:
            return dc
    return direction_count(project)


def yaw_offset(project: dict, clip: dict | None = None) -> float:
    if project.get("assetType") == "building":
        base = 0.0
    else:
        base = 90.0
        # SC2 M3/glTF models face +X in Blender while the W3X reference faces
        # +Y, so the M3 stream needs one extra 90° to make direction 1 = ↑.
        if project.get("sourceKind") == "m3":
            base += 90.0
        # VXL/VOX are authored facing down (↓); the worker bakes a 180° root
        # rotation at load so that the model itself (including top/side views)
        # faces up (↑).  The render yaw additionally flips the camera view so
        # that direction 0 / the first SHP frame is up as well.
        if project.get("sourceKind") in ("vxl", "vox"):
            base += 180.0
    # Scene-level yaw: this rotates the camera/light rig, not the model.
    # Model XYZ rotation is sent separately as model_rotation.
    base += float(project.get("sceneRotation", 0.0) or 0.0)
    if clip is not None:
        base += float(clip.get("rotation", 0.0) or 0.0)
    return base


def turret_yaw_offset(project: dict) -> float:
    """Yaw for the separate vehicle/building turret SHP stream.

    RA2Scripts always places the turret at north for frame 0; vehicle turrets
    advance clockwise while building turrets advance counter-clockwise.
    """
    if project.get("sourceKind") in ("vxl", "vox"):
        return 90.0 + 180.0 + float(project.get("sceneRotation", 0.0) or 0.0)
    return yaw_offset(project, None)


def _mat_flags(project: dict) -> dict:
    m = project.get("materials") or {}
    return {"normalMap": bool(m.get("normalMap", True)),
            "specMap": bool(m.get("specMap", True)),
            "emissive": bool(m.get("emissive", True))}


def _render_payload(project, clip, material_map, animation, direction_index, kind,
                    output, source_frame=0, damage_layer=None, extra_canvas=None,
                    house_color_on=True, part="body"):
    cfg = load_app_config()
    pc = project.get("canvas") or {}
    offset_x = pc.get("offsetX", 0.0)
    offset_y = pc.get("offsetY", 0.0)
    offset_z = pc.get("offsetZ", 0.0)
    if clip is not None and clip.get("offsetOverride"):
        offset_x = clip.get("offsetX", 0.0)
        offset_y = clip.get("offsetY", 0.0)
        offset_z = clip.get("offsetZ", 0.0)
    # Project JSON uses camelCase; the worker protocol uses snake_case.
    canvas = {
        "width": int(pc.get("width", 512)),
        "height": int(pc.get("height", 512)),
        "model_scale": float(pc.get("modelScale", 1.0)),
        "offset_x": float(offset_x),
        "offset_y": float(offset_y),
        "offset_z": float(offset_z),
    }
    margin = float(cfg.get("render", {}).get("margin", 1.12))
    ss = int(project.get("supersample", cfg.get("render", {}).get("supersample", 2)))
    if _hd2d_enabled(project) and _hd2d_mode(project) == "mesh" and kind == "body":
        ss = max(4, ss)
    if extra_canvas:
        canvas.update(extra_canvas)
    if part == "turret":
        # Separate SHP turret: fixed 32 headings, frame 0 = ↑.  Vehicles use
        # the same clockwise order as VEH32; buildings use the opposite order
        # specified by RA2Scripts' Turret_B routine.
        direction_count = 32
        index = int(direction_index) % direction_count
        if str(project.get("turretMode") or "vehicle") == "building":
            stored_direction = (direction_count // 2 - index) % direction_count
        else:
            stored_direction = (direction_count // 2 + index) % direction_count
        yaw = turret_yaw_offset(project)
    else:
        direction_count = effective_direction_count(project, clip)
        # Building output is fixed at 4 headings, but its interactive preview
        # can still use 8.  The preview endpoint passes this transient field
        # on a project copy; it is never persisted.
        if clip is None and project.get("_previewDirectionCount"):
            direction_count = int(project["_previewDirectionCount"])
        stored_direction = int(direction_index)
        # RA2Scripts' main entry script rotates infantry by -45 degrees per
        # direction and vehicles (including aircraft) by +45/+11.25, so the two
        # direction streams run in opposite rotational senses.  Direction 0 is
        # the up-facing view for both.  Buildings keep their existing order
        # until compared against a building baseline.
        asset = str(project.get("assetType") or "").lower()
        if asset == "infantry" and direction_count:
            stored_direction = (direction_count // 2 - stored_direction) % direction_count
        elif asset in ("vehicle", "air") and direction_count:
            stored_direction = (direction_count // 2 + stored_direction) % direction_count
        yaw = yaw_offset(project, clip)
    direction = {
        "index": stored_direction,
        "count": direction_count,
        "yaw_offset": yaw,
    }
    model_rotation = [
        float(project.get("modelRotationX", 0.0) or 0.0),
        float(project.get("modelRotationY", 0.0) or 0.0),
        float(project.get("modelRotationZ", 0.0) or 0.0),
    ]
    return {
        "output": str(output), "kind": kind, "canvas": canvas,
        "margin": margin, "supersample": ss,
        "direction": direction, "model_rotation": model_rotation, "materials": _mat_flags(project),
        "material_textures": material_map,
        "animation": animation,
        "house_color": project.get("houseColor", "#7B2FD1"),
        "house_blend": project.get("houseBlend", "multiply"),
        "house_color_on": bool(house_color_on),
        "m3_house_channel": project.get("m3HouseChannel", "A"),
        "vxl_palette": _render_palette(project, house_color_on),
        "vxl_part": part,
        "house_mask_map": _house_mask_map(project),
        "glb_texture_overrides": (
            _glb_texture_overrides(project, damage_layer)
            if project.get("sourceKind") == "m3" else {}
        ),
        "glb_house_masks": _glb_house_masks(project) if project.get("sourceKind") == "m3" else {},
    }


def source_frame_at(project: dict, clip: dict, k: int) -> int:
    start = int(clip.get("sourceStart", 0))
    end = int(clip.get("sourceEnd", start))
    n = max(1, int(clip.get("outputFrames", 1)))
    if n == 1:
        return start
    return int(round(start + (end - start) * k / (n - 1)))


def render_single_raw(project, material_map, clip, direction_index, source_frame, kind, output,
                      damage_layer=None, supersample=None, draft=False, extra_canvas=None,
                      house_color_on=True, apply_outline=True, part="body", worker=None):
    house_color_on = bool(house_color_on and project.get("houseEnabled", True))
    worker = worker or get_worker(project)
    work_dir = Path(project["workDir"])
    anim = None
    if clip:
        if project.get("sourceKind") == "m3":
            anim = {"action": clip.get("id", ""), "frame": int(source_frame)}
        elif project.get("sourceKind") in ("vxl", "vox"):
            anim = {"frame": int(source_frame)}
        elif clip.get("file"):
            anim = {"file": str(work_dir / clip["file"]), "frame": int(source_frame)}
    payload = _render_payload(project, clip, material_map, anim, direction_index, kind, output,
                              source_frame=source_frame, damage_layer=damage_layer,
                              extra_canvas=extra_canvas, house_color_on=house_color_on,
                              part=part)
    if kind == "shadow":
        # The binary shadow pass is rendered at the final mask resolution and
        # thresholded; no Catmull-Rom supersampling is needed for it.
        payload["supersample"] = 1
    elif supersample is not None:
        payload["supersample"] = int(supersample)
    payload["draft"] = bool(draft)
    result = worker.call("render", payload, timeout=600)
    if _hd2d_mode(project) == "post" and kind == "body" and apply_outline:
        normal_path = None
        albedo_path = None
        if _normal_post_style(project):
            normal_path = Path(output).with_name(Path(output).stem + ".normal.png")
            _render_aux_pass(worker, payload, normal_path, "normal_pass")
            albedo_path = Path(output).with_name(Path(output).stem + ".albedo.png")
            _render_aux_pass(worker, payload, albedo_path, "albedo_pass")
        apply_hd2d_postprocess(output, _hd2d_post_style(project), normal_path, albedo_path)
        for aux_path in (normal_path, albedo_path):
            if aux_path is not None:
                try:
                    aux_path.unlink()
                except OSError:
                    pass
    if _hd2d_enabled(project) and kind == "body" and apply_outline:
        apply_hd2d_outline(
            output, _render_palette(project),
            int(project.get("hd2dOutlineWidth", 1) or 1),
            int((project.get("canvas") or {}).get("width", 512)),
        )
    return result


def render_pair_raw(project, material_map, clip, direction_index, source_frame,
                    body_output, shadow_output, damage_layer=None, body_supersample=None,
                    draft=False, extra_canvas=None, house_color_on=True, apply_outline=True,
                    part="body", worker=None):
    """Render body + binary shadow in one worker round-trip for preview caching."""
    house_color_on = bool(house_color_on and project.get("houseEnabled", True))
    worker = worker or get_worker(project)
    work_dir = Path(project["workDir"])
    anim = None
    if clip:
        if project.get("sourceKind") == "m3":
            anim = {"action": clip.get("id", ""), "frame": int(source_frame)}
        elif project.get("sourceKind") in ("vxl", "vox"):
            anim = {"frame": int(source_frame)}
        elif clip.get("file"):
            anim = {"file": str(work_dir / clip["file"]), "frame": int(source_frame)}
    body = _render_payload(
            project, clip, material_map, anim, direction_index, "body", body_output,
            source_frame=source_frame, damage_layer=damage_layer, extra_canvas=extra_canvas,
            house_color_on=house_color_on, part=part,
        )
    shadow = _render_payload(
            project, clip, material_map, anim, direction_index, "shadow", shadow_output,
            source_frame=source_frame, damage_layer=damage_layer, extra_canvas=extra_canvas,
            house_color_on=house_color_on, part=part,
        )
    if body_supersample is not None:
        body["supersample"] = int(body_supersample)
    shadow["supersample"] = 1
    body["draft"] = bool(draft)
    shadow["draft"] = bool(draft)
    result = worker.call("render_pair", {"body": body, "shadow": shadow}, timeout=600)
    if _hd2d_mode(project) == "post" and apply_outline:
        normal_path = None
        albedo_path = None
        if _normal_post_style(project):
            normal_path = Path(body_output).with_name(Path(body_output).stem + ".normal.png")
            _render_aux_pass(worker, body, normal_path, "normal_pass")
            albedo_path = Path(body_output).with_name(Path(body_output).stem + ".albedo.png")
            _render_aux_pass(worker, body, albedo_path, "albedo_pass")
        apply_hd2d_postprocess(body_output, _hd2d_post_style(project), normal_path, albedo_path)
        for aux_path in (normal_path, albedo_path):
            if aux_path is not None:
                try:
                    aux_path.unlink()
                except OSError:
                    pass
    if _hd2d_enabled(project) and apply_outline:
        apply_hd2d_outline(
            body_output, _render_palette(project),
            int(project.get("hd2dOutlineWidth", 1) or 1),
            int((project.get("canvas") or {}).get("width", 512)),
        )
    return result


def render_house_mask(project, clip, direction_index: int, source_frame: int,
                      output, damage_layer=None, part: str = "body", worker=None):
    """Render an unlit screen-space mask of pixels carrying the house overlay."""
    worker = worker or get_worker(project)
    work_dir = Path(project["workDir"])
    anim = None
    if clip:
        if project.get("sourceKind") == "m3":
            anim = {"action": clip.get("id", ""), "frame": int(source_frame)}
        elif project.get("sourceKind") in ("vxl", "vox"):
            anim = {"frame": int(source_frame)}
        elif clip.get("file"):
            anim = {"file": str(work_dir / clip["file"]), "frame": int(source_frame)}
    with _MATERIAL_LOCK:
        mat = build_material_map(project, house_color_on=True, damage_layer=damage_layer)
    payload = _render_payload(
        project, clip, mat, anim, direction_index, "body", output,
        source_frame=source_frame, damage_layer=damage_layer,
        house_color_on=True, part=part,
    )
    payload["house_mask_pass"] = True
    payload["supersample"] = 1
    payload["draft"] = False
    worker.call("render", payload, timeout=600)
    return {"output": str(output)}


def render_top_view(project: dict, clip: dict | None, direction_index: int,
                    source_frame: int, house_on: bool = True,
                    top_span: float | None = None,
                    damage_layer: str | None = None, part: str = "body") -> dict:
    """Render the current pose with an orthographic top camera at the origin.

    The returned metadata describes how a drag in this top-view image maps back
    to the project's stored canvas offsets.  The image is intentionally not
    cached: it is a positioning tool, not part of the animation preview cache.
    """
    house_on = bool(house_on and project.get("houseEnabled", True))
    material_map = build_material_map(project, house_color_on=house_on, damage_layer=damage_layer)
    if not material_map and project.get("sourceKind") not in ("m3", "vxl", "vox"):
        raise BlenderError("没有可渲染的贴图；请检查贴图路径")
    pid = project["id"]
    cache = data_root() / "cache" / "previews" / pid
    cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"top_{direction_index}_{int(source_frame)}_{uuid.uuid4().hex[:8]}.png"
    extra = {"view": "top"}
    if top_span:
        extra["top_span"] = float(top_span)
    result = render_single_raw(
        project, material_map, clip, direction_index, source_frame, "body", out,
        damage_layer=damage_layer, supersample=1, draft=False, extra_canvas=extra,
        house_color_on=house_on, part=part,
    )
    im = Image.open(out).convert("RGBA")
    return {
        "image": _save_base64_png(im),
        "width": im.width,
        "height": im.height,
        "top": result.get("top_view") or {},
    }


def render_side_view(project: dict, clip: dict | None, direction_index: int,
                     source_frame: int, house_on: bool = True,
                     damage_layer: str | None = None, part: str = "body") -> dict:
    """Render the current pose with an orthographic side camera."""
    house_on = bool(house_on and project.get("houseEnabled", True))
    material_map = build_material_map(project, house_color_on=house_on, damage_layer=damage_layer)
    if not material_map and project.get("sourceKind") not in ("m3", "vxl", "vox"):
        raise BlenderError("没有可渲染的贴图；请检查贴图路径")
    pid = project["id"]
    cache = data_root() / "cache" / "previews" / pid
    cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"side_{direction_index}_{int(source_frame)}_{uuid.uuid4().hex[:8]}.png"
    result = render_single_raw(
        project, material_map, clip, direction_index, source_frame, "body", out,
        damage_layer=damage_layer, supersample=1, draft=False,
        extra_canvas={"view": "side"}, house_color_on=house_on,
        apply_outline=False, part=part,
    )
    im = Image.open(out).convert("RGBA")
    return {
        "image": _save_base64_png(im),
        "width": im.width,
        "height": im.height,
        "side": result.get("side_view") or {},
    }


def _save_base64_png(im: Image.Image) -> str:
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def cut_shadow_by_body(shadow: Image.Image, body: Image.Image) -> Image.Image:
    """Cut the model-body silhouette out of a ground shadow frame.

    RA2Scripts assigns a matte-shadow material to the body and removes the
    body pixels from the shadow image; the remaining pixels are only the
    ground shadow.  Subtract the body's camera-space alpha mask from the
    projected shadow mask.
    """
    shadow = shadow.convert("RGBA")
    body = body.convert("RGBA")
    if body.size != shadow.size:
        body = body.resize(shadow.size, Image.Resampling.BILINEAR)
    sa = np.asarray(shadow, dtype=np.float32).copy()
    ba = np.asarray(body, dtype=np.float32)
    a = sa[..., 3] * (1.0 - ba[..., 3] / 255.0)
    sa[..., 0:3] = 0.0
    sa[..., 3] = np.clip(a, 0.0, 255.0)
    return Image.fromarray(np.round(sa).astype(np.uint8), "RGBA")


def binary_shadow_mask(shadow: Image.Image, threshold: int = 64) -> Image.Image:
    """Return a pure on/off shadow: black RGB with alpha 0 or 255.

    The game shadow palette has no soft coverage or intensity; every animated
    shadow pixel is either present or absent.  Thresholding here also removes
    the tiny antialiased fringe from the flattened-geometry EEVEE pass.
    """
    shadow = shadow.convert("RGBA")
    arr = np.asarray(shadow, dtype=np.uint8).copy()
    out = np.zeros_like(arr)
    out[..., 3] = np.where(arr[..., 3] >= int(threshold), 255, 0)
    return Image.fromarray(out, "RGBA")


def preview_layers_payload(layers: dict) -> dict:
    shadow = layers.get("shadow")
    composite = layers["composite"]
    return {
        "image": _save_base64_png(composite),
        "body": _save_base64_png(layers["body"]),
        "shadow": _save_base64_png(shadow) if shadow is not None else None,
        "width": int(layers.get("width", 512)),
        "height": int(layers.get("height", 512)),
        "quality": layers.get("quality", "draft"),
        "include_shadow": bool(layers.get("include_shadow")),
    }


def render_preview_layers(project: dict, clip: dict | None, direction_index: int = 0,
                          source_frame: int = 0, include_shadow: bool = True,
                          house_on: bool = True, damage_layer: str | None = None,
                          quality: str = "draft", part: str = "body") -> dict:
    """Render body, cut shadow and their composite for one preview frame.

    Draft and final differ in resolution/sampling (and shadow sample count),
    but both go through the same base scene, camera, material and cut rules.
    The preview cache stores these separate layers so the UI can show either
    the composite, the body alone, or the shadow frame alone.
    """
    quality = "final" if quality == "final" else "draft"
    house_on = bool(house_on and project.get("houseEnabled", True))
    pid = project["id"]
    cache = data_root() / "cache" / "previews" / pid
    cache.mkdir(parents=True, exist_ok=True)
    tag = (f"{part}_{clip.get('id') if clip else 'main'}_{direction_index}_{source_frame}_"
           f"{int(include_shadow)}_{int(house_on)}_{damage_layer or 'normal'}_{quality}_{uuid.uuid4().hex[:8]}")
    raw_body = cache / f"{tag}_body_raw.png"
    raw_shadow = cache / f"{tag}_shadow_raw.png"
    mat = build_material_map(project, house_color_on=house_on, damage_layer=damage_layer)
    if not mat and project.get("sourceKind") not in ("m3", "vxl", "vox"):
        raise BlenderError("没有可渲染的贴图；请检查贴图路径")
    if include_shadow:
        render_pair_raw(
            project, mat, clip, direction_index, source_frame, raw_body, raw_shadow,
            damage_layer, body_supersample=1 if quality == "draft" else None,
            draft=quality == "draft", house_color_on=house_on, part=part,
        )
    else:
        render_single_raw(project, mat, clip, direction_index, source_frame, "body", raw_body, damage_layer,
        supersample=((4 if _hd2d_enabled(project) and _hd2d_mode(project) == "mesh" else 1) if quality == "draft" else None),
                              draft=quality == "draft", house_color_on=house_on, part=part)
    canvas = project.get("canvas") or {}
    w = int(canvas.get("width", 512))
    h = int(canvas.get("height", 512))
    body_im = Image.open(raw_body)
    if quality == "draft" and body_im.size != (w, h):
        # Draft cache is a low-precision preview; bilinear upscale is orders
        # of magnitude cheaper than the Catmull-Rom kernel used for finals.
        body = body_im.resize((w, h), Image.Resampling.BILINEAR)
    else:
        body = catmull_rom_resize(body_im, w, h)
    shadow = None
    base = body.copy()
    if include_shadow:
        shadow = Image.open(raw_shadow).convert("RGBA")
        if shadow.size != (w, h):
            shadow = shadow.resize((w, h), Image.Resampling.NEAREST)
        if not bool(project.get("fullShadow", project.get("baseScene") == "air")):
            shadow = cut_shadow_by_body(shadow, body)
        shadow = binary_shadow_mask(shadow)
        # Hard black shadow behind the body, matching the final composite.
        base = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        base.alpha_composite(shadow)
        base.alpha_composite(body)
    raw_body.unlink(missing_ok=True)
    if include_shadow:
        raw_shadow.unlink(missing_ok=True)
    return {"body": body, "shadow": shadow, "composite": base, "width": w, "height": h,
            "quality": quality, "include_shadow": bool(include_shadow)}


def preview(project: dict, clip: dict | None, direction_index: int = 0, source_frame: int = 0,
            include_shadow: bool = True, house_on: bool = True, damage_layer: str | None = None,
            quality: str = "draft", part: str = "body"):
    """Backward-compatible wrapper returning the composite preview image."""
    layers = render_preview_layers(project, clip, direction_index, source_frame, include_shadow,
                                   house_on, damage_layer, quality, part=part)
    base = layers["composite"]
    return base, _save_base64_png(base)


def cleanup_project_workers(project_id: str):
    close_worker(project_id)
