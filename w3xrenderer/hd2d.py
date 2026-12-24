"""HD-2D geometry for VXL/VOX sections.

The smoothing approach is adapted from Samuel van Egmond's Smooth Voxels
(MIT, https://github.com/SamuelVanEgmond/Smooth-Voxels): exposed voxel faces
share vertices at voxel corners, adjacent vertices are linked along face
edges, and each vertex is repeatedly moved to the average of its linked
neighbours (the reference apple sample uses ``deform = 3``).

This intentionally rebuilds the HD-2D mesh from the voxel shell instead of
merely re-shading the classic greedy voxel mesh.  Per-face colors still come
from the original voxel (after palette color normalization), and normals are
recomputed on the deformed mesh.
"""

from __future__ import annotations

import numpy as np


def build_color_map(sections: list[dict], palette, threshold: int = 128) -> np.ndarray:
    """Map near-identical palette shades to a dominant used color index.

    The project palette is left untouched; only the HD-2D mesh samples the
    normalized color grid.  House-color indices 16-31 are never merged.
    """
    mapping = np.arange(256, dtype=np.uint8)
    if not palette or len(palette) < 256:
        return mapping
    counts = np.zeros(256, dtype=np.int64)
    for section in sections:
        vox = np.asarray(section.get("voxels"), dtype=np.uint8)
        if vox.size:
            counts += np.bincount(vox.ravel(), minlength=256)
    ids = [i for i in range(1, 256) if not (16 <= i <= 31) and counts[i] > 0]
    if len(ids) < 2:
        return mapping
    pal = np.asarray(palette, dtype=np.int32)
    limit = int(threshold) * int(threshold)
    # Greedy, count-ordered representatives.  Assign to an existing
    # representative instead of union-find chaining, so a long palette ramp
    # (for example tan -> dark brown -> gray) cannot collapse into one color.
    reps: list[int] = []
    for i in sorted(ids, key=lambda k: (-int(counts[k]), k)):
        best = None
        best_dist = None
        for rep in reps:
            diff = pal[i] - pal[rep]
            dist = int(diff[0] * diff[0] + diff[1] * diff[1] + diff[2] * diff[2])
            if dist <= limit and (best is None or dist < best_dist):
                best, best_dist = rep, dist
        if best is None:
            reps.append(i)
        else:
            mapping[i] = best
    return mapping


def apply_color_map(colors: np.ndarray, mapping: np.ndarray) -> np.ndarray:
    return mapping[np.asarray(colors, dtype=np.uint8)]


def _smooth_vertices(positions: np.ndarray, links: list[set[int]],
                     iterations: int = 3, strength: float = 1.0,
                     damping: float = 1.0) -> np.ndarray:
    """Repeat the Smooth Voxels vertex averaging pass."""
    out = positions.astype(np.float64, copy=True)
    for step in range(max(0, int(iterations))):
        nxt = out.copy()
        factor = float(strength) * (float(damping) ** step)
        for vi, nbrs in enumerate(links):
            if not nbrs:
                continue
            avg = out[list(nbrs)].mean(axis=0)
            nxt[vi] = out[vi] + factor * (avg - out[vi])
        out = nxt
    return out


def build_section_hd2d(section: dict, smooth: bool = True) -> dict:
    """Return a Smooth Voxels style deformed shell for one VXL/VOX section."""
    if smooth:
        from .vxl import build_section_mesh
        result = build_section_mesh(section, smooth=True)
        result["smooth_faces"] = len(result.get("quads") or [])
        result["thin_voxels"] = 0
        result["thin_faces"] = 0
        return result
    colors = np.asarray(section["voxels"], dtype=np.uint8)
    xs, ys, zs = colors.shape
    solid = colors != 0
    lo = [float(v) for v in section["min_bounds"]]
    hi = [float(v) for v in section["max_bounds"]]
    scale = [(hi[i] - lo[i]) / max(1, int(section["size"][i])) for i in range(3)]

    positions: list[tuple[float, float, float]] = []
    links: list[set[int]] = []
    vertex_map: dict[tuple[int, int, int], int] = {}
    quads: list[tuple[int, int, int, int]] = []
    face_colors: list[int] = []

    def vertex(coord):
        idx = vertex_map.get(coord)
        if idx is None:
            idx = len(positions)
            vertex_map[coord] = idx
            positions.append((
                lo[0] + coord[0] * scale[0],
                lo[1] + coord[1] * scale[1],
                lo[2] + coord[2] * scale[2],
            ))
            links.append(set())
        return idx

    def face(corners, color):
        ids = [vertex(c) for c in corners]
        quads.append((ids[0], ids[1], ids[2], ids[3]))
        face_colors.append(int(color))
        for a, b in ((ids[0], ids[1]), (ids[1], ids[2]), (ids[2], ids[3]), (ids[3], ids[0])):
            if a != b:
                links[a].add(b)
                links[b].add(a)

    for x in range(xs):
        for y in range(ys):
            for z in range(zs):
                color = int(colors[x, y, z])
                if color == 0:
                    continue
                x0, x1 = x, x + 1
                y0, y1 = y, y + 1
                z0, z1 = z, z + 1
                if x + 1 >= xs or colors[x + 1, y, z] == 0:
                    face(((x1, y0, z0), (x1, y1, z0), (x1, y1, z1), (x1, y0, z1)), color)
                if x == 0 or colors[x - 1, y, z] == 0:
                    face(((x0, y0, z0), (x0, y0, z1), (x0, y1, z1), (x0, y1, z0)), color)
                if y + 1 >= ys or colors[x, y + 1, z] == 0:
                    face(((x0, y1, z0), (x0, y1, z1), (x1, y1, z1), (x1, y1, z0)), color)
                if y == 0 or colors[x, y - 1, z] == 0:
                    face(((x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1)), color)
                if z + 1 >= zs or colors[x, y, z + 1] == 0:
                    face(((x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)), color)
                if z == 0 or colors[x, y, z - 1] == 0:
                    face(((x0, y0, z0), (x0, y1, z0), (x1, y1, z0), (x1, y0, z0)), color)

    pos = np.asarray(positions, dtype=np.float64)
    pos = _smooth_vertices(pos, links, iterations=1, strength=0.35)

    normals = np.zeros_like(pos)
    for a, b, c, _d in quads:
        p0, p1, p2 = pos[a], pos[b], pos[c]
        n = np.cross(p1 - p0, p2 - p0)
        for vi in (a, b, c, _d):
            normals[vi] += n
    lengths = np.linalg.norm(normals, axis=1)
    good = lengths > 1e-9
    normals[good] /= lengths[good, None]
    loop_normals = [[tuple(normals[vi]) for vi in q] for q in quads]
    return {
        "vertices": [tuple(v) for v in pos],
        "quads": quads,
        "colors": face_colors,
        "loop_normals": loop_normals,
        "scale": scale,
        "min_bounds": lo,
        "thin_voxels": 0,
        "smooth_faces": len(quads),
        "thin_faces": 0,
    }
