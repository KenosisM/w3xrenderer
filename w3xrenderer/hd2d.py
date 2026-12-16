"""HD-2D geometry rebuild for VXL/VOX sections.

The source is a voxel color grid.  Regions are rebuilt as a continuous surface
with a Dual Contouring style QEF vertex per active cell and Taubin-smoothed to
remove staircase slopes; 1-voxel-thin features (run length <= 1 in any axis)
stay as original voxel geometry.  Per-face colors are sampled from the source
voxel, and smooth normals are recomputed on the rebuilt surface.
"""

from __future__ import annotations

import numpy as np

from . import vxl as vxlsrc


def build_color_map(sections: list[dict], palette, threshold: int = 64) -> np.ndarray:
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


def _thin_mask(solid: np.ndarray) -> np.ndarray:
    """Mark solid voxels whose run length in any axis is <= 1."""
    xs, ys, zs = solid.shape
    rx = np.zeros_like(solid, dtype=np.uint8)
    ry = np.zeros_like(solid, dtype=np.uint8)
    rz = np.zeros_like(solid, dtype=np.uint8)

    def mark_runs(line, out):
        if not np.any(line):
            return
        edges = np.diff(np.r_[False, line, False].astype(np.int8))
        starts = np.flatnonzero(edges == 1)
        ends = np.flatnonzero(edges == -1)
        for start, end in zip(starts, ends):
            out[start:end] = int(end - start)

    for y in range(ys):
        for z in range(zs):
            mark_runs(solid[:, y, z], rx[:, y, z])
    for x in range(xs):
        for z in range(zs):
            mark_runs(solid[x, :, z], ry[x, :, z])
    for x in range(xs):
        for y in range(ys):
            mark_runs(solid[x, y, :], rz[x, y, :])
    return solid & ((rx <= 1) | (ry <= 1) | (rz <= 1))


def _qef_vertex(F: np.ndarray, i: int, j: int, k: int) -> np.ndarray:
    """Minimize point-to-plane constraints for one active cell."""
    A = np.zeros((3, 3), dtype=np.float64)
    b = np.zeros(3, dtype=np.float64)
    points = 0
    average = np.zeros(3, dtype=np.float64)
    for dy in (0, 1):
        for dz in (0, 1):
            a = bool(F[i, j + dy, k + dz])
            c = bool(F[i + 1, j + dy, k + dz])
            if a != c:
                p = (i + 0.5, j + dy, k + dz)
                n = (1.0 if a else -1.0, 0.0, 0.0)
                A += np.outer(n, n)
                b += np.asarray(n) * float(np.dot(n, p))
                average += p
                points += 1
    for dx in (0, 1):
        for dz in (0, 1):
            a = bool(F[i + dx, j, k + dz])
            c = bool(F[i + dx, j + 1, k + dz])
            if a != c:
                p = (i + dx, j + 0.5, k + dz)
                n = (0.0, 1.0 if a else -1.0, 0.0)
                A += np.outer(n, n)
                b += np.asarray(n) * float(np.dot(n, p))
                average += p
                points += 1
    for dx in (0, 1):
        for dy in (0, 1):
            a = bool(F[i + dx, j + dy, k])
            c = bool(F[i + dx, j + dy, k + 1])
            if a != c:
                p = (i + dx, j + dy, k + 0.5)
                n = (0.0, 0.0, 1.0 if a else -1.0)
                A += np.outer(n, n)
                b += np.asarray(n) * float(np.dot(n, p))
                average += p
                points += 1
    center = np.array((i + 0.5, j + 0.5, k + 0.5), dtype=np.float64)
    if points == 0:
        return center
    average /= points
    # The binary field leaves tangent coordinates underconstrained.  A small
    # bias toward the cell center keeps the QEF well-conditioned without
    # flattening sharp features.
    A += 0.02 * np.eye(3)
    b += 0.02 * center
    try:
        x = np.linalg.solve(A, b)
    except np.linalg.LinAlgError:
        x = average
    return np.clip(x, (i, j, k), (i + 1, j + 1, k + 1))


def _taubin_smooth(vertices: np.ndarray, quads: np.ndarray,
                   iterations: int = 4, lam: float = 0.5, mu: float = -0.53) -> np.ndarray:
    """Smooth the reconstructed surface without the shrinkage of plain Laplacian."""
    if len(vertices) == 0 or len(quads) == 0:
        return vertices
    edges = []
    for q in quads:
        a, b, c, d = (int(q[0]), int(q[1]), int(q[2]), int(q[3]))
        edges.extend(((min(a, b), max(a, b)), (min(b, c), max(b, c)),
                      (min(c, d), max(c, d)), (min(d, a), max(d, a))))
    pairs = np.unique(np.asarray(edges, dtype=np.int64), axis=0)
    n = len(vertices)
    counts = np.zeros(n, dtype=np.int64)
    counts += np.bincount(pairs[:, 0], minlength=n)
    counts += np.bincount(pairs[:, 1], minlength=n)

    def step(points, factor):
        sums = np.zeros_like(points)
        np.add.at(sums, pairs[:, 0], points[pairs[:, 1]])
        np.add.at(sums, pairs[:, 1], points[pairs[:, 0]])
        out = points.copy()
        valid = counts > 0
        avg = sums[valid] / counts[valid, None]
        out[valid] += factor * (avg - points[valid])
        return out

    out = vertices.astype(np.float64, copy=True)
    for _ in range(max(0, int(iterations))):
        out = step(out, lam)
        out = step(out, mu)
    return out


def _rebuild_surface(colors: np.ndarray) -> dict:
    """Build a Dual Contouring style mesh for thick voxels."""
    xs, ys, zs = colors.shape
    solid = colors != 0
    F = np.zeros((xs + 2, ys + 2, zs + 2), dtype=bool)
    F[1:xs + 1, 1:ys + 1, 1:zs + 1] = solid
    corners = [F[dx:xs + 1 + dx, dy:ys + 1 + dy, dz:zs + 1 + dz]
               for dx in (0, 1) for dy in (0, 1) for dz in (0, 1)]
    corner_sum = sum(c.astype(np.uint8) for c in corners)
    active = (corner_sum > 0) & (corner_sum < 8)
    cells = np.argwhere(active)
    vertex_map = np.full((xs + 1, ys + 1, zs + 1), -1, dtype=np.int64)
    vertices_f = []
    for idx, (i, j, k) in enumerate(cells):
        vertex_map[i, j, k] = idx
        vertices_f.append(_qef_vertex(F, int(i), int(j), int(k)))
    vertices_f = np.asarray(vertices_f, dtype=np.float64) if vertices_f else np.zeros((0, 3))

    quads = []
    quad_colors = []

    def add_quad(cell_quad, color, desired_normal):
        if any(int(vertex_map[i, j, k]) < 0 for i, j, k in cell_quad):
            return
        ids = [int(vertex_map[i, j, k]) for i, j, k in cell_quad]
        p0, p1, p2 = vertices_f[ids[0]], vertices_f[ids[1]], vertices_f[ids[2]]
        n = np.cross(p1 - p0, p2 - p0)
        if np.dot(n, desired_normal) < 0:
            ids = [ids[0], ids[3], ids[2], ids[1]]
        quads.append(tuple(ids))
        quad_colors.append(int(color))

    # X edges: four surrounding cells, indexed (y,z).
    for i in range(xs + 1):
        for j in range(1, ys + 1):
            for k in range(1, zs + 1):
                lower = bool(F[i, j, k])
                upper = bool(F[i + 1, j, k])
                if lower == upper:
                    continue
                if lower:
                    source = (i - 1, j - 1, k - 1)
                else:
                    source = (i, j - 1, k - 1)
                color = int(colors[source]) if 0 <= source[0] < xs else 0
                if color == 0:
                    continue
                add_quad(
                    ((i, j - 1, k - 1), (i, j, k - 1), (i, j, k), (i, j - 1, k)),
                    color, (1.0 if lower else -1.0, 0.0, 0.0),
                )
    # Y edges.
    for i in range(1, xs + 1):
        for j in range(ys + 1):
            for k in range(1, zs + 1):
                lower = bool(F[i, j, k])
                upper = bool(F[i, j + 1, k])
                if lower == upper:
                    continue
                if lower:
                    source = (i - 1, j - 1, k - 1)
                else:
                    source = (i - 1, j, k - 1)
                color = int(colors[source]) if 0 <= source[1] < ys else 0
                if color == 0:
                    continue
                add_quad(
                    ((i - 1, j, k - 1), (i, j, k - 1), (i, j, k), (i - 1, j, k)),
                    color, (0.0, 1.0 if lower else -1.0, 0.0),
                )
    # Z edges.
    for i in range(1, xs + 1):
        for j in range(1, ys + 1):
            for k in range(zs + 1):
                lower = bool(F[i, j, k])
                upper = bool(F[i, j, k + 1])
                if lower == upper:
                    continue
                if lower:
                    source = (i - 1, j - 1, k - 1)
                else:
                    source = (i - 1, j - 1, k)
                color = int(colors[source]) if 0 <= source[2] < zs else 0
                if color == 0:
                    continue
                add_quad(
                    ((i - 1, j - 1, k), (i, j - 1, k), (i, j, k), (i - 1, j, k)),
                    color, (0.0, 0.0, 1.0 if lower else -1.0),
                )

    quads_arr = np.asarray(quads, dtype=np.int64) if quads else np.zeros((0, 4), dtype=np.int64)
    # Remove staircase edges left by the voxel-sampled field; this is the
    # difference between merely re-shading voxels and actually smoothing mesh.
    vertices_f = _taubin_smooth(vertices_f, quads_arr, iterations=8)
    # Smooth vertex normals on the rebuilt surface.
    vertex_normals = np.zeros_like(vertices_f, dtype=np.float64)
    for q in quads_arr:
        p0, p1, p2 = vertices_f[q[0]], vertices_f[q[1]], vertices_f[q[2]]
        n = np.cross(p1 - p0, p2 - p0)
        for vid in q:
            vertex_normals[vid] += n
    lengths = np.linalg.norm(vertex_normals, axis=1)
    good = lengths > 1e-9
    vertex_normals[good] /= lengths[good, None]
    return {
        "vertices": vertices_f,
        "quads": quads_arr,
        "colors": quad_colors,
        "vertex_normals": vertex_normals,
    }


def build_section_hd2d(section: dict) -> dict:
    """Return a combined smoothed+protected mesh for one VXL/VOX section."""
    colors = np.asarray(section["voxels"], dtype=np.uint8)
    xs, ys, zs = colors.shape
    lo = section["min_bounds"]
    hi = section["max_bounds"]
    span = [hi[i] - lo[i] for i in range(3)]
    scale = [span[i] / max(1, section["size"][i]) for i in range(3)]
    solid = colors != 0
    thin = _thin_mask(solid)
    thick_colors = np.where(thin, 0, colors)
    built = _rebuild_surface(thick_colors)
    vertices = []
    quads = []
    face_colors = []
    loop_normals = []
    # Smooth vertices keep one shared vertex so QEF surface normals interpolate.
    offset = 0
    if len(built["vertices"]):
        f_vertices = built["vertices"]
        world = np.empty_like(f_vertices)
        for axis in range(3):
            world[:, axis] = lo[axis] + (f_vertices[:, axis] - 0.5) * scale[axis]
        vertices.extend([tuple(v) for v in world])
        for qi, q in enumerate(built["quads"]):
            quads.append(tuple(int(v) + offset for v in q))
            face_colors.append(built["colors"][qi])
            vn = built["vertex_normals"]
            loop_normals.append([tuple(vn[int(v)]) for v in q])
        offset += len(world)
    # Thin features keep their original voxel shell, colors and VXLSE normals.
    if np.any(thin):
        thin_section = dict(section)
        thin_section["voxels"] = np.where(thin, colors, 0)
        thin_mesh = vxlsrc.build_section_mesh(thin_section)
        thin_normals = thin_mesh.get("normals") or []
        for qi, q in enumerate(thin_mesh["quads"]):
            quads.append(tuple(int(v) + offset for v in q))
            face_colors.append(int(thin_mesh["colors"][qi]))
            if qi < len(thin_normals):
                n = tuple(thin_normals[qi])
            else:
                n = (0.0, 0.0, 1.0)
            loop_normals.append([n, n, n, n])
        vertices.extend(thin_mesh["vertices"])
        offset += len(thin_mesh["vertices"])
    return {
        "vertices": vertices,
        "quads": quads,
        "colors": face_colors,
        "loop_normals": loop_normals,
        "scale": scale,
        "min_bounds": [float(v) for v in lo],
        "thin_voxels": int(np.count_nonzero(thin)),
        "smooth_faces": len(built["quads"]),
        "thin_faces": sum(1 for q in quads) - len(built["quads"]),
    }
