from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

from . import m3 as m3src
from . import palette as pal
from . import textures as texsrc
from . import vox as voxsrc
from . import vxl as vxlsrc
from . import w3d as w3dsrc
from .scenes import default_scene_for, scene_ids
from .core import (
    ROOT, analyze_container, choose_primary, container_score, data_root, find_texture,
    guess_game, load_app_config, prepare_work, project_id_for, scan_asset_dir,
    resolve_config_path, texture_search_dirs,
)
from .sequence import order_clips

MAPPING_FILE = ROOT / "config" / "action_mapping.json"
DIRECTION_OVERRIDES = [1, 4, 8, 16, 32, 64, 128]


def _vxl_palettes(base_palette, house: str):
    """Return (render base, render palette, SHP palette) for VXL/VOX."""
    base = [[int(v) for v in c[:3]] for c in base_palette[:256]]
    render = [[int(v) for v in c[:3]] for c in base]
    pal.apply_house_ramp(render, house, clear_reserved=False)
    shp = pal.palette_empty()
    pal.apply_house_ramp(shp, house)
    return base, render, shp


def _sidecar_vxl_file(source_dir: Path, stem: str, suffix: str) -> Path | None:
    wanted = (stem + suffix).lower()
    try:
        for item in source_dir.iterdir():
            if item.is_file() and item.name.lower() == wanted:
                return item
    except OSError:
        return None
    return None


def _vxl_turret_sidecars(source_dir: Path, stem: str):
    turret = _sidecar_vxl_file(source_dir, stem, "tur.vxl")
    barrel = _sidecar_vxl_file(source_dir, stem, "barl.vxl") if turret is not None else None
    turret_hva = _sidecar_vxl_file(source_dir, stem, "tur.hva") if turret is not None else None
    barrel_hva = _sidecar_vxl_file(source_dir, stem, "barl.hva") if barrel is not None else None
    return turret, turret_hva, barrel, barrel_hva


def _configured_unit_palette() -> list[list[int]]:
    cfg = load_app_config()
    configured = str(cfg.get("vxl_palette") or "").strip()
    if configured:
        try:
            path = resolve_config_path(configured)
            if path.is_file():
                return pal.read_pal(path)
        except Exception:
            pass
    return pal.palette_empty()


def palette_fixed_auto(project: dict) -> bool:
    """Engine rule: turret-bearing assets need the fixed Unit palette."""
    if project.get("turretFile"):
        return True
    return bool(
        project.get("sourceKind") == "m3"
        and project.get("m3HasTurret")
        and project.get("m3AutoSplitTurret")
    )


def palette_fixed_mode(project: dict) -> str:
    palette = project.get("palette") or {}
    mode = palette.get("fixedMode")
    if mode in ("auto", "on", "off"):
        return mode
    auto = palette_fixed_auto(project)
    # Older projects only have the effective "fixed" boolean.  A fixed
    # palette that is not explained by the turret rule stays a manual lock.
    return "on" if palette.get("fixed") and not auto else "auto"


def sync_palette_fixed(project: dict, reset_colors: bool = False) -> None:
    palette = project.setdefault("palette", {})
    mode = palette_fixed_mode(project)
    auto = palette_fixed_auto(project)
    effective = (mode == "on") or (mode == "auto" and auto)
    palette["fixedMode"] = mode
    palette["fixed"] = effective
    if not reset_colors:
        return
    if effective:
        palette["colors"] = pal.fixed_turret_palette(_configured_unit_palette())
        palette["houseBase"] = pal.TURRET_HOUSE_COLOR
        project["houseColor"] = pal.TURRET_HOUSE_COLOR
    else:
        colors = palette.get("colors") or pal.palette_empty()
        pal.apply_house_ramp(
            colors,
            project.get("houseColor", "#7B2FD1"),
            clear_reserved=project.get("sourceKind") not in ("vxl", "vox"),
        )
        palette["colors"] = colors
        palette["houseBase"] = project.get("houseColor", "#7B2FD1")


def _snap_rotation(value: float, mode: str) -> float:
    v = max(-360.0, min(360.0, float(value)))
    if mode == "snap45":
        v = float(round(v / 45.0) * 45.0)
    return v


# ---------------------------------------------------------------------------
# Settings files
# ---------------------------------------------------------------------------

def load_app_config_safe() -> dict:
    return load_app_config()


def load_mapping_rules() -> dict:
    if MAPPING_FILE.is_file():
        try:
            data = json.loads(MAPPING_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("rules"), dict):
                if not isinstance(data.get("ignoreAnimations"), list):
                    data["ignoreAnimations"] = []
                return data
        except Exception:
            pass
    return {"version": 1, "ignoreAnimations": [],
            "rules": {"vehicle": [], "infantry": [], "building": []}}


def save_mapping_rules(data: dict) -> None:
    if not isinstance(data, dict) or not isinstance(data.get("rules"), dict):
        raise ValueError("mapping rules must be {version, rules:{vehicle:[],infantry:[],building:[]}}")
    if "ignoreAnimations" in data:
        raw = data.get("ignoreAnimations")
        if not isinstance(raw, list):
            raise ValueError("ignoreAnimations must be a list of patterns")
        data["ignoreAnimations"] = [str(x).strip() for x in raw if str(x).strip()]
    MAPPING_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def auto_action_type(asset_type: str, animation_id: str, file_name: str, rules: dict | None = None) -> str:
    if asset_type == "building":
        return ""
    rule_asset = "vehicle" if asset_type == "air" else asset_type
    rules = rules or load_mapping_rules().get("rules", {})
    hay = f"{animation_id} {file_name}".lower()
    for rule in rules.get(rule_asset, []):
        pat = (rule.get("pattern") or "").strip()
        action = (rule.get("action") or "").strip()
        if not pat or not action:
            continue
        try:
            if re.search(pat, hay, flags=re.IGNORECASE):
                return action
        except re.error:
            if pat.lower() in hay:
                return action
    return ""


# ---------------------------------------------------------------------------
# Project persistence
# ---------------------------------------------------------------------------

def project_dir(project_id: str) -> Path:
    p = data_root() / "projects" / project_id
    p.mkdir(parents=True, exist_ok=True)
    return p


def save_project(project: dict) -> None:
    project["updatedAt"] = time.time()
    path = project_dir(project["id"]) / "project.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_project(project_id: str) -> dict:
    path = project_dir(project_id) / "project.json"
    if not path.is_file():
        raise FileNotFoundError("project not found: " + project_id)
    project = json.loads(path.read_text(encoding="utf-8"))
    # Older M3/GLB projects were created before embedded material images were
    # extracted.  Materialize them once so the paint tab can expose them.
    if project.get("sourceKind") == "m3" and not project.get("textures"):
        try:
            glb = Path(project["workDir"]) / project["glbFile"]
            if glb.is_file():
                project["textures"] = m3src.read_glb_material_textures(
                    glb, extract_dir=Path(project["workDir"]) / "textures",
                )
                save_project(project)
        except Exception:
            pass
    if (project.get("sourceKind") == "m3"
            and project.get("inputFormat") == "glb"
            and int(project.get("textureExtractionVersion", 1) or 1) < 2):
        try:
            glb = Path(project["workDir"]) / project["glbFile"]
            if glb.is_file():
                fresh = m3src.read_glb_material_textures(
                    glb, extract_dir=Path(project["workDir"]) / "textures",
                )
                fresh_by_key = {str(t.get("key")): t for t in fresh}
                for old in project.get("textures") or []:
                    new = fresh_by_key.get(str(old.get("key")))
                    if not new:
                        continue
                    for field in (
                        "diffuse_name", "diffuse_path", "normal_name", "normal_path",
                        "spec_name", "spec_path", "emissive_name", "emissive_path",
                        "glb_material", "manual_channels",
                    ):
                        if field in new:
                            old[field] = new[field]
                project["textureExtractionVersion"] = 2
                save_project(project)
        except Exception:
            pass
    if project.get("sourceKind") == "m3":
        try:
            texsrc.ensure_m3_house_masks(project)
        except Exception:
            pass
    return project


def exists(project_id: str) -> bool:
    return (project_dir(project_id) / "project.json").is_file()


def list_projects() -> list[dict]:
    root = data_root() / "projects"
    out = []
    if root.is_dir():
        for d in sorted(root.iterdir()):
            p = d / "project.json"
            if p.is_file():
                try:
                    j = json.loads(p.read_text(encoding="utf-8"))
                    out.append({
                        "id": j.get("id"), "name": j.get("name"), "assetType": j.get("assetType"),
                        "game": j.get("game"), "sourceDir": j.get("sourceDir"),
                        "updatedAt": j.get("updatedAt", 0),
                    })
                except Exception:
                    pass
    out.sort(key=lambda x: x.get("updatedAt", 0), reverse=True)
    return out


# ---------------------------------------------------------------------------
# Project creation
# ---------------------------------------------------------------------------

def _is_matched(anim: dict, primary: dict) -> bool:
    return bool(anim.get("hierarchy")) and anim.get("hierarchy") == primary.get("hierarchy")


def _m3_idle_index(animations: list[dict]) -> int | None:
    names = [str(a.get("name") or "").lower() for a in animations]
    for exact in ("stand_full", "stand", "idle_full", "idle"):
        if exact in names:
            return names.index(exact)
    for i, name in enumerate(names):
        if name.startswith("stand") and not any(tok in name for tok in ("start", "work", "morph")):
            return i
    return None


def _create_m3_project(source_dir: Path, asset_type: str, name: str | None, cfg: dict,
                       pid: str, container_file: str | None, base_scene: str | None,
                       direct_glb: bool = False) -> dict:
    files = m3src.find_glb_files(source_dir) if direct_glb else m3src.find_m3_files(source_dir)
    if not files:
        raise RuntimeError(("no .glb file found in " if direct_glb else "no .m3 file found in ")
                           + str(source_dir))
    primary_file = None
    if container_file:
        wanted = Path(container_file).name.lower()
        primary_file = next((f for f in files if f.name.lower() == wanted), None)
        if primary_file is None:
            raise RuntimeError("selected source file was not found: " + container_file)
    if primary_file is None:
        same_name = next((f for f in files if f.stem.lower() == source_dir.name.lower()), None)
        primary_file = same_name or files[0]
    stem = primary_file.stem
    work_dir = data_root() / "cache" / "work" / pid
    m3_dir = work_dir / ("glb" if direct_glb else "m3")
    m3_dir.mkdir(parents=True, exist_ok=True)
    glb_rel = m3_dir.relative_to(work_dir) / (stem + ".glb")
    glb_path = work_dir / glb_rel
    if direct_glb:
        shutil.copy2(primary_file, glb_path)
    else:
        texture_dir = m3src.texture_dir_for(source_dir)
        m3src.convert_m3(primary_file, glb_path, texture_dir=texture_dir)
    animations = m3src.read_glb_animations(glb_path)
    turret_bones = m3src.read_glb_turret_bones(glb_path)
    has_turret = bool(turret_bones)
    textures = m3src.read_glb_material_textures(glb_path, extract_dir=work_dir / "textures")
    containers = [
        {"id": f.stem, "file": f.name, "hierarchy": f.stem}
        for f in files
    ]
    idle_index = _m3_idle_index(animations)
    clips = []
    for i, anim in enumerate(animations):
        frames = max(1, int(anim["frames"]))
        is_idle = i == idle_index
        clips.append({
            "uid": "m3::%s::%s" % (stem, anim["name"]),
            "file": primary_file.name,
            "id": anim["name"],
            "hierarchy": stem,
            "frames": frames,
            "fps": float(anim.get("fps", 30.0)),
            "matched": True,
            "enabled": is_idle,
            "actionType": "",
            "manualActionType": False,
            "sourceStart": 0,
            "sourceEnd": max(0, frames - 1),
            "outputFrames": 1 if is_idle else frames,
            "rotation": 0.0,
            "directionCount": None,
            "offsetOverride": False,
            "offsetX": 0,
            "offsetY": 0,
            "offsetZ": 0,
            "m3Idle": is_idle,
        })

    house = pal.TURRET_HOUSE_COLOR if has_turret else cfg.get("defaults", {}).get("houseColor", "#7B2FD1")
    if base_scene not in scene_ids():
        base_scene = default_scene_for(asset_type)
    if has_turret:
        palette = pal.fixed_turret_palette(_configured_unit_palette())
    else:
        palette = pal.palette_empty()
        pal.apply_house_ramp(palette, house)
    directions = int(cfg.get("defaults", {}).get("directions", {}).get(asset_type, 32))
    project = {
        "schemaVersion": 1,
        "id": pid,
        "name": name or source_dir.name,
        "sourceDir": str(source_dir),
        "workDir": str(work_dir),
        "assetType": asset_type,
        "game": "glb" if direct_glb else "sc2",
        "inputFormat": "glb" if direct_glb else "m3",
        "sourceKind": "m3",
        "m3File": "" if direct_glb else primary_file.name,
        "glbFile": glb_rel.as_posix(),
        "m3HouseChannel": "A",
        "primaryContainer": stem,
        "primaryContainerFile": primary_file.name,
        "containers": containers,
        "animations": [
            {"id": a["name"], "file": primary_file.name, "hierarchy": stem,
             "frames": max(1, int(a["frames"])), "fps": float(a.get("fps", 30.0))}
            for a in animations
        ],
        "clips": clips,
        "textures": textures,
        "manualTextures": bool(direct_glb),
        "textureExtractionVersion": 2,
        "ignoredMeshes": [],
        "masks": {},
        "canvas": {"width": 512, "height": 512, "lockRatio": True, "modelScale": 1.0,
                   "offsetX": 0, "offsetY": 0, "offsetZ": 0},
        "houseColor": house,
        "houseBlend": "add",
        "m3HouseBlendMigrated": True,
        "m3AutoFitCamera": True,
        "m3HasTurret": has_turret,
        "m3AutoSplitTurret": True,
        "m3TurretBones": turret_bones,
        "turretMode": "building" if asset_type == "building" else "vehicle",
        "baseScene": base_scene,
        "fullShadow": asset_type == "air",
        "sceneRotation": float(cfg.get("defaults", {}).get("sceneRotation", 0.0)),
        "rotationMode": cfg.get("defaults", {}).get("rotationMode", "free"),
        "materials": {"normalMap": True, "specMap": True, "emissive": True},
        "directions": directions,
        "supersample": int(cfg.get("render", {}).get("supersample", 2)),
        "building": {"kind": "normal", "workAnimations": []},
        "palette": {
            "colors": palette,
            "houseBase": house,
            "extracted": False,
            "fixed": has_turret,
        },
        "output": {"baseName": stem, "includeShadows": True},
        "warnings": [],
        "createdAt": time.time(),
        "updatedAt": time.time(),
    }
    save_project(project)
    return project


def _find_vxl_files(source_dir: Path) -> list[Path]:
    return sorted(
        [p for p in source_dir.iterdir() if p.is_file() and p.suffix.lower() == ".vxl"],
        key=lambda p: p.name.lower(),
    )


def _find_vox_files(source_dir: Path) -> list[Path]:
    return sorted(
        [p for p in source_dir.iterdir() if p.is_file() and p.suffix.lower() == ".vox"],
        key=lambda p: p.name.lower(),
    )


def _create_vox_project(source_dir: Path, asset_type: str, name: str | None, cfg: dict,
                        pid: str, container_file: str | None, base_scene: str | None) -> dict:
    files = _find_vox_files(source_dir)
    if not files:
        raise RuntimeError("no .vox file found in " + str(source_dir))
    primary_file = None
    if container_file:
        wanted = Path(container_file).name.lower()
        primary_file = next((f for f in files if f.name.lower() == wanted), None)
        if primary_file is None:
            raise RuntimeError("selected .vox file was not found: " + container_file)
    if primary_file is None:
        same_name = next((f for f in files if f.stem.lower() == source_dir.name.lower()), None)
        primary_file = same_name or files[0]
    stem = primary_file.stem
    house = cfg.get("defaults", {}).get("houseColor", "#7B2FD1")
    configured = str(cfg.get("vxl_palette") or "").strip()
    palette_path = resolve_config_path(configured) if configured else None
    if palette_path is None or not palette_path.is_file():
        raise RuntimeError(
            "VOX 需要目标色盘文件：请在设置里指定 vxl_palette（例如 unittem.pal）"
        )
    palette = pal.read_pal(palette_path)
    vxl_base_palette, render_palette, shp_palette = _vxl_palettes(palette, house)
    vox_data = voxsrc.parse_vox(primary_file)
    converted = voxsrc.vox_to_sections(vox_data, render_palette)
    sections = converted.get("sections") or []
    if not sections:
        raise RuntimeError("VOX 里没有可转换的体素：" + str(primary_file))
    work_dir = data_root() / "cache" / "work" / pid
    vxl_rel = Path("vox") / (stem + ".vxl")
    vxl_path = work_dir / vxl_rel
    vxlsrc.write_vxl(vxl_path, sections, palette=render_palette)

    if asset_type == "air" and "air" in scene_ids():
        base_scene = "air"
    elif "vxl" in scene_ids():
        base_scene = "vxl"
    elif base_scene not in scene_ids():
        base_scene = default_scene_for(asset_type)
    directions = int(cfg.get("defaults", {}).get("directions", {}).get(asset_type, 32))
    containers = [{"id": f.stem, "file": f.name, "hierarchy": f.stem} for f in files]
    clip = {
        "uid": "vox::%s::Model" % stem,
        "file": primary_file.name,
        "id": "Model",
        "hierarchy": stem,
        "frames": 1,
        "fps": 30.0,
        "matched": True,
        "enabled": True,
        "actionType": "",
        "manualActionType": False,
        "sourceStart": 0,
        "sourceEnd": 0,
        "outputFrames": 1,
        "rotation": 0.0,
        "directionCount": None,
        "offsetOverride": False,
        "offsetX": 0,
        "offsetY": 0,
    }
    warnings = list(converted.get("bad") or [])
    project = {
        "schemaVersion": 1,
        "id": pid,
        "name": name or source_dir.name,
        "sourceDir": str(source_dir),
        "workDir": str(work_dir),
        "assetType": asset_type,
        "game": "vox",
        "sourceKind": "vox",
        "voxFile": primary_file.name,
        "vxlFile": vxl_rel.as_posix(),
        "vxlPalette": str(palette_path),
        "vxlBasePalette": vxl_base_palette,
        "vxlRenderPalette": render_palette,
        "primaryContainer": stem,
        "primaryContainerFile": primary_file.name,
        "containers": containers,
        "animations": [{"id": "Model", "file": primary_file.name, "hierarchy": stem,
                        "frames": 1, "fps": 30.0}],
        "clips": [clip],
        "textures": [],
        "ignoredMeshes": [],
        "masks": {},
        "canvas": {"width": 512, "height": 512, "lockRatio": True, "modelScale": 1.0,
                   "offsetX": 0, "offsetY": 0, "offsetZ": 0},
        "houseColor": house,
        "houseBlend": "add",
        "hd2d": False,
        "hd2dOutlineWidth": 1,
        "hd2dColorThreshold": 128,
        "hd2dMode": "post",
        "hd2dPostStyle": "bil9_50_detail",
        "vxlSmooth": True,
        "baseScene": base_scene,
        "fullShadow": asset_type == "air",
        "sceneRotation": float(cfg.get("defaults", {}).get("sceneRotation", 0.0)),
        "vxlDefaultRotationMigrated": True,
        "rotationMode": cfg.get("defaults", {}).get("rotationMode", "free"),
        "materials": {"normalMap": True, "specMap": True, "emissive": True},
        "directions": directions,
        "supersample": int(cfg.get("render", {}).get("supersample", 2)),
        "building": {"kind": "normal", "workAnimations": []},
        "palette": {"colors": shp_palette, "houseBase": house, "extracted": False},
        "output": {"baseName": stem, "includeShadows": True},
        "warnings": warnings,
        "createdAt": time.time(),
        "updatedAt": time.time(),
    }
    save_project(project)
    return project


def _create_vxl_project(source_dir: Path, asset_type: str, name: str | None, cfg: dict,
                        pid: str, container_file: str | None, base_scene: str | None) -> dict:
    files = _find_vxl_files(source_dir)
    if not files:
        raise RuntimeError("no .vxl file found in " + str(source_dir))
    primary_file = None
    if container_file:
        wanted = Path(container_file).name.lower()
        primary_file = next((f for f in files if f.name.lower() == wanted), None)
        if primary_file is None:
            raise RuntimeError("selected .vxl file was not found: " + container_file)
    if primary_file is None:
        same_name = next((f for f in files if f.stem.lower() == source_dir.name.lower()), None)
        primary_file = same_name or files[0]
    stem = primary_file.stem
    vxl_data = vxlsrc.read_vxl(primary_file)
    hva_file = vxlsrc.find_hva_for(primary_file)
    hva_data = vxlsrc.read_hva(hva_file) if hva_file is not None else None
    frames = max(1, int(hva_data["frames"])) if hva_data else 1
    turret_file, turret_hva, barrel_file, barrel_hva = _vxl_turret_sidecars(source_dir, stem)

    house = cfg.get("defaults", {}).get("houseColor", "#7B2FD1")
    configured = str(cfg.get("vxl_palette") or "").strip()
    palette_path = resolve_config_path(configured) if configured else None
    if palette_path is None or not palette_path.is_file():
        embedded = vxl_data.get("embedded_palette") or b""
        if any(embedded):
            # Some VXL tools embed a 6-bit 256-colour palette.  The sample
            # assets leave it zeroed; when present it is a useful fallback to
            # an explicitly configured .pal file.
            palette = []
            for i in range(256):
                palette.append([pal.clamp8(embedded[i * 3] * 255 / 63),
                                pal.clamp8(embedded[i * 3 + 1] * 255 / 63),
                                pal.clamp8(embedded[i * 3 + 2] * 255 / 63)])
        else:
            raise RuntimeError(
                "VXL 需要色盘文件：请在设置里指定 vxl_palette（例如 unittem.pal）"
            )
    else:
        palette = pal.read_pal(palette_path)
    if turret_file is not None:
        house = pal.TURRET_HOUSE_COLOR
        vxl_base_palette = [list(c) for c in palette][:256]
        render_palette = pal.fixed_turret_palette(palette)
        shp_palette = [list(c) for c in render_palette]
    else:
        vxl_base_palette, render_palette, shp_palette = _vxl_palettes(palette, house)

    if asset_type == "air" and "air" in scene_ids():
        base_scene = "air"
    elif "vxl" in scene_ids():
        base_scene = "vxl"
    elif base_scene not in scene_ids():
        base_scene = default_scene_for(asset_type)
    directions = int(cfg.get("defaults", {}).get("directions", {}).get(asset_type, 32))
    containers = [{"id": f.stem, "file": f.name, "hierarchy": f.stem} for f in files]
    clip_id = "HVA" if hva_data else "Model"
    clip = {
        "uid": "vxl::%s::%s" % (stem, clip_id),
        "file": hva_file.name if hva_file is not None else primary_file.name,
        "id": clip_id,
        "hierarchy": stem,
        "frames": frames,
        "fps": 30.0,
        "matched": True,
        "enabled": True,
        "actionType": "",
        "manualActionType": False,
        "sourceStart": 0,
        "sourceEnd": frames - 1,
        "outputFrames": frames,
        "rotation": 0.0,
        "directionCount": None,
        "offsetOverride": False,
        "offsetX": 0,
        "offsetY": 0,
    }
    work_dir = data_root() / "cache" / "work" / pid
    work_dir.mkdir(parents=True, exist_ok=True)
    project = {
        "schemaVersion": 1,
        "id": pid,
        "name": name or source_dir.name,
        "sourceDir": str(source_dir),
        "workDir": str(work_dir),
        "assetType": asset_type,
        "game": "ra2",
        "sourceKind": "vxl",
        "vxlFile": primary_file.name,
        "hvaFile": hva_file.name if hva_file is not None else "",
        "hvaFrames": frames,
        "turretFile": turret_file.name if turret_file is not None else "",
        "turretHvaFile": turret_hva.name if turret_hva is not None else "",
        "barrelFile": barrel_file.name if barrel_file is not None else "",
        "barrelHvaFile": barrel_hva.name if barrel_hva is not None else "",
        "turretMode": "building" if asset_type == "building" else "vehicle",
        "vxlPalette": str(palette_path) if palette_path is not None else "",
        "vxlBasePalette": vxl_base_palette,
        "vxlRenderPalette": render_palette,
        "primaryContainer": stem,
        "primaryContainerFile": primary_file.name,
        "containers": containers,
        "animations": [{"id": clip_id, "file": clip["file"], "hierarchy": stem,
                        "frames": frames, "fps": 30.0}],
        "clips": [clip],
        "textures": [],
        "ignoredMeshes": [],
        "masks": {},
        "canvas": {"width": 512, "height": 512, "lockRatio": True, "modelScale": 1.0,
                   "offsetX": 0, "offsetY": 0, "offsetZ": 0},
        "houseColor": house,
        "houseBlend": "add",
        "hd2d": False,
        "hd2dOutlineWidth": 1,
        "hd2dColorThreshold": 128,
        "hd2dMode": "post",
        "hd2dPostStyle": "bil9_50_detail",
        "vxlSmooth": True,
        "baseScene": base_scene,
        "fullShadow": asset_type == "air",
        "sceneRotation": float(cfg.get("defaults", {}).get("sceneRotation", 0.0)),
        "vxlDefaultRotationMigrated": True,
        "rotationMode": cfg.get("defaults", {}).get("rotationMode", "free"),
        "materials": {"normalMap": True, "specMap": True, "emissive": True},
        "directions": directions,
        "supersample": int(cfg.get("render", {}).get("supersample", 2)),
        "building": {"kind": "normal", "workAnimations": []},
        "palette": {"colors": shp_palette, "houseBase": house, "extracted": False,
                    "fixed": turret_file is not None},
        "output": {"baseName": stem, "includeShadows": True},
        "warnings": [],
        "createdAt": time.time(),
        "updatedAt": time.time(),
    }
    save_project(project)
    return project


def create_project(source_dir: Path, asset_type: str, name: str | None = None,
                   container_file: str | None = None, container_id: str | None = None,
                   base_scene: str | None = None) -> dict:
    source_dir = source_dir.resolve()
    if not source_dir.is_dir():
        raise ValueError("source directory not found: " + str(source_dir))
    if asset_type not in ("vehicle", "infantry", "building", "air"):
        raise ValueError("assetType must be vehicle/infantry/building/air")
    cfg = load_app_config()
    pid = project_id_for(source_dir)
    m3_files = m3src.find_m3_files(source_dir)
    glb_files = m3src.find_glb_files(source_dir)
    w3d_files = w3dsrc.find_w3d_files(source_dir)
    vxl_files = _find_vxl_files(source_dir)
    vox_files = _find_vox_files(source_dir)
    has_w3x = any(p.is_file() and p.suffix.lower() == ".w3x" for p in source_dir.iterdir())
    if glb_files and (
        (container_file and Path(container_file).suffix.lower() == ".glb")
        or (not has_w3x and not m3_files and not vxl_files and not vox_files
            and not (container_file and Path(container_file).suffix.lower() in (".m3", ".vxl", ".vox")))
    ):
        return _create_m3_project(
            source_dir, asset_type, name, cfg, pid,
            container_file if container_file and Path(container_file).suffix.lower() == ".glb" else None,
            base_scene, direct_glb=True,
        )
    if vox_files and (
        (container_file and Path(container_file).suffix.lower() == ".vox")
        or (not has_w3x and not m3_files and not vxl_files)
    ):
        return _create_vox_project(source_dir, asset_type, name, cfg, pid, container_file, base_scene)
    if vxl_files and (
        (container_file and Path(container_file).suffix.lower() == ".vxl")
        or (not has_w3x and not m3_files)
    ):
        return _create_vxl_project(source_dir, asset_type, name, cfg, pid, container_file, base_scene)
    if m3_files and ((container_file and Path(container_file).suffix.lower() == ".m3") or not has_w3x):
        return _create_m3_project(source_dir, asset_type, name, cfg, pid, container_file, base_scene)
    use_w3d = bool(w3d_files) and (
        (container_file and Path(container_file).suffix.lower() == ".w3d")
        or (not has_w3x and not m3_files and not glb_files and not vxl_files and not vox_files)
    )
    scan_source = source_dir
    warnings = []
    input_format = "w3x"
    if use_w3d:
        converted_dir = data_root() / "cache" / "w3d_convert" / pid
        if converted_dir.exists():
            shutil.rmtree(converted_dir, ignore_errors=True)
        converted_dir.mkdir(parents=True, exist_ok=True)
        w3dsrc.convert_w3d_directory(source_dir, converted_dir)
        scan_source = converted_dir
        input_format = "w3d"
        warnings.append("W3D files converted to W3X for the W3X render path")
        if container_file and Path(container_file).suffix.lower() == ".w3d":
            container_file = Path(container_file).with_suffix(".w3x").name
    scan = scan_asset_dir(scan_source)
    primary = None
    if container_id or container_file:
        for c in scan["containers"]:
            if container_id and c.get("id") != container_id:
                continue
            if container_file and c.get("file") != container_file:
                continue
            primary = c
            break
        if primary is None:
            raise RuntimeError("selected container was not found in scan")
    if primary is None:
        primary = choose_primary(scan["containers"], asset_type)
    if primary is None:
        raise RuntimeError("no W3DContainer found in " + str(source_dir))

    # Preprocess/copy into a project-private work directory.
    logs_dir = project_dir(pid)
    work_dir, prep_warnings = prepare_work(
        pid, scan_source, primary["file"], logs_dir=logs_dir,
    )
    warnings.extend(prep_warnings)
    work_file = work_dir / primary["file"]
    dirs = texture_search_dirs(source_dir, work_dir)
    analysis = analyze_container(work_file, primary["id"], dirs)

    textures = analysis["textures"]
    # Only textures with a readable diffuse can be rendered.
    for t in textures:
        t["key"] = t["key"]
    rules = load_mapping_rules()
    animations = scan["animations"]
    clips = []
    for anim in animations:
        matched = _is_matched(anim, primary)
        action = auto_action_type(asset_type, anim["id"], anim["file"], rules.get("rules", {}))
        clip = {
            "uid": anim["file"] + "::" + anim["id"],
            "file": anim["file"],
            "id": anim["id"],
            "hierarchy": anim["hierarchy"],
            "frames": int(anim["frames"]),
            "fps": float(anim["fps"]),
            "matched": matched,
            "enabled": False,
            "actionType": action,
            "manualActionType": False,
            "sourceStart": 0,
            "sourceEnd": max(0, int(anim["frames"]) - 1),
            "outputFrames": max(1, int(anim["frames"])),
            "rotation": 0.0,
            "directionCount": None,
            "offsetOverride": False,
            "offsetX": 0,
            "offsetY": 0,
            "offsetZ": 0,
        }
        clips.append(clip)
    # Start with a single enabled idle clip as a safe default. Everything
    # else is opt-in, so a newly scanned asset cannot accidentally queue a
    # huge multi-action export.
    if asset_type != "building":
        idle = next((c for c in clips if c["matched"] and (c["actionType"] or "").lower() in ("stand", "idle", "idle1", "ready")), None)
        if idle is not None:
            idle["enabled"] = True
            idle["outputFrames"] = 1

    house = cfg.get("defaults", {}).get("houseColor", "#7B2FD1")
    if base_scene not in scene_ids():
        base_scene = default_scene_for(asset_type)
    palette = pal.palette_empty()
    pal.apply_house_ramp(palette, house)
    directions = int(cfg.get("defaults", {}).get("directions", {}).get(asset_type, 32))

    project = {
        "schemaVersion": 1,
        "id": pid,
        "name": name or source_dir.name,
        "sourceDir": str(source_dir),
        "workDir": str(work_dir),
        "assetType": asset_type,
        "sourceKind": "w3x",
        "game": "cnc_gen" if use_w3d else guess_game(source_dir),
        "inputFormat": input_format,
        "primaryContainer": primary["id"],
        "primaryContainerFile": primary["file"],
        "containers": scan["containers"],
        "animations": animations,
        "clips": clips,
        "textures": textures,
        "ignoredMeshes": [],
        "masks": {},
        "canvas": {"width": 512, "height": 512, "lockRatio": True, "modelScale": 1.0,
                   "offsetX": 0, "offsetY": 0, "offsetZ": 0},
        "houseColor": house,
        "houseBlend": "multiply",
        "baseScene": base_scene,
        "fullShadow": asset_type == "air",
        "sceneRotation": float(cfg.get("defaults", {}).get("sceneRotation", 0.0)),
        "rotationMode": cfg.get("defaults", {}).get("rotationMode", "free"),
        "materials": {"normalMap": True, "specMap": True, "emissive": True},
        "directions": directions,
        "supersample": int(cfg.get("render", {}).get("supersample", 2)),
        "building": {"kind": "normal", "workAnimations": []},
        "palette": {
            "colors": palette,
            "houseBase": house,
            "extracted": False,
        },
        "output": {"baseName": primary["id"] or source_dir.name, "includeShadows": True},
        "warnings": warnings,
        "createdAt": time.time(),
        "updatedAt": time.time(),
    }
    save_project(project)
    return project


# ---------------------------------------------------------------------------
# Project operations
# ---------------------------------------------------------------------------

def get_clip(project: dict, uid: str | None) -> dict | None:
    if not uid:
        return None
    for c in project.get("clips", []):
        if c.get("uid") == uid:
            return c
    return None


def ordered_clips(project: dict) -> list[dict]:
    asset = project.get("assetType")
    clips = [c for c in project.get("clips", []) if c.get("enabled")]
    return order_clips(clips, asset)


def idle_clip(project: dict) -> dict | None:
    """Pick the clip used for palette extraction (the idle/stand clip)."""
    clips = list(project.get("clips", []))
    if not clips:
        return None
    if project.get("sourceKind") == "m3":
        for clip in clips:
            if clip.get("m3Idle"):
                return clip
    def rank(c):
        a = (c.get("actionType") or "").lower()
        if a in ("stand", "idle", "idle1", "ready"):
            r = 0
        elif c.get("enabled") and c.get("matched"):
            r = 1
        elif c.get("matched"):
            r = 2
        else:
            r = 3
        return (r, c.get("file", ""), c.get("id", ""))
    return min(clips, key=rank)


def normalize_project(project: dict) -> dict:
    """Apply light normalization/invariants after edits."""
    asset = project.get("assetType")
    if asset == "air" and "air" in scene_ids():
        project["baseScene"] = "air"
    elif project.get("sourceKind") in ("vxl", "vox") and "vxl" in scene_ids():
        project["baseScene"] = "vxl"
    if project.get("baseScene") not in scene_ids():
        project["baseScene"] = default_scene_for(asset or "vehicle")
    # Full-shadow is part of the SHP type contract, not a per-project
    # toggle: aircraft keep their full projection; every other type has
    # the body cut out of the ground shadow.
    project["fullShadow"] = asset == "air"
    dirs_allowed = [8, 32, 64, 128] if asset in ("vehicle", "air") else ([8] if asset == "infantry" else [4])
    d = int(project.get("directions", dirs_allowed[0]))
    if d not in dirs_allowed:
        d = dirs_allowed[0]
    project["directions"] = d
    mode = project.get("rotationMode")
    if mode not in ("free", "snap45"):
        mode = "free"
    project["rotationMode"] = mode
    # Old development projects used "modelRotation" as a global 45-degree
    # default. That was not the intended behavior; migrate to an explicit
    # scene rotation that starts at zero.
    project.pop("modelRotation", None)
    project["sceneRotation"] = _snap_rotation(project.get("sceneRotation", 0.0), mode)
    project.pop("sceneRotationX", None)
    project.pop("sceneRotationY", None)
    # Free XYZ rotation of the model itself; independent of sceneRotation.
    for key in ("modelRotationX", "modelRotationY", "modelRotationZ"):
        project[key] = _snap_rotation(project.get(key, 0.0), mode)
    if (project.get("sourceKind") in ("vxl", "vox")
            and not project.get("vxlDefaultRotationMigrated")):
        # Older VXL/VOX projects saved a 180° global offset as compensation for
        # the old downward default.  The loader now bakes the correct default
        # orientation, so remove that legacy compensation once.  A user can
        # still set 180° again afterwards; the migration flag prevents repeat.
        if abs((float(project.get("sceneRotation") or 0.0) % 360.0) - 180.0) < 1e-6:
            project["sceneRotation"] = 0.0
        project["vxlDefaultRotationMigrated"] = True
    if project.get("sourceKind") == "m3" and not project.get("m3AutoFitCamera"):
        # The old M3 camera auto-fit was removed together with the VXL
        # original-size camera change.  Restore fit framing for M3 and undo a
        # legacy slider value that was pushed up only to compensate for the
        # fixed camera (carrier.m3 was sitting at the old 16x maximum).
        canvas = project.setdefault("canvas", {})
        if float(canvas.get("modelScale", 1.0) or 1.0) >= 8.0:
            canvas["modelScale"] = 1.0
        project["m3AutoFitCamera"] = True
    if project.get("sourceKind") == "m3":
        project["m3AutoSplitTurret"] = bool(project.get("m3AutoSplitTurret", True))
        glb_rel = str(project.get("glbFile") or "")
        turret_bones = []
        if glb_rel:
            try:
                turret_bones = m3src.read_glb_turret_bones(Path(project["workDir"]) / glb_rel)
            except Exception:
                turret_bones = []
        project["m3HasTurret"] = bool(turret_bones)
        project["m3TurretBones"] = turret_bones
        mode = project.get("turretMode")
        if mode not in ("vehicle", "building"):
            mode = "building" if project.get("assetType") == "building" else "vehicle"
        project["turretMode"] = mode
        # The fixed Unit palette is an explicit mode (auto/on/off).  Keep the
        # existing palette colors here; the mode endpoint re-syncs them when
        # the user overrides the automatic turret rule.
        if not isinstance(project.get("palette"), dict):
            project["palette"] = {"colors": pal.palette_empty(), "houseBase": project.get("houseColor", "#7B2FD1")}
    ignored = project.get("ignoredMeshes")
    if not isinstance(ignored, list):
        ignored = []
    project["ignoredMeshes"] = list(dict.fromkeys(str(x) for x in ignored if x))
    blend = str(project.get("houseBlend") or "multiply").lower()
    house = project.get("houseColor", "#7B2FD1")
    project["houseEnabled"] = bool(project.get("houseEnabled", True))
    if project.get("sourceKind") == "m3":
        if not project.get("m3HouseBlendMigrated"):
            if blend in ("", "multiply"):
                blend = "add"
            project["m3HouseBlendMigrated"] = True
        project["houseBlend"] = blend if blend in ("multiply", "color", "add") else "add"
        sync_palette_fixed(project)
    elif project.get("sourceKind") in ("vxl", "vox"):
        project["houseBlend"] = blend if blend in ("multiply", "color", "add") else "add"
        house = project.get("houseColor", "#7B2FD1")
        project["houseEnabled"] = bool(project.get("houseEnabled", True))
        if not project.get("vxlRenderPalette") or len(project.get("vxlRenderPalette") or []) < 256:
            render = [list(c) for c in (project.get("palette", {}).get("colors") or [])][:256]
            if len(render) < 256:
                render = pal.palette_empty()
            base = None
            source_path = str(project.get("vxlPalette") or "").strip()
            if source_path:
                try:
                    pth = Path(source_path)
                    if pth.is_file():
                        base = pal.read_pal(pth)
                except Exception:
                    base = None
            if base is None or len(base) < 256:
                base = [list(c) for c in render]
            project["vxlRenderPalette"] = [list(c) for c in render]
            project["vxlBasePalette"] = [list(c) for c in base][:256]
            custom = pal.palette_empty()
            pal.apply_house_ramp(custom, house)
            project["palette"] = {"colors": custom, "houseBase": house, "extracted": False}
        pal.apply_house_ramp(project["vxlRenderPalette"], house, clear_reserved=False)
        project["hd2d"] = bool(project.get("hd2d", False))
        width = int(project.get("hd2dOutlineWidth", 1) or 1)
        project["hd2dOutlineWidth"] = max(1, min(2, width))
        threshold = int(project.get("hd2dColorThreshold", 128) or 0)
        project["hd2dColorThreshold"] = max(0, min(160, threshold))
        project["hd2dMode"] = project.get("hd2dMode") if project.get("hd2dMode") in ("post", "mesh") else "post"
        project["hd2dPostStyle"] = project.get("hd2dPostStyle") if project.get("hd2dPostStyle") in ("bil9_50_detail", "detail_enhance", "detail_contrast", "normal_surface") else "bil9_50_detail"
        project["vxlSmooth"] = bool(project.get("vxlSmooth", True))
        if project.get("sourceKind") == "vxl":
            source_dir = Path(project.get("sourceDir") or "")
            stem = Path(str(project.get("vxlFile") or "")).stem
            if source_dir.is_dir() and stem:
                turret, turret_hva, barrel, barrel_hva = _vxl_turret_sidecars(source_dir, stem)
                project["turretFile"] = turret.name if turret is not None else ""
                project["turretHvaFile"] = turret_hva.name if turret_hva is not None else ""
                project["barrelFile"] = barrel.name if barrel is not None else ""
                project["barrelHvaFile"] = barrel_hva.name if barrel_hva is not None else ""
            mode = project.get("turretMode")
            if mode not in ("vehicle", "building"):
                mode = "building" if project.get("assetType") == "building" else "vehicle"
            project["turretMode"] = mode
            if project.get("turretFile"):
                house = pal.TURRET_HOUSE_COLOR
                project["houseColor"] = house
                base = (project.get("vxlBasePalette")
                        or project.get("vxlRenderPalette")
                        or (project.get("palette") or {}).get("colors"))
                fixed = pal.fixed_turret_palette(base)
                project["vxlRenderPalette"] = [list(c) for c in fixed]
                project["palette"] = {
                    "colors": [list(c) for c in fixed],
                    "houseBase": house,
                    "extracted": False,
                    "fixed": True,
                }
            elif isinstance(project.get("palette"), dict):
                project["palette"].pop("fixed", None)
    else:
        project["houseBlend"] = blend if blend in ("multiply", "color") else "multiply"
    if project.get("sourceKind") == "m3":
        channel = str(project.get("m3HouseChannel") or "A").strip().upper()
        project["m3HouseChannel"] = channel if channel in ("A", "R", "G", "B", "OFF") else "A"
    for clip in project.get("clips", []):
        max_end = max(0, int(clip.get("frames", 1)) - 1)
        clip["sourceStart"] = max(0, min(int(clip.get("sourceStart", 0)), max_end))
        clip["sourceEnd"] = max(clip["sourceStart"], min(int(clip.get("sourceEnd", max_end)), max_end))
        clip["outputFrames"] = max(1, min(10000, int(clip.get("outputFrames", 1))))
        clip["rotation"] = _snap_rotation(clip.get("rotation", 0.0), mode)
        dc = clip.get("directionCount")
        try:
            dc = int(dc) if dc is not None else None
        except (TypeError, ValueError):
            dc = None
        clip["directionCount"] = dc if dc in DIRECTION_OVERRIDES else None
        clip["offsetOverride"] = bool(clip.get("offsetOverride", False))
        clip["offsetX"] = max(-4096, min(4096, int(clip.get("offsetX", 0))))
        clip["offsetY"] = max(-4096, min(4096, int(clip.get("offsetY", 0))))
        clip["offsetZ"] = max(-4096.0, min(4096.0, float(clip.get("offsetZ", 0) or 0)))
        sequence_dir = str(clip.get("sequenceDir") or "").upper()
        clip["sequenceDir"] = sequence_dir if sequence_dir in ("N", "NE", "E", "SE", "S", "SW", "W", "NW") else None
    project.setdefault("canvas", {})
    for k, v in {"width": 512, "height": 512, "modelScale": 1.0, "offsetX": 0, "offsetY": 0, "offsetZ": 0.0}.items():
        project["canvas"].setdefault(k, v)
    project["canvas"]["width"] = max(16, min(2048, int(project["canvas"]["width"])))
    project["canvas"]["height"] = max(16, min(2048, int(project["canvas"]["height"])))
    project["canvas"]["modelScale"] = max(0.2, min(64.0, float(project["canvas"]["modelScale"])))
    project["canvas"]["offsetX"] = int(project["canvas"].get("offsetX", 0))
    project["canvas"]["offsetY"] = int(project["canvas"].get("offsetY", 0))
    project["canvas"]["offsetZ"] = max(-4096.0, min(4096.0, float(project["canvas"].get("offsetZ", 0) or 0)))
    if asset == "building":
        # Building frame layouts (6/8 frames) always include shadow slots.
        project.setdefault("output", {})["includeShadows"] = True
    return project
