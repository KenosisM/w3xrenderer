"""VXL / HVA voxel asset reader and reduced surface mesh builder.

The parser follows the VXL/HVA layout used by CNCMaps (ccmaps-net) and the
Red Alert 2 VXL documentation.  The mesh builder only emits the outer shell:
faces between two solid voxels are discarded, and coplanar surface faces with
the same palette index are greedily merged into larger quads.
"""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np

from .vxl_normals import NORMALS


def _cstr(data: bytes, offset: int, size: int) -> str:
    raw = data[offset:offset + size]
    return raw.split(b"\0", 1)[0].decode("ascii", "replace")


def _parse_byte_z(data: bytes, pos: int, size_x: int, size_y: int, size_z: int):
    start = pos
    count = size_x * size_y
    starts = struct.unpack_from("<%di" % count, data, pos)
    pos += 4 * count
    ends = struct.unpack_from("<%di" % count, data, pos)
    pos += 4 * count
    grid = np.zeros((size_x, size_y, size_z), dtype=np.uint8)
    normals = np.zeros((size_x, size_y, size_z), dtype=np.uint8)
    for y in range(size_y):
        for x in range(size_x):
            if starts[y * size_x + x] == -1 or ends[y * size_x + x] == -1:
                continue
            z = 0
            while z < size_z:
                if pos >= len(data):
                    raise ValueError("truncated VXL span data")
                skip = data[pos]
                pos += 1
                z = (z + skip) & 0xFF
                n = data[pos]
                pos += 1
                for _ in range(n):
                    if pos + 1 >= len(data):
                        raise ValueError("truncated VXL voxel data")
                    color = data[pos]
                    normal = data[pos + 1]
                    pos += 2
                    if z < size_z:
                        grid[x, y, z] = color
                        normals[x, y, z] = normal
                    z = (z + 1) & 0xFF
                if pos >= len(data):
                    raise ValueError("truncated VXL span terminator")
                pos += 1  # repeated voxel count
    # The caller advances by the returned file position rather than by a
    # guessed section length.
    return grid, normals, pos


def read_vxl(path: str | Path) -> dict:
    path = Path(path)
    data = path.read_bytes()
    if len(data) < 802:
        raise ValueError("VXL file is too short")
    name = _cstr(data, 0, 16)
    palette_count, header_count, tailer_count, body_size = struct.unpack_from("<IIII", data, 16)
    if header_count == 0 or tailer_count != header_count:
        raise ValueError("invalid VXL section table")
    remap_start, remap_end = data[32], data[33]
    embedded_palette = data[34:802]
    section_headers = []
    pos = 802
    for _ in range(header_count):
        if pos + 28 > len(data):
            raise ValueError("truncated VXL section headers")
        section_headers.append({
            "name": _cstr(data, pos, 16),
            "limb": struct.unpack_from("<I", data, pos + 16)[0],
            "unknown1": struct.unpack_from("<I", data, pos + 20)[0],
            "unknown2": struct.unpack_from("<I", data, pos + 24)[0],
        })
        pos += 28
    body_start = pos
    tailer_start = body_start + body_size
    if tailer_start > len(data):
        raise ValueError("invalid VXL body size")
    sections = []
    pos = tailer_start
    for index, header in enumerate(section_headers):
        if pos + 92 > len(data):
            raise ValueError("truncated VXL section tailers")
        start_off, end_off, data_off, hva_mult = struct.unpack_from("<IIIf", data, pos)
        pos += 16
        matrix = struct.unpack_from("<12f", data, pos)
        pos += 48
        lo = struct.unpack_from("<3f", data, pos)
        pos += 12
        hi = struct.unpack_from("<3f", data, pos)
        pos += 12
        size = struct.unpack_from("<3B", data, pos)
        pos += 3
        normals_mode = data[pos]
        pos += 1
        if not all(size):
            raise ValueError("VXL section has a zero dimension")
        grid, normals, _ = _parse_byte_z(data, body_start + start_off, size[0], size[1], size[2])
        sections.append({
            "index": index,
            **header,
            "start_off": start_off,
            "end_off": end_off,
            "data_off": data_off,
            "hva_multiplier": float(hva_mult),
            "matrix": list(matrix),
            "min_bounds": list(lo),
            "max_bounds": list(hi),
            "size": list(size),
            "normals_mode": int(normals_mode),
            "voxels": grid,
            "normals": normals,
            "voxel_count": int(np.count_nonzero(grid)),
            "colors": sorted(int(v) for v in np.unique(grid) if v),
        })
    return {
        "path": str(path),
        "name": name,
        "palette_count": int(palette_count),
        "header_count": int(header_count),
        "body_size": int(body_size),
        "remap": [int(remap_start), int(remap_end)],
        "embedded_palette": embedded_palette,
        "sections": sections,
    }


def read_hva(path: str | Path) -> dict:
    path = Path(path)
    data = path.read_bytes()
    if len(data) < 24:
        raise ValueError("HVA file is too short")
    name = _cstr(data, 0, 16)
    frames, section_count = struct.unpack_from("<ii", data, 16)
    if frames < 0 or section_count < 0:
        raise ValueError("invalid HVA counts")
    pos = 24
    section_names = []
    for _ in range(section_count):
        if pos + 16 > len(data):
            raise ValueError("truncated HVA section names")
        section_names.append(_cstr(data, pos, 16))
        pos += 16
    need = frames * section_count * 48
    if len(data) < pos + need:
        raise ValueError("truncated HVA matrices")
    matrices = np.frombuffer(data, dtype="<f4", count=frames * section_count * 12,
                             offset=pos).reshape((frames, section_count, 12)).copy()
    return {
        "path": str(path),
        "name": name,
        "frames": int(frames),
        "section_count": int(section_count),
        "section_names": section_names,
        "matrices": matrices,
    }


def find_hva_for(vxl_path: Path) -> Path | None:
    candidates = [vxl_path.with_suffix(".hva"), vxl_path.with_suffix(".HVA")]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    for candidate in vxl_path.parent.iterdir():
        if candidate.is_file() and candidate.name.lower() == (vxl_path.stem + ".hva").lower():
            return candidate
    return None


def _fixed_ascii(text: str, length: int) -> bytes:
    raw = bytes((ord(c) if 32 <= ord(c) < 127 else 63) for c in str(text or ""))
    return raw[:length - 1].ljust(length, b"\0")


def write_vxl(path: str | Path, sections: list[dict], palette: list[list[int]] | None = None) -> None:
    """Write a VXL file from dense-section dicts.

    Used for VOX conversion.  Sections have dense color grids and may use
    normals_mode 0; the Python mesh builder falls back to geometric face
    normals when the normal table is unavailable.
    """
    path = Path(path)
    bodies = []
    section_meta = []
    for section in sections:
        size = [int(v) for v in section["size"]]
        sx, sy, sz = size
        if sx <= 0 or sy <= 0 or sz <= 0 or sx > 255 or sy > 255 or sz > 255:
            raise ValueError("invalid VXL section size")
        grid = np.asarray(section["voxels"], dtype=np.uint8)
        if grid.shape != (sx, sy, sz):
            raise ValueError("VXL section grid shape does not match size")
        normals = section.get("normals")
        if normals is None:
            normals = section.get("normal_grid")
        if normals is not None:
            normals = np.asarray(normals, dtype=np.uint8)
            if normals.shape != (sx, sy, sz):
                normals = None
        if normals is None:
            normals = np.zeros((sx, sy, sz), dtype=np.uint8)
        cell_count = sx * sy
        starts = np.full(cell_count, -1, dtype=np.int32)
        ends = np.full(cell_count, -1, dtype=np.int32)
        payload = bytearray()
        for y in range(sy):
            for x in range(sx):
                column = grid[x, y, :]
                if not np.any(column):
                    continue
                data_start = len(payload)
                skip = 0
                z = 0
                while z < sz:
                    if int(column[z]):
                        run_start = z
                        while z < sz and int(column[z]):
                            z += 1
                        run_len = z - run_start
                        payload.append(skip & 0xFF)
                        payload.append(run_len & 0xFF)
                        for zz in range(run_start, z):
                            payload.append(int(column[zz]) & 0xFF)
                            payload.append(int(normals[x, y, zz]) & 0xFF)
                        payload.append(run_len & 0xFF)
                        skip = 0
                    else:
                        skip += 1
                        z += 1
                if skip:
                    payload.extend((skip & 0xFF, 0, 0))
                index = y * sx + x
                starts[index] = data_start
                ends[index] = len(payload) - 1
        body = bytearray()
        body.extend(starts.astype("<i4").tobytes())
        body.extend(ends.astype("<i4").tobytes())
        body.extend(payload)
        bodies.append(bytes(body))
        section_meta.append({
            "size": size,
            "start": 0,
            "end": 4 * cell_count,
            "data": 8 * cell_count,
            "min": section.get("min_bounds") or [0.0, 0.0, 0.0],
            "max": section.get("max_bounds") or [float(sx), float(sy), float(sz)],
            "normals_mode": int(section.get("normals_mode", 4)),
        })
    section_count = len(sections)
    if not section_count:
        raise ValueError("no VXL sections to write")
    body_size = sum(len(b) for b in bodies)
    header = bytearray()
    header.extend(_fixed_ascii("Voxel Animation", 16))
    header.extend(struct.pack("<IIII", 1, section_count, section_count, body_size))
    header.extend(bytes((16, 31)))
    palette_bytes = bytes(768)
    if palette:
        values = [max(0, min(63, int(round(float(v) * 63.0 / 255.0))))
                  for color in palette[:256] for v in color[:3]]
        palette_bytes = bytes(values).ljust(768, b"\0")
    header.extend(palette_bytes)
    out = bytearray(header)
    for index, section in enumerate(sections):
        out.extend(_fixed_ascii(section.get("name", "Section %d" % index), 16))
        out.extend(struct.pack("<III", index, 1, 2))
    body_start = len(out)
    for body in bodies:
        out.extend(body)
    tailer_start = len(out)
    offsets = []
    running = 0
    for body in bodies:
        offsets.append(running)
        running += len(body)
    for index, meta in enumerate(section_meta):
        base = offsets[index]
        out.extend(struct.pack("<IIIf", base + meta["start"], base + meta["end"],
                               base + meta["data"], 1.0))
        out.extend(struct.pack("<12f", 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0))
        out.extend(struct.pack("<6f", *[float(v) for v in meta["min"]],
                               *[float(v) for v in meta["max"]]))
        out.extend(struct.pack("<BBBB", meta["size"][0], meta["size"][1],
                               meta["size"][2], meta["normals_mode"] & 0xFF))
    if len(out) != tailer_start + 92 * section_count:
        raise RuntimeError("VXL tailer layout mismatch")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))


def _greedy_rects(grid: np.ndarray):
    """Yield (i0, i1, j0, j1, color) maximal rectangles of equal nonzero color."""
    h, w = grid.shape
    used = np.zeros((h, w), dtype=bool)
    for i in range(h):
        for j in range(w):
            color = int(grid[i, j])
            if color == 0 or used[i, j]:
                continue
            j2 = j + 1
            while j2 < w and int(grid[i, j2]) == color and not used[i, j2]:
                j2 += 1
            i2 = i + 1
            while i2 < h:
                row = grid[i2, j:j2]
                if np.any(row != color) or np.any(used[i2, j:j2]):
                    break
                i2 += 1
            used[i:i2, j:j2] = True
            yield i, i2, j, j2, color


def build_section_mesh(section: dict, merge_normals: bool = True,
                       smooth: bool = False) -> dict:
    """Return per-face quads with palette indices for one VXL section.

    The returned vertices keep the section's MinBounds offset and use voxel
    centers at ``min + (index + 0.5) * scale``.  Each quad has its own four
    vertices so the palette UV can be assigned per face without seams.
    """
    if smooth:
        from .vxl_slopes import build_contour
        return build_contour(section)

    size_x, size_y, size_z = section["size"]
    lo = section["min_bounds"]
    hi = section["max_bounds"]
    span = [hi[i] - lo[i] for i in range(3)]
    scale = [span[i] / max(1, section["size"][i]) for i in range(3)]
    grid = section["voxels"]
    normal_grid = section.get("normals")
    use_normals = bool(merge_normals and normal_grid is not None and normal_grid.shape == grid.shape)
    normal_table = NORMALS.get(int(section.get("normals_mode", 0))) or []
    solid = grid != 0
    vertices: list[tuple[float, float, float]] = []
    quads: list[tuple[int, int, int, int]] = []
    colors: list[int] = []
    face_normals: list[tuple[float, float, float]] = []

    def add_quad(p0, p1, p2, p3, color, normal):
        base = len(vertices)
        vertices.extend([p0, p1, p2, p3])
        quads.append((base, base + 1, base + 2, base + 3))
        colors.append(int(color))
        face_normals.append((float(normal[0]), float(normal[1]), float(normal[2])))

    def face_keys(active, color_slice, normal_slice):
        if use_normals:
            # Keep the VXL per-voxel lighting normal in the merge key.  Merging
            # only by colour would flatten the source normal table and change
            # the game-like shading.
            keys = (normal_slice.astype(np.uint16) << 8) | color_slice.astype(np.uint16)
        else:
            keys = color_slice.astype(np.uint16)
        return np.where(active, keys, 0)

    def normal_for(normal_index, fallback):
        if normal_table:
            return normal_table[min(int(normal_index), len(normal_table) - 1)]
        return fallback

    def split_key(key):
        if use_normals:
            return int(key) & 0xFF, int(key) >> 8
        return int(key), 0

    # X faces.  The slice is indexed (y, z).
    for x in range(size_x):
        for side in (-1, 1):
            neighbor = solid[x - 1] if side < 0 and x > 0 else (solid[x + 1] if side > 0 and x + 1 < size_x else None)
            active = solid[x] & ~(neighbor if neighbor is not None else np.zeros_like(solid[x]))
            if not np.any(active):
                continue
            plane = lo[0] + ((x + 1) if side > 0 else x) * scale[0]
            face_grid = face_keys(active, grid[x], normal_grid[x] if use_normals else grid[x])
            fallback = (1.0 if side > 0 else -1.0, 0.0, 0.0)
            for i0, i1, j0, j1, key in _greedy_rects(face_grid):
                color, normal_index = split_key(key)
                nvec = normal_for(normal_index, fallback) if use_normals else fallback
                y0, y1 = lo[1] + i0 * scale[1], lo[1] + i1 * scale[1]
                z0, z1 = lo[2] + j0 * scale[2], lo[2] + j1 * scale[2]
                if side > 0:
                    add_quad((plane, y0, z0), (plane, y1, z0), (plane, y1, z1), (plane, y0, z1), color, nvec)
                else:
                    add_quad((plane, y0, z0), (plane, y0, z1), (plane, y1, z1), (plane, y1, z0), color, nvec)

    # Y faces.  The slice is indexed (x, z).
    for y in range(size_y):
        for side in (-1, 1):
            if side > 0:
                neighbor = solid[:, y + 1] if y + 1 < size_y else None
            else:
                neighbor = solid[:, y - 1] if y > 0 else None
            active = solid[:, y] & ~(neighbor if neighbor is not None else False)
            if not np.any(active):
                continue
            plane = lo[1] + ((y + 1) if side > 0 else y) * scale[1]
            face_grid = face_keys(active, grid[:, y], normal_grid[:, y] if use_normals else grid[:, y])
            fallback = (0.0, 1.0 if side > 0 else -1.0, 0.0)
            for i0, i1, j0, j1, key in _greedy_rects(face_grid):
                color, normal_index = split_key(key)
                nvec = normal_for(normal_index, fallback) if use_normals else fallback
                x0, x1 = lo[0] + i0 * scale[0], lo[0] + i1 * scale[0]
                z0, z1 = lo[2] + j0 * scale[2], lo[2] + j1 * scale[2]
                if side > 0:
                    add_quad((x0, plane, z0), (x0, plane, z1), (x1, plane, z1), (x1, plane, z0), color, nvec)
                else:
                    add_quad((x0, plane, z0), (x1, plane, z0), (x1, plane, z1), (x0, plane, z1), color, nvec)

    # Z faces.  The slice is indexed (x, y).
    for z in range(size_z):
        for side in (-1, 1):
            if side > 0:
                neighbor = solid[:, :, z + 1] if z + 1 < size_z else None
            else:
                neighbor = solid[:, :, z - 1] if z > 0 else None
            active = solid[:, :, z] & ~(neighbor if neighbor is not None else False)
            if not np.any(active):
                continue
            plane = lo[2] + ((z + 1) if side > 0 else z) * scale[2]
            face_grid = face_keys(active, grid[:, :, z], normal_grid[:, :, z] if use_normals else grid[:, :, z])
            fallback = (0.0, 0.0, 1.0 if side > 0 else -1.0)
            for i0, i1, j0, j1, key in _greedy_rects(face_grid):
                color, normal_index = split_key(key)
                nvec = normal_for(normal_index, fallback) if use_normals else fallback
                x0, x1 = lo[0] + i0 * scale[0], lo[0] + i1 * scale[0]
                y0, y1 = lo[1] + j0 * scale[1], lo[1] + j1 * scale[1]
                if side > 0:
                    add_quad((x0, y0, plane), (x1, y0, plane), (x1, y1, plane), (x0, y1, plane), color, nvec)
                else:
                    add_quad((x0, y0, plane), (x0, y1, plane), (x1, y1, plane), (x1, y0, plane), color, nvec)

    return {"vertices": vertices, "quads": quads, "colors": colors, "normals": face_normals,
            "scale": scale, "min_bounds": [float(v) for v in lo]}


def face_count(vxl_data: dict) -> dict:
    total_voxels = 0
    total_quads = 0
    for section in vxl_data.get("sections", []):
        total_voxels += section.get("voxel_count", 0)
        mesh = build_section_mesh(section)
        total_quads += len(mesh["quads"])
    return {"voxels": total_voxels, "quads": total_quads}
