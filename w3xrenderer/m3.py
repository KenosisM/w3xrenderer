from __future__ import annotations

import json
import struct
import subprocess
import base64
from pathlib import Path

from .core import load_app_config, resolve_config_path


class M3Error(RuntimeError):
    pass


def find_m3_files(source_dir: Path) -> list[Path]:
    return sorted(
        (p for p in Path(source_dir).iterdir() if p.is_file() and p.suffix.lower() == ".m3"),
        key=lambda p: p.name.lower(),
    )


def find_glb_files(source_dir: Path) -> list[Path]:
    return sorted(
        (p for p in Path(source_dir).iterdir() if p.is_file() and p.suffix.lower() == ".glb"),
        key=lambda p: p.name.lower(),
    )


def find_texture_dir(source_dir: Path) -> Path | None:
    """Find the SC2 asset-root Textures folder without a broad disk search."""
    cur = Path(source_dir).resolve()
    for parent in (cur, *cur.parents):
        candidate = parent / "Textures"
        if candidate.is_dir():
            return candidate
    return None


def texture_dir_for(source_dir: Path) -> Path | None:
    """Use the configured SC2 texture root, or auto-detect an ancestor Textures."""
    cfg = load_app_config()
    raw = str(cfg.get("m3_texture_dir") or "").strip().strip('"')
    if raw:
        path = resolve_config_path(raw)
        if not path.is_dir():
            raise M3Error("SC2 texture directory not found: " + str(path))
        return path
    return find_texture_dir(source_dir)


def m3_to_glb_exe() -> Path:
    cfg = load_app_config()
    raw = str(cfg.get("m3_to_glb_exe") or "bin/m3-to-glb/m3-to-glb.exe").strip()
    exe = resolve_config_path(raw)
    if not exe.is_file():
        raise M3Error("m3-to-glb.exe not found: " + str(exe))
    return exe


def convert_m3(source: Path, output: Path, exe: Path | None = None,
               texture_dir: Path | None = None) -> str:
    source = Path(source)
    output = Path(output)
    if not source.is_file():
        raise M3Error("M3 file not found: " + str(source))
    exe = Path(exe) if exe is not None else m3_to_glb_exe()
    output.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(exe), str(source), "-o", str(output), "--no-fx"]
    if texture_dir and Path(texture_dir).is_dir():
        cmd += ["-t", str(texture_dir)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode not in (0, None):
        detail = (proc.stdout or "").strip() or (proc.stderr or "").strip()
        raise M3Error("m3-to-glb failed: " + (detail[-1500:] or str(source)))
    if not output.is_file() or output.stat().st_size < 12:
        raise M3Error("m3-to-glb did not create a GLB: " + str(output))
    return (proc.stdout or "").strip()


def _glb_json(path: Path) -> dict:
    data = Path(path).read_bytes()
    if len(data) < 20 or data[:4] != b"glTF":
        raise M3Error("not a GLB file: " + str(path))
    offset = 12
    while offset + 8 <= len(data):
        length, chunk_type = struct.unpack_from("<I4s", data, offset)
        offset += 8
        chunk = data[offset:offset + length]
        offset += length
        if chunk_type == b"JSON":
            return json.loads(chunk.rstrip(b"\x00").decode("utf-8"))
    raise M3Error("GLB has no JSON chunk: " + str(path))


def _glb_chunks(path: Path) -> tuple[dict, bytes]:
    data = Path(path).read_bytes()
    if len(data) < 20 or data[:4] != b"glTF":
        raise M3Error("not a GLB file: " + str(path))
    offset = 12
    doc = None
    binary = b""
    while offset + 8 <= len(data):
        length, chunk_type = struct.unpack_from("<I4s", data, offset)
        offset += 8
        chunk = data[offset:offset + length]
        offset += length
        if chunk_type == b"JSON":
            doc = json.loads(chunk.rstrip(b"\x00").decode("utf-8"))
        elif chunk_type == b"BIN\x00":
            binary = chunk
    if doc is None:
        raise M3Error("GLB has no JSON chunk: " + str(path))
    return doc, binary


def _mime_ext(mime: str) -> str:
    mime = (mime or "").lower()
    if "dds" in mime:
        return ".dds"
    if "jpeg" in mime or "jpg" in mime:
        return ".jpg"
    if "webp" in mime:
        return ".webp"
    if "ktx" in mime:
        return ".ktx2"
    return ".png"


def extract_glb_images(path: Path, out_dir: Path | None) -> dict[int, str]:
    """Extract embedded GLB images to files so the paint UI can display/edit them."""
    doc, binary = _glb_chunks(Path(path))
    images = doc.get("images") or []
    views = doc.get("bufferViews") or []
    out = {}
    for index, image in enumerate(images):
        if not isinstance(image, dict):
            continue
        uri = str(image.get("uri") or "")
        if uri and not uri.startswith("data:"):
            candidate = Path(path).parent / uri
            if candidate.is_file():
                out[index] = str(candidate)
                continue
        try:
            if uri.startswith("data:"):
                raw = base64.b64decode(uri.split(",", 1)[1])
            else:
                view = views[int(image["bufferView"])]
                start = int(view.get("byteOffset", 0) or 0)
                length = int(view.get("byteLength", 0) or 0)
                raw = binary[start:start + length]
        except (IndexError, KeyError, TypeError, ValueError):
            continue
        if not raw:
            continue
        if out_dir is not None:
            out_dir = Path(out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            name = str(image.get("name") or "")
            stem = Path(name).stem if name else ("image_%d" % index)
            target = out_dir / (stem + _mime_ext(str(image.get("mimeType") or "")))
            # Always materialize the current GLB's bytes.  Direct GLB files
            # can share names like Image_0 across several models; keeping the
            # first stale file made the live preview replace the embedded
            # texture with another model's atlas.
            target.write_bytes(raw)
            out[index] = str(target)
    return out


def read_glb_animations(path: Path) -> list[dict]:
    doc = _glb_json(Path(path))
    accessors = doc.get("accessors") or []
    animations = []
    for i, anim in enumerate(doc.get("animations") or []):
        max_time = 0.0
        for sampler in anim.get("samplers") or []:
            try:
                acc = accessors[int(sampler.get("input"))]
            except (IndexError, TypeError, ValueError):
                continue
            bounds = acc.get("max")
            if bounds:
                try:
                    max_time = max(max_time, float(bounds[0]))
                except (TypeError, ValueError, IndexError):
                    pass
        frames = max(1, int(round(max_time * 30.0)) + 1)
        animations.append({
            "name": str(anim.get("name") or ("animation_%02d" % i)),
            "frames": frames,
            "fps": 30.0,
            "seconds": max_time,
        })
    return animations


def read_glb_turret_bones(path: Path) -> list[str]:
    """Return bone/node names belonging to the topmost ``*turret*`` subtree."""
    doc = _glb_json(Path(path))
    nodes = doc.get("nodes") or []
    children = {}
    parent = {}
    for i, node in enumerate(nodes):
        for child in node.get("children") or []:
            children.setdefault(i, []).append(int(child))
            parent[int(child)] = i

    def ancestors(i: int):
        seen = set()
        cur = parent.get(i)
        while cur is not None and cur not in seen:
            seen.add(cur)
            yield cur
            cur = parent.get(cur)

    roots = []
    for i, node in enumerate(nodes):
        name = str(node.get("name") or "").lower()
        if "turret" not in name:
            continue
        if any("turret" in str(nodes[a].get("name") or "").lower() for a in ancestors(i)):
            continue
        roots.append(i)
    if not roots:
        return []
    selected = set()
    stack = list(roots)
    while stack:
        i = stack.pop()
        if i in selected:
            continue
        selected.add(i)
        stack.extend(children.get(i) or [])
    return sorted(str(nodes[i].get("name") or i) for i in selected)


def read_glb_material_textures(path: Path, extract_dir: Path | None = None) -> list[dict]:
    """List glTF materials as manual texture-override entries.

    Direct GLB input cannot rely on SC2 texture-directory auto lookup; these
    entries let the workbench show each material's diffuse/normal/emissive
    channel and accept a manually selected file.
    """
    doc = _glb_json(Path(path))
    images = doc.get("images") or []
    textures = doc.get("textures") or []
    extracted = extract_glb_images(Path(path), extract_dir) if extract_dir is not None else {}

    def image_name_for(texture_info):
        if not isinstance(texture_info, dict):
            return ""
        try:
            source = int(textures[int(texture_info.get("index"))].get("source"))
            image = images[source]
        except (IndexError, TypeError, ValueError, KeyError):
            return ""
        name = str(image.get("name") or image.get("uri") or "")
        return Path(name).name if name else ("image_%d" % source)

    def image_path_for(texture_info):
        if not isinstance(texture_info, dict):
            return ""
        try:
            source = int(textures[int(texture_info.get("index"))].get("source"))
            if source in extracted:
                return extracted[source]
        except (IndexError, TypeError, ValueError, KeyError):
            pass
        return ""

    entries = []
    used = set()
    for i, material in enumerate(doc.get("materials") or []):
        name = str(material.get("name") or ("material_%d" % i))
        key = name
        suffix = 2
        while key in used:
            key = "%s#%d" % (name, suffix)
            suffix += 1
        used.add(key)
        pbr = material.get("pbrMetallicRoughness") or {}
        entries.append({
            "key": key,
            "diffuse_name": image_name_for(pbr.get("baseColorTexture")),
            "diffuse_path": image_path_for(pbr.get("baseColorTexture")),
            "normal_name": image_name_for(material.get("normalTexture")),
            "normal_path": image_path_for(material.get("normalTexture")),
            "spec_name": "",
            "spec_path": "",
            "emissive_name": image_name_for(material.get("emissiveTexture")),
            "emissive_path": image_path_for(material.get("emissiveTexture")),
            "alpha_path": "",
            "recolor_name": "",
            "recolor_path": "",
            "mesh_ids": [],
            "shader": "glTF",
            "geometry_type": "",
            "glb_material": name,
            "manual_channels": ["diffuse", "normal", "emissive"],
        })
    return entries
