from __future__ import annotations

import json
import struct
import subprocess
from pathlib import Path

from .core import load_app_config, resolve_config_path


class M3Error(RuntimeError):
    pass


def find_m3_files(source_dir: Path) -> list[Path]:
    return sorted(
        (p for p in Path(source_dir).iterdir() if p.is_file() and p.suffix.lower() == ".m3"),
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
