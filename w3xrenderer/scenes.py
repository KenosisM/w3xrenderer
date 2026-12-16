from __future__ import annotations

import json
from pathlib import Path

from .core import ROOT

BASE_SCENES_FILE = ROOT / "config" / "base_scenes.json"


def load_base_scene_config() -> dict:
    try:
        data = json.loads(BASE_SCENES_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("scenes"), dict):
            return data
    except Exception:
        pass
    return {"scenes": {}, "camera": {}, "energyScale": 3.0, "lightAngleDeg": 2.0,
            "ambient": [0.0, 0.0, 0.0], "ambientStrength": 0.0, "defaultsByAsset": {}}


def default_scene_for(asset_type: str) -> str:
    cfg = load_base_scene_config()
    mapping = cfg.get("defaultsByAsset") or {}
    scenes = cfg.get("scenes") or {}
    sid = mapping.get(asset_type, "infantry")
    if sid not in scenes:
        sid = "infantry" if "infantry" in scenes else (next(iter(scenes), ""))
    return sid


def defaults_by_asset() -> dict:
    return dict(load_base_scene_config().get("defaultsByAsset") or {})


def scene_ids() -> list[str]:
    return list((load_base_scene_config().get("scenes") or {}).keys())


def get_scene(scene_id: str) -> dict:
    cfg = load_base_scene_config()
    scenes = cfg.get("scenes") or {}
    sid = scene_id if scene_id in scenes else default_scene_for("vehicle")
    scene = dict(scenes.get(sid) or {})
    camera = dict(cfg.get("camera") or {})
    camera.update(scene.get("camera") or {})
    scene["camera"] = camera
    scene["id"] = sid
    scene["energyScale"] = scene.get("energyScale", cfg.get("energyScale", 3.0))
    scene["lightAngleDeg"] = cfg.get("lightAngleDeg", 2.0)
    scene["ambient"] = cfg.get("ambient", [0.0, 0.0, 0.0])
    scene["ambientStrength"] = cfg.get("ambientStrength", 0.0)
    return scene


def list_scenes() -> list[dict]:
    cfg = load_base_scene_config()
    out = []
    for sid, scene in (cfg.get("scenes") or {}).items():
        camera = dict(cfg.get("camera") or {})
        camera.update(scene.get("camera") or {})
        out.append({
            "id": sid,
            "label": scene.get("label", sid),
            "source": scene.get("source", ""),
            "camera": camera,
            "lightCount": len(scene.get("lights") or []),
            "shadowLight": scene.get("shadowLight", ""),
        })
    return out


def worker_scene_payload(scene_id: str) -> dict:
    """Return the camera/light description consumed by blender/worker.py."""
    scene = get_scene(scene_id)
    scale = float(scene.get("energyScale", 3.0))
    lights = []
    shadow_index = 0
    shadow_index_found = False
    for idx, light in enumerate(scene.get("lights") or []):
        energy = float(light.get("multiplier", 1.0)) * scale
        body = bool(light.get("body", True))
        shadow = bool(light.get("shadow", False))
        lights.append({
            "name": light.get("name", "light_%d" % idx),
            "direction": light.get("direction", [0.0, 0.0, 1.0]),
            "energy": energy,
            "body": body,
            "shadow": shadow,
            "angle": float(scene.get("lightAngleDeg", 2.0)),
        })
        if shadow and not shadow_index_found:
            shadow_index = idx
            shadow_index_found = True
    if not shadow_index_found:
        # Fall back to the first body light if a preset forgot the flag.
        shadow_index = 0
    return {
        "id": scene.get("id", scene_id),
        "camera": scene.get("camera") or {},
        "lights": lights,
        "shadow_light": shadow_index,
        "ambient": scene.get("ambient", [0.0, 0.0, 0.0]),
        "ambient_strength": scene.get("ambientStrength", 0.0),
    }
