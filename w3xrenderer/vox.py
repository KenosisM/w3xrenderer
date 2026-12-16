"""MagicaVoxel .vox parser and VXL-style section conversion.

The parser and the coordinate mapping follow Weaver's js/core/vox.js.  A VOX
file stores RGB colors, while VXL stores palette indexes; colors are mapped to
the nearest unit-palette entry (excluding transparent index 0).
"""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np

from . import autonormals
from .vox_default_palette import VOX_DEFAULT_PALETTE


ROT_VECTORS = ((1, 0, 0), (0, 1, 0), (0, 0, 1))
ROT_ROW2_INDEX = (-1, -1, -1, 2, -1, 1, 0, -1)


def _u32(data: bytes, offset: int) -> int:
    if offset + 4 > len(data):
        return 0
    return struct.unpack_from("<I", data, offset)[0]


def _chunk_id(data: bytes, offset: int) -> str:
    return data[offset:offset + 4].decode("ascii", "replace")


def _dict_str(data: bytes, offset: int, length: int) -> str:
    raw = data[offset:offset + length]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin1", "replace")


def _read_dict(data: bytes, offset: int):
    count = _u32(data, offset)
    offset += 4
    out = {}
    for _ in range(count):
        if offset + 4 > len(data):
            break
        key_len = _u32(data, offset)
        offset += 4
        if offset + key_len + 4 > len(data):
            break
        key = _dict_str(data, offset, key_len)
        offset += key_len
        value_len = _u32(data, offset)
        offset += 4
        if offset + value_len > len(data):
            break
        out[key] = _dict_str(data, offset, value_len)
        offset += value_len
    return out, offset


def _decode_transform(rot_text, trans_text):
    rot_values = [1, 0, 0, 0, 1, 0, 0, 0, 1]
    try:
        bits = int(rot_text) if rot_text is not None else 0
    except (TypeError, ValueError):
        bits = 0
    r0 = bits & 3
    r1 = (bits >> 2) & 3
    if r0 <= 2 and r1 <= 2 and r0 != r1:
        r2 = ROT_ROW2_INDEX[(1 << r0) | (1 << r1)]
        if r2 >= 0:
            row0 = list(ROT_VECTORS[r0])
            row1 = list(ROT_VECTORS[r1])
            row2 = list(ROT_VECTORS[r2])
            if bits & 16:
                row0 = [-v for v in row0]
            if bits & 32:
                row1 = [-v for v in row1]
            if bits & 64:
                row2 = [-v for v in row2]
            rot_values = row0 + row1 + row2
    raw_translation = (trans_text or "").strip().split()
    translation = [
        int(raw_translation[i]) if i < len(raw_translation) else 0
        for i in range(3)
    ]
    return {"rot": rot_values, "trans": translation}


def _mul_transform(a: dict, c: dict) -> dict:
    ar, cr = a["rot"], c["rot"]
    at, ct = a["trans"], c["trans"]
    return {
        "rot": [
            ar[0] * cr[0] + ar[1] * cr[3] + ar[2] * cr[6],
            ar[0] * cr[1] + ar[1] * cr[4] + ar[2] * cr[7],
            ar[0] * cr[2] + ar[1] * cr[5] + ar[2] * cr[8],
            ar[3] * cr[0] + ar[4] * cr[3] + ar[5] * cr[6],
            ar[3] * cr[1] + ar[4] * cr[4] + ar[5] * cr[7],
            ar[3] * cr[2] + ar[4] * cr[5] + ar[5] * cr[8],
            ar[6] * cr[0] + ar[7] * cr[3] + ar[8] * cr[6],
            ar[6] * cr[1] + ar[7] * cr[4] + ar[8] * cr[7],
            ar[6] * cr[2] + ar[7] * cr[5] + ar[8] * cr[8],
        ],
        "trans": [
            ar[0] * ct[0] + ar[1] * ct[1] + ar[2] * ct[2] + at[0],
            ar[3] * ct[0] + ar[4] * ct[1] + ar[5] * ct[2] + at[1],
            ar[6] * ct[0] + ar[7] * ct[1] + ar[8] * ct[2] + at[2],
        ],
    }


def parse_vox(path: str | Path) -> dict:
    path = Path(path)
    data = path.read_bytes()
    result = {
        "path": str(path),
        "version": 0,
        "palette": bytes(VOX_DEFAULT_PALETTE),
        "models": [],
        "nodes": {},
        "instances": [],
        "bad": [],
    }
    if len(data) < 8 or data[:4] != b"VOX ":
        result["bad"].append("不是 .vox 文件（魔数不是 VOX ）")
        return result
    result["version"] = _u32(data, 4)
    nodes = result["nodes"]
    cur_size = None
    cur_model = None
    palette = None
    offset = 8
    while offset + 12 <= len(data):
        chunk_id = _chunk_id(data, offset)
        size = _u32(data, offset + 4)
        child = _u32(data, offset + 8)
        content = offset + 12
        if content + size + child > len(data):
            result["bad"].append("chunk %s 越界" % chunk_id)
            break
        if chunk_id == "MAIN":
            offset = content
            continue
        if chunk_id == "SIZE":
            cur_size = {
                "sx": _u32(data, content),
                "sy": _u32(data, content + 4),
                "sz": _u32(data, content + 8),
            }
            cur_model = {
                "sx": cur_size["sx"],
                "sy": cur_size["sy"],
                "sz": cur_size["sz"],
                "voxels": None,
            }
            result["models"].append(cur_model)
        elif chunk_id == "XYZI":
            count = _u32(data, content)
            model = cur_model or {"sx": 1, "sy": 1, "sz": 1, "voxels": None}
            if cur_model is None:
                result["models"].append(model)
            total = max(1, model["sx"] * model["sy"] * model["sz"])
            grid = bytearray(total)
            for i in range(count):
                p = content + 4 + i * 4
                if p + 4 > len(data):
                    break
                x, y, z, color = data[p], data[p + 1], data[p + 2], data[p + 3]
                if x < model["sx"] and y < model["sy"] and z < model["sz"]:
                    grid[x + y * model["sx"] + z * model["sx"] * model["sy"]] = color
            model["voxels"] = bytes(grid)
            cur_model = None
            cur_size = None
        elif chunk_id == "TDCZ":
            result["bad"].append("TDCZ（zlib 压缩体素块）暂不支持，已跳过该模型")
            result["models"].append({
                "sx": _u32(data, content),
                "sy": _u32(data, content + 4),
                "sz": _u32(data, content + 8),
                "voxels": b"",
            })
            cur_model = None
            cur_size = None
        elif chunk_id == "RGBA":
            entries = min(256, size // 4)
            palette = bytearray(1024)
            palette[:entries * 4] = data[content:content + entries * 4]
        elif chunk_id == "nTRN":
            node_id = _u32(data, content)
            first, p = _read_dict(data, content + 4)
            child_id = _u32(data, p)
            layer_id = _u32(data, p + 8)
            frame_count = _u32(data, p + 12)
            q = p + 16
            frames = []
            for _ in range(frame_count):
                frame_dict, q = _read_dict(data, q)
                frames.append(frame_dict)
            base = _decode_transform(first.get("_frm_r"), first.get("_frm_t"))
            frame0 = _decode_transform(frames[0].get("_r"), frames[0].get("_t")) if frames else base
            nodes[node_id] = {
                "type": "TRN",
                "name": first.get("_name", ""),
                "child": child_id,
                "layer_id": layer_id,
                "transform": base if ("_frm_r" in first or "_frm_t" in first) else frame0,
                "hidden": first.get("_hidden") == "1",
                "frames": frames,
            }
        elif chunk_id == "nGRP":
            node_id = _u32(data, content)
            first, p = _read_dict(data, content + 4)
            child_count = _u32(data, p)
            children = [_u32(data, p + 4 + i * 4) for i in range(child_count)]
            nodes[node_id] = {
                "type": "GRP",
                "name": first.get("_name", ""),
                "children": children,
                "hidden": first.get("_hidden") == "1",
            }
        elif chunk_id == "nSHP":
            node_id = _u32(data, content)
            first, p = _read_dict(data, content + 4)
            model_count = _u32(data, p)
            q = p + 4
            model_id = 0
            for i in range(model_count):
                mid = _u32(data, q)
                q += 4
                model_dict, q = _read_dict(data, q)
                if i == 0:
                    model_id = mid
            nodes[node_id] = {
                "type": "SHP",
                "name": first.get("_name", ""),
                "model_id": model_id,
                "hidden": first.get("_hidden") == "1",
            }
        offset = content + size + child
    if palette is not None:
        result["palette"] = bytes(palette)

    # Resolve the scene graph.  Old files without nodes fall back to one
    # identity instance per model.
    child_of = {}
    for node_id, node in nodes.items():
        if node and node.get("type") == "TRN" and node.get("child") is not None:
            child_of[node["child"]] = node_id
    roots = []
    for node_id, node in nodes.items():
        if node and node.get("type") == "TRN" and node_id not in child_of:
            roots.append(node_id)
    identity = {"rot": [1, 0, 0, 0, 1, 0, 0, 0, 1], "trans": [0, 0, 0]}
    seen = set()

    def walk(node_id, parent_matrix, parent_name):
        node = nodes.get(node_id)
        if not node or node_id in seen:
            return
        seen.add(node_id)
        matrix = _mul_transform(parent_matrix, node["transform"]) if node.get("transform") else parent_matrix
        name = node.get("name") or parent_name or ""
        if node.get("type") == "TRN" and node.get("child") is not None:
            walk(node["child"], matrix, name)
        elif node.get("type") == "GRP":
            for child in node.get("children", []):
                walk(child, matrix, name)
        elif node.get("type") == "SHP":
            result["instances"].append({
                "name": name,
                "model_index": node.get("model_id", 0),
                "hidden": bool(node.get("hidden")),
                "transform": matrix,
            })

    for root in roots:
        walk(root, identity, "")
    if not result["instances"]:
        for index in range(len(result["models"])):
            result["instances"].append({
                "name": "",
                "model_index": index,
                "hidden": False,
                "transform": identity,
            })
    return result


def _map_palette(vox_palette: bytes, target_palette: list[list[int]]) -> list[int]:
    """Map VOX 1-based color indexes to target palette indexes (1..255)."""
    source = np.frombuffer(vox_palette, dtype=np.uint8).reshape(256, 4)[:, :3].astype(np.int32)
    targets = np.asarray(target_palette[1:256], dtype=np.int32)
    remap = [0] * 256
    for color_index in range(1, 256):
        rgb = source[color_index - 1]
        diff = targets - rgb
        distance = np.sum(diff * diff, axis=1)
        remap[color_index] = int(np.argmin(distance)) + 1
    return remap


def _section_name(name: str, index: int) -> str:
    text = str(name or "").strip()
    return text[:15] if text else "Model %d" % index


def vox_to_sections(vox: dict, target_palette: list[list[int]]) -> dict:
    """Convert parsed VOX instances to VXL-style dense sections.

    The returned sections use the VXL coordinate mapping
    ``(vx, vy, vz) = (-my, -mx, +mz)``; x/y are centered and z starts at the
    lowest voxel.  Multi-part relative positions are preserved through each
    section's MinBounds.
    """
    remap = _map_palette(vox.get("palette", VOX_DEFAULT_PALETTE), target_palette)
    segments = []
    globals_min = [float("inf"), float("inf"), float("inf")]
    globals_max = [-float("inf"), -float("inf"), -float("inf")]
    bad = list(vox.get("bad") or [])
    for index, instance in enumerate(vox.get("instances") or []):
        model_index = int(instance.get("model_index", 0))
        if model_index < 0 or model_index >= len(vox.get("models") or []):
            bad.append("实例 #%d 引用的模型 #%d 不存在" % (index, model_index))
            continue
        model = vox["models"][model_index]
        if not model.get("voxels"):
            bad.append("实例 #%d「%s」引用的模型 #%d 没有体素" % (index, instance.get("name", ""), model_index))
            continue
        sx, sy, sz = int(model.get("sx", 0)), int(model.get("sy", 0)), int(model.get("sz", 0))
        if sx <= 0 or sy <= 0 or sz <= 0:
            continue
        try:
            arr = np.frombuffer(model["voxels"], dtype=np.uint8).reshape((sz, sy, sx))
        except ValueError:
            bad.append("实例 #%d「%s」体素表尺寸不匹配" % (index, instance.get("name", "")))
            continue
        zz, yy, xx = np.nonzero(arr)
        if len(xx) == 0:
            continue
        colors = arr[zz, yy, xx]
        mapped = np.asarray([remap[int(c)] if int(c) else 0 for c in colors], dtype=np.uint8)
        matrix = instance.get("transform") or {"rot": [1, 0, 0, 0, 1, 0, 0, 0, 1], "trans": [0, 0, 0]}
        rot, trans = matrix["rot"], matrix["trans"]
        pivot_x, pivot_y, pivot_z = sx // 2, sy // 2, sz // 2
        lx = xx.astype(np.int32) - pivot_x
        ly = yy.astype(np.int32) - pivot_y
        lz = zz.astype(np.int32) - pivot_z
        mx = rot[0] * lx + rot[1] * ly + rot[2] * lz + trans[0]
        my = rot[3] * lx + rot[4] * ly + rot[5] * lz + trans[1]
        mz = rot[6] * lx + rot[7] * ly + rot[8] * lz + trans[2]
        px = -my
        py = -mx
        pz = mz
        min_x, max_x = int(px.min()), int(px.max())
        min_y, max_y = int(py.min()), int(py.max())
        min_z, max_z = int(pz.min()), int(pz.max())
        size_x, size_y, size_z = max_x - min_x + 1, max_y - min_y + 1, max_z - min_z + 1
        if size_x > 255 or size_y > 255 or size_z > 255:
            bad.append("实例 #%d「%s」尺寸 %d×%d×%d 超过 VXL 单轴上限 255" % (
                index, instance.get("name", ""), size_x, size_y, size_z))
            continue
        grid = np.zeros((size_x, size_y, size_z), dtype=np.uint8)
        grid[px - min_x, py - min_y, pz - min_z] = mapped
        segments.append({
            "index": index,
            "name": _section_name(instance.get("name", ""), index),
            "min_x": min_x, "min_y": min_y, "min_z": min_z,
            "size_x": size_x, "size_y": size_y, "size_z": size_z,
            "grid": grid,
        })
        globals_min[0] = min(globals_min[0], min_x)
        globals_min[1] = min(globals_min[1], min_y)
        globals_min[2] = min(globals_min[2], min_z)
        globals_max[0] = max(globals_max[0], max_x)
        globals_max[1] = max(globals_max[1], max_y)
        globals_max[2] = max(globals_max[2], max_z)
    sections = []
    if segments:
        g_size_x = int(round(globals_max[0] - globals_min[0])) + 1
        g_size_y = int(round(globals_max[1] - globals_min[1])) + 1
        ref_x = globals_min[0] + g_size_x / 2.0
        ref_y = globals_min[1] + g_size_y / 2.0
        ref_z = globals_min[2]
        for seg in segments:
            bx = seg["min_x"] - ref_x
            by = seg["min_y"] - ref_y
            bz = seg["min_z"] - ref_z
            sections.append({
                "index": seg["index"],
                "name": seg["name"],
                "size": [seg["size_x"], seg["size_y"], seg["size_z"]],
                "min_bounds": [float(bx), float(by), float(bz)],
                "max_bounds": [float(bx + seg["size_x"]), float(by + seg["size_y"]), float(bz + seg["size_z"])],
                "hva_multiplier": 1.0,
                "normals_mode": 5,
                "voxels": seg["grid"],
                "normals": autonormals.auto_normals(seg["grid"]),
                "voxel_count": int(np.count_nonzero(seg["grid"])),
                "colors": sorted(int(v) for v in np.unique(seg["grid"]) if v),
            })
    return {"sections": sections, "bad": bad}
