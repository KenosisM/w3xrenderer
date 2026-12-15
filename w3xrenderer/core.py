from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import xml.etree.ElementTree as ET
import glob
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NS_URI = "uri:ea.com:eala:asset"
NS = "{%s}" % NS_URI
APP_CONFIG_FILE = ROOT / "config" / "app.json"
USER_CONFIG_FILE = ROOT / "config" / "user.json"

IGNORED_COPY_EXTS = {
    ".rar", ".zip", ".7z", ".psd", ".max", ".suo", ".exe", ".dll", ".pdb",
    ".obj", ".fbx", ".blend", ".dcu", ".pas", ".dfm", ".bak", ".log",
}
TEXTURE_EXTS = (".dds", ".png", ".tga", ".jpg", ".jpeg", ".bmp")


def log(msg: str) -> None:
    print("[core] " + msg, flush=True)


def _merge_config(base: dict, patch: dict) -> dict:
    out = dict(base or {})
    for key, value in (patch or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge_config(out[key], value)
        else:
            out[key] = value
    return out


def load_app_config() -> dict:
    """Shipped defaults (config/app.json) plus machine settings (config/user.json)."""
    data: dict = {}
    for path in (APP_CONFIG_FILE, USER_CONFIG_FILE):
        if not path.is_file():
            continue
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(loaded, dict):
            data = _merge_config(data, loaded)
    return data


def save_user_config(patch: dict) -> dict:
    existing: dict = {}
    if USER_CONFIG_FILE.is_file():
        try:
            loaded = json.loads(USER_CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {}
    merged = _merge_config(existing, patch)
    USER_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    USER_CONFIG_FILE.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged


def data_root() -> Path:
    cfg = load_app_config()
    root = Path(cfg.get("data_root", str(ROOT / "data")))
    if not root.is_absolute():
        root = (ROOT / root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def output_root() -> Path:
    cfg = load_app_config()
    root = Path(cfg.get("output_root", "output"))
    if not root.is_absolute():
        root = (ROOT / root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def resolve_config_path(value: str) -> Path:
    p = Path(value)
    return p if p.is_absolute() else (ROOT / p).resolve()


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _float(el, name, default=0.0):
    try:
        return float(el.get(name, default))
    except (TypeError, ValueError):
        return default


def _text(el):
    return (el.text or "").strip()


def project_id_for(source_dir: Path) -> str:
    h = hashlib.sha1(str(source_dir.resolve()).lower().encode("utf-8", "ignore")).hexdigest()[:10]
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", source_dir.name).strip("_")[:40] or "asset"
    return f"{name}_{h}"


def guess_game(source_dir: Path) -> str:
    s = str(source_dir).lower()
    if "wrath of the bald" in s or "kanes" in s or "kane" in s:
        return "cnc3"
    if "tiberian" in s or "twilight" in s or "wtf" in s or "c&c4" in s or "cnc4" in s:
        return "cnc4"
    if "ra3" in s or "uprising" in s or "red alert 3" in s:
        return "ra3"
    return "unknown"


def _copy_ignore(_directory, names):
    out = []
    for n in names:
        p = Path(n)
        if p.suffix.lower() in IGNORED_COPY_EXTS:
            out.append(n)
    return out


def copy_asset_dir(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=_copy_ignore)


def scan_containers(files: list[Path]):
    containers = []
    animations = []
    for file in files:
        try:
            root = ET.parse(file).getroot()
        except ET.ParseError as exc:
            log(f"XML parse failed {file.name}: {exc}")
            continue
        for el in root:
            tag = local_name(el.tag)
            if tag == "W3DContainer":
                sub_count = sum(1 for x in el if local_name(x.tag) == "SubObject")
                containers.append({
                    "file": file.name,
                    "id": el.get("id", ""),
                    "hierarchy": el.get("Hierarchy", ""),
                    "subobjects": sub_count,
                    "has_embedded_meshes": any(local_name(x.tag) == "W3DMesh" for x in root.iter())
                        and any(local_name(x.tag) == "W3DMesh" for x in root.iter()),
                })
            elif tag == "W3DAnimation":
                try:
                    frames = int(el.get("NumFrames", "0"))
                except ValueError:
                    frames = 0
                try:
                    fps = float(el.get("FrameRate", "30"))
                except ValueError:
                    fps = 30.0
                animations.append({
                    "file": file.name,
                    "id": el.get("id", ""),
                    "hierarchy": el.get("Hierarchy", ""),
                    "frames": frames,
                    "fps": fps,
                })
    return containers, animations


def scan_asset_dir(source_dir: Path) -> dict:
    files = sorted(p for p in source_dir.glob("*.w3x") if p.is_file())
    containers, animations = scan_containers(files)
    # has_embedded_meshes must be computed per file, not for the whole file list.
    for c in containers:
        if "has_embedded_meshes" not in c:
            c["has_embedded_meshes"] = False
    # ET parse above sets has_embedded for each container file, but mark clearly.
    for c in containers:
        try:
            root = ET.parse(source_dir / c["file"]).getroot()
            c["has_embedded_meshes"] = any(local_name(x.tag) == "W3DMesh" for x in root.iter())
        except Exception:
            c["has_embedded_meshes"] = False
    return {"containers": containers, "animations": animations, "file_count": len(files)}


def container_score(c: dict) -> int:
    ident = (c.get("id") or "").upper()
    s = 0
    if ident.endswith("_SKN"):
        s += 100
    if ident.endswith("_COL"):
        s += 40
    if "_SKN" in ident:
        s += 50
    if any(x in ident for x in ("_FX", "_LIGHTS", "_LIGHT")):
        s -= 100
    s += 10 * int(c.get("subobjects") or 0)
    return s


def building_container_score(c: dict) -> int:
    """SAGE buildings often split the visual into several render containers.

    RA3's main body is usually ``*_SKN`` while C&C3 factories use a composite
    container (e.g. ``GBWARFAC``) and keep separate SKNs for crane/surface
    parts. Prefer the richest non-helper container, with a modest SKN bonus.
    """
    ident = (c.get("id") or "").upper()
    s = 50 * int(c.get("subobjects") or 0)
    if ident.endswith("_SKN"):
        s += 100
    if "_SKN" in ident:
        s += 20
    if any(x in ident for x in ("_COL", "COLLISION", "_FX", "_LIGHT", "_UPGRADE", "_DOOR", "_HRC")):
        s -= 400
    return s


def choose_primary(containers: list[dict], asset_type: str | None = None) -> dict | None:
    if not containers:
        return None
    if asset_type == "building":
        return max(containers, key=building_container_score)
    return max(containers, key=container_score)


# ---------------------------------------------------------------------------
# Texture lookup
# ---------------------------------------------------------------------------

_tex_index_lock = threading.Lock()
_tex_index_cache: dict[str, dict[str, Path]] = {}


def _dir_index(directory: Path) -> dict[str, Path]:
    key = str(directory.resolve()).lower()
    with _tex_index_lock:
        if key in _tex_index_cache:
            return _tex_index_cache[key]
    index: dict[str, Path] = {}
    if directory.is_dir():
        try:
            for p in directory.iterdir():
                if p.is_file():
                    index.setdefault(p.name.lower(), p)
            # common subdirectories holding textures
            for sub in ("texture", "textures", "dds", "w3x"):
                d2 = directory / sub
                if d2.is_dir():
                    for p in d2.iterdir():
                        if p.is_file():
                            index.setdefault(p.name.lower(), p)
        except OSError:
            pass
    with _tex_index_lock:
        _tex_index_cache[key] = index
    return index


def texture_search_dirs(source_dir: Path, work_dir: Path | None = None) -> list[Path]:
    cfg = load_app_config()
    dirs: list[Path] = []
    for d in ([work_dir, source_dir] if work_dir else [source_dir]):
        if d:
            dirs.append(Path(d))
    for raw in cfg.get("texture_search_dirs", []):
        p = Path(raw)
        if p.is_dir():
            dirs.append(p)
    for pattern in cfg.get("texture_globs", []):
        for raw in glob.glob(pattern):
            p = Path(raw)
            if p.is_dir():
                dirs.append(p)
    # de-dup
    out = []
    seen = set()
    for d in dirs:
        k = str(d).lower()
        if k not in seen:
            seen.add(k)
            out.append(d)
    return out


def find_texture(name: str, dirs: list[Path]) -> Path | None:
    if not name:
        return None
    raw = name.strip().replace("\\", "/")
    if not raw:
        return None
    candidates = [raw]
    base, ext = os.path.splitext(raw)
    if not ext:
        candidates.extend([raw + ".dds", raw + ".png", raw + ".tga"])
        candidates.append(raw + "_D.dds")
    elif raw.lower().endswith(".dds"):
        candidates.append(raw[:-4] + "_D.dds")
    for d in dirs:
        idx = _dir_index(Path(d))
        for cand in candidates:
            p = Path(cand)
            if p.is_absolute() and p.is_file():
                return p
            hit = idx.get(Path(cand).name.lower())
            if hit is not None:
                return hit
        # also allow exact relative subpath
        for cand in candidates:
            p = Path(d) / cand
            if p.is_file():
                return p
    return None


# ---------------------------------------------------------------------------
# MakeSKN / work copy
# ---------------------------------------------------------------------------

def ensure_work_copy(project_id: str, source_dir: Path) -> Path:
    work_dir = data_root() / "cache" / "work" / project_id
    if not work_dir.is_dir():
        copy_asset_dir(source_dir, work_dir)
    return work_dir


def container_has_embedded(work_file: Path) -> bool:
    if not work_file.is_file():
        return False
    try:
        root = ET.parse(work_file).getroot()
    except ET.ParseError:
        return False
    return any(local_name(x.tag) == "W3DMesh" for x in root.iter())


def run_makeskn(work_dir: Path, logs_dir: Path | None = None) -> str:
    cfg = load_app_config()
    exe = resolve_config_path(cfg.get("makeskn_exe", "bin/MakeSKN.exe"))
    if not exe.is_file():
        raise RuntimeError(f"MakeSKN.exe not found: {exe}")
    proc = subprocess.run([str(exe), str(work_dir)], cwd=str(exe.parent),
                          capture_output=True, timeout=1800)
    text = proc.stdout.decode("utf-8", errors="replace") + proc.stderr.decode("utf-8", errors="replace")
    if logs_dir:
        logs_dir.mkdir(parents=True, exist_ok=True)
        (logs_dir / "makeskn.log").write_text(text, encoding="utf-8")
    return text


def prepare_work(project_id: str, source_dir: Path, primary_container_file: str,
                 logs_dir: Path | None = None) -> tuple[Path, list[str]]:
    warnings = []
    work_dir = ensure_work_copy(project_id, source_dir)
    target = work_dir / primary_container_file
    if not target.is_file():
        raise RuntimeError(f"primary container missing in work copy: {target}")
    if container_has_embedded(target):
        warnings.append("MakeSKN skipped: primary container already has embedded meshes")
        return work_dir, warnings
    text = run_makeskn(work_dir, logs_dir)
    if not container_has_embedded(target):
        raise RuntimeError("MakeSKN did not merge meshes into the primary container: " + target.name)
    warnings.append(f"MakeSKN processed work copy ({len(text.splitlines())} log lines)")
    return work_dir, warnings


# ---------------------------------------------------------------------------
# Container material / mesh analysis
# ---------------------------------------------------------------------------

def _texture_constants(mesh_el) -> tuple[str, dict]:
    shader = mesh_el.find(NS + "FXShader")
    if shader is None:
        return "", {}
    constants = {}
    c = shader.find(NS + "Constants")
    if c is not None:
        for entry in c:
            tag = local_name(entry.tag)
            value_el = entry.find(NS + "Value")
            if tag == "Texture":
                constants[entry.get("Name", "")] = _text(value_el) if value_el is not None else ""
    return shader.get("ShaderName", ""), constants


def analyze_container(container_file: Path, primary_id: str, texture_dirs: list[Path]) -> dict:
    root = ET.parse(container_file).getroot()
    by_mesh_id = {}
    for e in root.iter():
        if local_name(e.tag) == "W3DMesh" and e.get("id"):
            by_mesh_id[e.get("id")] = e
    container = None
    for e in root.iter():
        if local_name(e.tag) == "W3DContainer" and e.get("id") == primary_id:
            container = e
            break
    if container is None:
        containers = [e for e in root.iter() if local_name(e.tag) == "W3DContainer"]
        if not containers:
            raise RuntimeError("no W3DContainer in " + str(container_file))
        container = containers[0]

    meshes = []
    texture_map: dict[str, dict] = {}
    for sub in container:
        if local_name(sub.tag) != "SubObject":
            continue
        bone_index = int(sub.get("BoneIndex", "0") or 0)
        sub_id = sub.get("SubObjectID", "")
        # "_FILL" subobjects are alternate/construction shells (e.g.
        # JBBARRACKS_SKN.NEWSKIN_FILL). Rendering them on top of the real
        # body mesh produces z-fighting; the main body is the normal mesh.
        if sub_id.upper().endswith("_FILL"):
            continue
        for ro in sub:
            if local_name(ro.tag) != "RenderObject":
                continue
            for item in ro:
                if local_name(item.tag) != "Mesh" or not _text(item):
                    continue
                mesh_id = _text(item)
                if mesh_id.upper().endswith("_FILL"):
                    continue
                mesh_el = by_mesh_id.get(mesh_id)
                if mesh_el is None:
                    continue
                shader, consts = _texture_constants(mesh_el)

                def tex_of(*names):
                    for n in names:
                        if consts.get(n):
                            return consts[n]
                    return ""

                diffuse_key = tex_of("DiffuseTexture", "DiffuseMap")
                # Legacy/FX-shader body meshes (e.g. RA3 infantry using
                # Infantry.fx) put the diffuse in Texture_0. DefaultW3D
                # meshes with Texture_0 are additive FX and stay excluded.
                if not diffuse_key and shader and "defaultw3d" not in shader.lower():
                    label = (sub_id + " " + mesh_id).upper()
                    if not any(k in label for k in ("FX", "SEARCHLIGHT", "GLOW", "FLARE")):
                        diffuse_key = tex_of("Texture_0", "Texture0", "Texture")
                normal_key = tex_of("NormalMap", "NormalTexture", "BumpMap")
                spec_key = tex_of("SpecMap", "SpecularMap", "SpecTexture")
                emissive_key = tex_of("EmissiveTexture", "EmissiveMap", "GlowTexture", "GlowMap", "IllumMap")
                recolor_key = tex_of("RecolorTexture", "RecolorMap")
                alpha_key = tex_of("AlphaTexture", "OpacityMap")
                # skip obvious additive/FX shader meshes with no diffuse
                if not diffuse_key:
                    # Some FX meshes use Texture_0, handled above. If nothing, skip.
                    continue
                diffuse_path = find_texture(diffuse_key, texture_dirs)
                normal_path = find_texture(normal_key, texture_dirs) if normal_key else None
                spec_path = find_texture(spec_key, texture_dirs) if spec_key else None
                emissive_path = find_texture(emissive_key, texture_dirs) if emissive_key else None
                alpha_path = find_texture(alpha_key, texture_dirs) if alpha_key else None
                recolor_path = None
                if recolor_key and not recolor_key.lower().startswith("hctoberemoved"):
                    recolor_path = find_texture(recolor_key, texture_dirs)

                key = diffuse_key
                entry = texture_map.setdefault(key, {
                    "key": key,
                    "diffuse_name": diffuse_key,
                    "diffuse_path": str(diffuse_path) if diffuse_path else None,
                    "normal_name": normal_key,
                    "normal_path": str(normal_path) if normal_path else "",
                    "spec_name": spec_key,
                    "spec_path": str(spec_path) if spec_path else "",
                    "emissive_name": emissive_key,
                    "emissive_path": str(emissive_path) if emissive_path else "",
                    "alpha_path": str(alpha_path) if alpha_path else "",
                    "recolor_name": recolor_key,
                    "recolor_path": str(recolor_path) if recolor_path else "",
                    "mesh_ids": [],
                    "shader": shader,
                    "geometry_type": mesh_el.get("GeometryType", "Normal"),
                })
                if mesh_id not in entry["mesh_ids"]:
                    entry["mesh_ids"].append(mesh_id)
                meshes.append({
                    "subobject_id": sub_id,
                    "mesh_id": mesh_id,
                    "bone_index": bone_index,
                    "texture_key": key,
                    "shader": shader,
                    "geometry_type": mesh_el.get("GeometryType", "Normal"),
                    "has_diffuse": diffuse_path is not None,
                })
    return {"meshes": meshes, "textures": list(texture_map.values()), "container_id": container.get("id", primary_id),
            "hierarchy": container.get("Hierarchy", "")}


def list_mesh_parts(container_file: Path, primary_id: str) -> list[dict]:
    """List every mesh referenced by the primary container.

    This is intentionally independent of material detection: a part may have
    no diffuse (or be an FX/projectile mesh) and still needs to be ignorable
    from the render tab.
    """
    root = ET.parse(container_file).getroot()
    meshes_by_id = {}
    for e in root.iter():
        if local_name(e.tag) == "W3DMesh" and e.get("id"):
            meshes_by_id[e.get("id")] = e
    container = None
    for e in root.iter():
        if local_name(e.tag) == "W3DContainer" and e.get("id") == primary_id:
            container = e
            break
    if container is None:
        containers = [e for e in root.iter() if local_name(e.tag) == "W3DContainer"]
        if not containers:
            return []
        container = containers[0]
    parts = []
    seen = set()
    for sub in container:
        if local_name(sub.tag) != "SubObject":
            continue
        sub_id = sub.get("SubObjectID", "")
        try:
            bone_index = int(sub.get("BoneIndex", "0") or 0)
        except ValueError:
            bone_index = 0
        for ro in sub:
            if local_name(ro.tag) != "RenderObject":
                continue
            for item in ro:
                if local_name(item.tag) != "Mesh" or not _text(item):
                    continue
                mesh_id = _text(item)
                key = (sub_id, mesh_id)
                if key in seen:
                    continue
                seen.add(key)
                mesh_el = meshes_by_id.get(mesh_id)
                parts.append({
                    "subobject_id": sub_id,
                    "mesh_id": mesh_id,
                    "bone_index": bone_index,
                    "geometry_type": mesh_el.get("GeometryType", "Normal") if mesh_el is not None else "",
                })
    return parts


def texture_png(project_id: str, texture_key: str, path: Path, opaque: bool = False) -> Path:
    """Decode a DDS/image to a cached PNG used by the paint UI and compositor."""
    from PIL import Image
    out_dir = data_root() / "cache" / "textures" / project_id
    out_dir.mkdir(parents=True, exist_ok=True)
    # Channel overrides can point at a different source file under the same
    # texture group key. Include the resolved source path in the cache name
    # so switching sources never returns a stale converted PNG.
    digest = hashlib.sha1(str(path.resolve()).encode("utf-8", "ignore")).hexdigest()[:12]
    suffix = "__opaque" if opaque else ""
    out = out_dir / (re.sub(r"[^A-Za-z0-9_.-]+", "_", texture_key) + "__" + digest + suffix + ".png")
    if out.is_file() and out.stat().st_mtime >= path.stat().st_mtime:
        return out
    im = Image.open(path)
    if im.mode not in ("RGBA", "RGB"):
        im = im.convert("RGBA")
    if im.mode == "RGB":
        im = im.convert("RGBA")
    if opaque:
        im.putalpha(255)
    im.save(out)
    return out
