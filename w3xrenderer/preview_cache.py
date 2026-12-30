from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
from pathlib import Path

from . import rendering
from . import textures as tex

# A small delay after the last selection/state change before a background
# cache round starts. This keeps slider drags from launching a full animation
# render for every intermediate state.
CACHE_DELAY_SEC = 0.65


class PreviewCacheTarget:
    def __init__(self, project_id: str, key: str, clip_uid: str, direction: int,
                 house_on: bool, total: int):
        self.project_id = project_id
        self.key = key
        self.clip_uid = clip_uid
        self.direction = direction
        self.house_on = house_on
        self.total = max(0, total)
        self.progress = 0
        self.done = False
        self.cancelled = False
        self.error = None
        self.frames: dict[int, dict] = {}
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.thread: threading.Thread | None = None
        self.started_at = time.time()

    def status(self) -> dict:
        with self.lock:
            return {
                "active": True,
                "key": self.key,
                "clipUid": self.clip_uid,
                "direction": self.direction,
                "houseOn": self.house_on,
                "progress": self.progress,
                "total": self.total,
                "done": self.done,
                "cancelled": self.cancelled,
                "error": self.error,
            }


_LOCK = threading.RLock()
_TARGETS: dict[str, PreviewCacheTarget] = {}


def _mask_digest(project: dict) -> str:
    items = []
    try:
        layers = tex.layers_for_project(project)
        for texture in project.get("textures", []):
            for layer in layers:
                path = tex.mask_path(project["id"], texture["key"], layer)
                if path.is_file():
                    st = path.stat()
                    items.append((texture["key"], layer, st.st_mtime_ns, st.st_size))
            for layer in ("light", "heavy"):
                damage = tex.damage_diffuse_path(texture, layer)
                if damage and Path(damage).is_file():
                    st = Path(damage).stat()
                    items.append((texture["key"], "diffuse_" + layer, st.st_mtime_ns, st.st_size))
    except Exception:
        pass
    return hashlib.sha1(json.dumps(items, sort_keys=True).encode("utf-8")).hexdigest()


def _cache_key(project: dict, clip: dict, direction: int, house_on: bool) -> str:
    clip_fields = (
        "uid", "id", "file", "frames", "sourceStart", "sourceEnd", "outputFrames",
        "rotation", "directionCount", "hierarchy", "actionType",
        "offsetOverride", "offsetX", "offsetY", "offsetZ",
    )
    fields = {
        "cacheVersion": 2,
        "id": project.get("id"),
        "updatedAt": project.get("updatedAt"),
        "workDir": project.get("workDir"),
        "primaryContainer": project.get("primaryContainer"),
        "assetType": project.get("assetType"),
        "baseScene": project.get("baseScene"),
        "fullShadow": project.get("fullShadow"),
        "sceneRotation": project.get("sceneRotation"),
        "modelRotationX": project.get("modelRotationX"),
        "modelRotationY": project.get("modelRotationY"),
        "modelRotationZ": project.get("modelRotationZ"),
        "rotationMode": project.get("rotationMode"),
        "houseColor": project.get("houseColor"),
        "houseEnabled": project.get("houseEnabled", True),
        "houseBlend": project.get("houseBlend"),
        "materials": project.get("materials"),
        "canvas": project.get("canvas"),
        "building": project.get("building"),
        "output": project.get("output"),
        "supersample": project.get("supersample"),
        "hd2d": project.get("hd2d"),
        "hd2dMode": project.get("hd2dMode"),
        "hd2dPostStyle": project.get("hd2dPostStyle"),
        "hd2dOutlineWidth": project.get("hd2dOutlineWidth"),
        "hd2dColorThreshold": project.get("hd2dColorThreshold"),
        "vxlSmooth": project.get("vxlSmooth", True),
        "ignoredMeshes": project.get("ignoredMeshes"),
        "masks": _mask_digest(project),
        "clip": {k: clip.get(k) for k in clip_fields},
        "direction": int(direction),
        "houseOn": bool(house_on),
    }
    return hashlib.sha1(json.dumps(fields, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _run_target(target: PreviewCacheTarget, project: dict, clip: dict, direction: int,
                house_on: bool):
    if target.cancel.wait(CACHE_DELAY_SEC):
        with target.lock:
            target.cancelled = True
            target.done = True
        return
    start = max(0, int(clip.get("sourceStart", 0)))
    end = max(start, int(clip.get("sourceEnd", start)))
    total = max(0, end - start + 1)
    with target.lock:
        target.total = total
    for sf in range(start, end + 1):
        if target.cancel.is_set():
            with target.lock:
                target.cancelled = True
                target.done = True
            return
        with target.lock:
            if sf in target.frames:
                target.progress += 1
                continue
        try:
            layers = rendering.render_preview_layers(
                project, clip, direction, sf, project.get("sourceKind") not in ("vxl", "vox"),
                house_on, None, quality="draft"
            )
            data = rendering.preview_layers_payload(layers)
        except Exception as exc:
            with target.lock:
                target.error = str(exc)
                target.done = True
                target.cancelled = True
            return
        with target.lock:
            if target.cancel.is_set():
                target.cancelled = True
                target.done = True
                return
            target.frames[sf] = data
            target.progress += 1
    with target.lock:
        target.done = True


def ensure(project: dict, clip: dict | None, direction: int, house_on: bool) -> PreviewCacheTarget | None:
    """Return the active cache target for a draft clip preview.

    If the clip/direction/project state changed, the previous background round
    is cancelled and a new one is started after a short debounce. The current
    frame can still be rendered on demand while the cache fills.
    """
    if not clip or project.get("assetType") == "building":
        return None
    pid = project["id"]
    key = _cache_key(project, clip, direction, house_on)
    start = max(0, int(clip.get("sourceStart", 0)))
    end = max(start, int(clip.get("sourceEnd", start)))
    with _LOCK:
        target = _TARGETS.get(pid)
        if target is not None and target.key == key:
            return target
        if target is not None:
            target.cancel.set()
        target = PreviewCacheTarget(pid, key, clip.get("uid") or "", int(direction),
                                    bool(house_on), end - start + 1)
        _TARGETS[pid] = target
        snapshot_project = copy.deepcopy(project)
        snapshot_clip = copy.deepcopy(clip)
        thread = threading.Thread(
            target=_run_target,
            args=(target, snapshot_project, snapshot_clip, int(direction), bool(house_on)),
            daemon=True,
            name="preview-cache-%s" % pid,
        )
        target.thread = thread
        thread.start()
        return target


def get_frame(target: PreviewCacheTarget | None, source_frame: int) -> dict | None:
    if target is None:
        return None
    with target.lock:
        return target.frames.get(int(source_frame))


def store_frame(target: PreviewCacheTarget | None, source_frame: int, data: dict):
    if target is None:
        return
    with target.lock:
        if target.cancel.is_set():
            return
        target.frames.setdefault(int(source_frame), data)


def status(project_id: str) -> dict:
    with _LOCK:
        target = _TARGETS.get(project_id)
    if target is None:
        return {"active": False}
    return target.status()


def cancel(project_id: str):
    with _LOCK:
        target = _TARGETS.pop(project_id, None)
    if target is not None:
        target.cancel.set()


def cancel_all():
    with _LOCK:
        targets = list(_TARGETS.values())
        _TARGETS.clear()
    for target in targets:
        target.cancel.set()
