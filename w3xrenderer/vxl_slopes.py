"""NEX-style VXL/VOX staircase reconstruction.

This is a Python port of the geometry pipeline in ``ref/NEX-VXL-Slopes``:

* ``Nex.Engine.VoxelContour.Contour``: shared unit-face shell, thin-wall
  limits, bounded Laplacian relaxation, authored normal accumulation.
* ``Nex.VxlGeometry.Staircase``: staircase detection, slope fitting,
  winding guard and normal transition filtering.
* ``Nex.VxlGeometry.SurfaceFairing``: diagonal midpoint relaxation.

The source keeps VXL colors/materials and HVA transforms; this port does the
same by returning per-face colors and per-corner normals for the existing
Blender render path.
"""

from __future__ import annotations

import math

import numpy as np


MAX_PITCH = 8
MAX_INTERVALS = 6
_EPS = 1.0e-12


def _unit(v: np.ndarray) -> np.ndarray:
    length = float(np.dot(v, v))
    if length <= 0.00001:
        return np.zeros(3, dtype=np.float64)
    return v / math.sqrt(length)


def _cross(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Small-vector cross product without numpy's axis-normalisation cost."""
    return np.array([
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    ], dtype=np.float64)


def _clamp(value: float, lo: float, hi: float) -> float:
    return lo if value < lo else hi if value > hi else value


def _shading_region(quads, fitted: np.ndarray) -> np.ndarray:
    region = fitted.copy()
    for a, b, c, d in quads:
        if fitted[a] or fitted[b] or fitted[c] or fitted[d]:
            region[a] = region[b] = region[c] = region[d] = True
    return region


def _relax(quads, grid, mesh, limits, fitted, corrections) -> None:
    """SurfaceFairing.Relax: distribute diagonal midpoint error."""
    q = np.asarray(quads, dtype=np.int64)
    a, b, c, d = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    count = np.bincount(q.ravel(), minlength=len(grid)).astype(np.float64)

    for _pass in range(7):
        corrections.fill(0.0)
        active = fitted[a] | fitted[b] | fitted[c] | fitted[d]
        if not active.any():
            return
        closure = (mesh[a] - mesh[b]) + (mesh[c] - mesh[d])
        step = closure * 0.32
        np.add.at(corrections, a[active], -step[active])
        np.add.at(corrections, c[active], -step[active])
        np.add.at(corrections, b[active], step[active])
        np.add.at(corrections, d[active], step[active])
        inds = np.nonzero(fitted)[0]
        norms = np.einsum("ij,ij->i", corrections[inds], corrections[inds])
        inds = inds[norms >= _EPS]
        if not len(inds):
            continue
        bound = limits[inds].copy()
        bound[bound >= 0.2] = 0.497
        offset = (mesh[inds] - grid[inds]) + corrections[inds] / count[inds, None]
        mesh[inds] = grid[inds] + np.clip(offset, -bound, bound)


def _filter_normals(quads, fitted: np.ndarray, area_normals: np.ndarray) -> None:
    """Staircase.FilterNormals: blend normals only across fitted regions."""
    fitted = np.asarray(fitted, dtype=bool)
    direction = np.zeros_like(area_normals)
    for i in range(len(area_normals)):
        direction[i] = _unit(area_normals[i])
    total = np.zeros_like(area_normals)
    q = np.asarray(quads, dtype=np.int64)
    a, b, c, d = q[:, 0], q[:, 1], q[:, 2], q[:, 3]
    edge_a = np.concatenate((a, b, c, d))
    edge_b = np.concatenate((b, c, d, a))

    for _pass in range(3):
        total.fill(0.0)
        active = fitted[edge_a] | fitted[edge_b]
        if active.any():
            da = direction[edge_a[active]]
            db = direction[edge_b[active]]
            dots = np.einsum("ij,ij->i", da, db)
            weights = np.clip((dots - 0.30) * 2.5, 0.0, 1.0)
            np.add.at(total, edge_a[active], weights[:, None] * db)
            np.add.at(total, edge_b[active], weights[:, None] * da)
        inds = np.nonzero(fitted)[0]
        vectors = 3.0 * direction[inds] + total[inds]
        lengths = np.linalg.norm(vectors, axis=1)
        good = lengths > 0.00001
        direction[inds[good]] = vectors[good] / lengths[good, None]
        direction[inds[~good]] = 0.0
    area_normals[fitted] = direction[fitted]


def _trace(start: int, rise: np.ndarray, run: np.ndarray, grid: np.ndarray,
           links_next, links_prev, links_upper, fits_rank, fits_move) -> None:
    lengths = [0] * (MAX_INTERVALS + 1)
    at = int(links_next[start])
    best_m = 0
    best_n = 0
    best_end = 0
    center = 0.0
    for m in range(1, MAX_INTERVALS + 1):
        pitch = 0
        while (links_next[at] >= 0 and links_prev[at] >= 0
               and np.array_equal(grid[links_next[at]] - grid[at], run)):
            pitch += 1
            if pitch > MAX_PITCH:
                break
            at = int(links_next[at])
        if (pitch == 0 or pitch > MAX_PITCH or links_prev[at] < 0
                or links_next[at] < 0
                or not np.array_equal(grid[links_next[at]] - grid[at], rise)):
            break
        n = lengths[m - 1] + pitch
        lengths[m] = n
        at = int(links_next[at])
        if links_prev[at] < 0:
            break
        lo = 0
        hi = 0
        for j in range(1, m):
            r = j * n - lengths[j] * m
            lo = min(lo, r)
            hi = max(hi, r)
        if hi - lo >= n:
            continue
        if m == 1:
            prev = int(links_prev[start])
            nxt = int(links_next[at])
            if (prev < 0 or nxt < 0
                    or not np.array_equal(grid[start] - grid[prev], run)
                    or not np.array_equal(grid[nxt] - grid[at], run)):
                continue
        best_m = m
        best_n = n
        best_end = at
        center = (lo + hi + n) * 0.5
    if best_m == 0:
        return
    normal = rise * best_n - run * best_m
    projection = normal / float(np.dot(normal, normal))
    rank = best_m * 64 + best_n
    band = (best_m + best_n) * 0.5

    begin = start
    for j in range(MAX_PITCH):
        prev = int(links_prev[begin])
        if (prev < 0
                or not np.array_equal(grid[begin] - grid[prev], run)
                or (j + 1) * best_m - center >= band):
            break
        begin = prev
    tail = False
    i = begin
    while i >= 0:
        if links_next[i] == -2 or links_prev[i] == -2:
            break
        residual = float(np.dot(grid[i] - grid[start], normal)) - center
        if abs(residual) >= band:
            break
        move = -residual * projection
        if fits_rank[i] < rank:
            fits_rank[i] = rank
            fits_move[i] = move
        upper = int(links_upper[i])
        if upper >= 0 and fits_rank[upper] < rank:
            fits_rank[upper] = rank
            fits_move[upper] = move
        tail = tail or i == best_end
        nxt = int(links_next[i])
        if tail and (nxt < 0 or not np.array_equal(grid[nxt] - grid[i], run)):
            break
        i = nxt


def _guard_winding(quads, grid, mesh, fitted, fallback) -> None:
    for _pass in range(4):
        repaired = False
        for q in quads:
            a, b, c, d = q
            if not (fitted[a] or fitted[b] or fitted[c] or fitted[d]):
                continue
            pa, pb, pc, pd = mesh[a].copy(), mesh[b].copy(), mesh[c].copy(), mesh[d].copy()
            normal = _cross(grid[b] - grid[a], grid[d] - grid[a])
            if float(np.dot(pc - pa, pc - pa)) > float(np.dot(pd - pb, pd - pb)):
                pa, pb, pc, pd = pb, pc, pd, pa
            if (float(np.dot(_cross(pb - pa, pc - pa), normal)) > 0.0001
                    and float(np.dot(_cross(pc - pa, pd - pa), normal)) > 0.0001):
                continue
            mesh[a] = fallback[a]
            mesh[b] = fallback[b]
            mesh[c] = fallback[c]
            mesh[d] = fallback[d]
            fitted[a] = fitted[b] = fitted[c] = fitted[d] = False
            repaired = True
        if not repaired:
            return
    mesh[:] = fallback
    fitted[:] = False


def reconstruct(grid: np.ndarray, quads, mesh: np.ndarray,
                limits: np.ndarray) -> np.ndarray:
    """Port of ``Staircase.Reconstruct``."""
    count = len(grid)
    if len(mesh) != count or len(limits) != count:
        raise ValueError("grid, mesh and limits must have the same length")
    links_next = np.full(count, -1, dtype=np.int32)
    links_prev = np.full(count, -1, dtype=np.int32)
    links_upper = np.full(count, -1, dtype=np.int32)
    fits_rank = np.zeros(count, dtype=np.int32)
    fits_move = np.zeros((count, 3), dtype=np.float64)
    delta = np.zeros((count, 3), dtype=np.float64)
    weight = np.zeros((count, 3), dtype=np.float64)
    fitted = np.zeros(count, dtype=bool)
    fallback = mesh.copy()

    for axis in range(3):
        links_next.fill(-1)
        links_prev.fill(-1)
        links_upper.fill(-1)
        fits_rank.fill(0)
        fits_move.fill(0.0)
        for q in quads:
            a, b, c, d = q
            if grid[a][axis] == grid[b][axis]:
                if grid[b][axis] == grid[c][axis]:
                    continue
                a, b, c, d = b, c, d, a
            if grid[a][axis] > grid[b][axis]:
                a, b, c, d = c, d, a, b
            links_upper[a] = b
            links_upper[d] = c
            links_next[a] = d if links_next[a] == -1 else -2
            links_prev[d] = a if links_prev[d] == -1 else -2
        for i in range(count):
            nxt = int(links_next[i])
            if nxt < 0 or links_prev[i] < 0 or links_prev[nxt] < 0 or links_next[nxt] < 0:
                continue
            after = int(links_next[nxt])
            rise = grid[nxt] - grid[i]
            run = grid[after] - grid[nxt]
            if float(np.dot(rise, run)) != 0.0:
                continue
            _trace(i, rise, run, grid, links_next, links_prev, links_upper,
                   fits_rank, fits_move)
        for i in range(count):
            if fits_rank[i] == 0:
                continue
            mask = np.ones(3, dtype=np.float64)
            mask[axis] = 0.0
            delta[i] += fits_move[i]
            weight[i] += mask

    for i in range(count):
        correction = delta[i].copy()
        delta[i] = fallback[i]
        if float(np.dot(weight[i], weight[i])) == 0.0:
            continue
        offset = mesh[i] - grid[i]
        for axis in range(3):
            if weight[i][axis] == 0.0:
                continue
            bound = limits[i][axis] if limits[i][axis] < 0.2 else 0.497
            offset[axis] = _clamp(correction[axis] / weight[i][axis], -bound, bound)
        mesh[i] = grid[i] + offset
        fitted[i] = True

    _relax(quads, grid, mesh, limits, fitted, delta)
    _guard_winding(quads, grid, mesh, fitted, fallback)
    return fitted


def shading_region(quads, fitted: np.ndarray) -> np.ndarray:
    return _shading_region(quads, fitted)


def filter_normals(quads, fitted: np.ndarray, area_normals: np.ndarray) -> None:
    _filter_normals(quads, fitted, area_normals)


def _oct_snap(normal: np.ndarray) -> np.ndarray:
    denom = float(abs(normal[0]) + abs(normal[1]) + abs(normal[2]))
    if denom <= 0.00001:
        return np.array([0.0, 0.0, 1.0], dtype=np.float64)
    octant = normal / denom
    if octant[2] < 0.0:
        octant = np.array([
            math.copysign(1.0 - abs(octant[1]), octant[0]),
            math.copysign(1.0 - abs(octant[0]), octant[1]),
            octant[2],
        ], dtype=np.float64)
    steps = 8
    sx = int(round(octant[0] * steps))
    sy = int(round(octant[1] * steps))
    snapped = np.array([sx, sy, steps - abs(sx) - abs(sy)], dtype=np.float64)
    if snapped[2] < 0.0:
        snapped = np.array([
            math.copysign(steps - abs(sy), sx),
            math.copysign(steps - abs(sx), sy),
            snapped[2],
        ], dtype=np.float64)
    return _unit(snapped)


def _finished_normal(stored: np.ndarray, face: np.ndarray) -> np.ndarray:
    """VoxelFinish.Normal: keep the VXL normal trend, grounded on the face."""
    agreement = _clamp(float(np.dot(stored, face)), 0.0, 1.0)
    amount = 0.32 + 0.46 * agreement
    return _unit((1.0 - amount) * face + amount * stored)


def build_contour(section: dict) -> dict:
    """Build shared-vertex unit faces and run the full NEX surface pipeline."""
    from .vxl_normals import NORMALS

    grid = np.asarray(section["voxels"], dtype=np.uint8)
    size_x, size_y, size_z = [int(v) for v in grid.shape]
    solid = grid != 0
    lo = [float(v) for v in section["min_bounds"]]
    hi = [float(v) for v in section["max_bounds"]]
    scale = [(hi[i] - lo[i]) / max(1, int(section["size"][i])) for i in range(3)]
    normal_grid = section.get("normals")
    normal_table = NORMALS.get(int(section.get("normals_mode", 0) or 0)) or []
    use_normals = (normal_grid is not None and np.asarray(normal_grid).shape == grid.shape
                   and bool(normal_table))

    points: list[tuple[int, int, int]] = []
    ids: dict[tuple[int, int, int], int] = {}
    authored: list[np.ndarray] = []
    quads: list[tuple[int, int, int, int]] = []
    colors: list[int] = []

    def vertex(coord: tuple[int, int, int]) -> int:
        idx = ids.get(coord)
        if idx is None:
            idx = len(points)
            ids[coord] = idx
            points.append(coord)
            authored.append(np.zeros(3, dtype=np.float64))
        return idx

    def add_face(corners, color: int, normal: np.ndarray) -> None:
        ids4 = [vertex(c) for c in corners]
        quads.append((ids4[0], ids4[1], ids4[2], ids4[3]))
        colors.append(int(color))
        for vi in ids4:
            authored[vi] += normal

    # Side order follows VoxelSurface.cs: +X, -X, +Y, -Y, +Z, -Z.
    for x in range(size_x):
        for y in range(size_y):
            for z in range(size_z):
                if not solid[x, y, z]:
                    continue
                color = int(grid[x, y, z])
                if use_normals:
                    normal_index = int(normal_grid[x, y, z])
                    normal_table_index = min(normal_index, len(normal_table) - 1)
                    # One face normal per voxel side is selected below; the
                    # VXL table applies to the face carrying that voxel.
                    stored = np.asarray(normal_table[normal_table_index], dtype=np.float64)
                else:
                    stored = None
                base = (x, y, z)
                for side in range(6):
                    axis = side // 2
                    sign = 1 if (side & 1) == 0 else -1
                    if axis == 0:
                        nx = x + 1 if sign > 0 else x - 1
                        if 0 <= nx < size_x and solid[nx, y, z]:
                            continue
                    elif axis == 1:
                        ny = y + 1 if sign > 0 else y - 1
                        if 0 <= ny < size_y and solid[x, ny, z]:
                            continue
                    else:
                        nz = z + 1 if sign > 0 else z - 1
                        if 0 <= nz < size_z and solid[x, y, nz]:
                            continue
                    u = (axis + 1) % 3
                    v = (axis + 2) % 3
                    a = list(base)
                    a[axis] = base[axis] + (1 if sign > 0 else 0)
                    b = list(a)
                    b[u] += 1
                    c = list(b)
                    c[v] += 1
                    d = list(a)
                    d[v] += 1
                    corners = (tuple(a), tuple(b), tuple(c), tuple(d))
                    if (side & 1) == 1:
                        corners = (corners[0], corners[3], corners[2], corners[1])
                    fallback = np.zeros(3, dtype=np.float64)
                    fallback[axis] = float(sign)
                    if stored is not None and float(np.dot(stored, stored)) > 0.0:
                        normal = _finished_normal(stored, fallback)
                    else:
                        normal = fallback
                    add_face(corners, color, normal)

    if not points:
        return {"vertices": [], "quads": [], "colors": [], "normals": [],
                "loop_normals": [], "scale": scale, "min_bounds": lo,
                "smooth_vertices": 0, "smooth_faces": 0}

    grid_idx = np.asarray(points, dtype=np.float64)
    position = grid_idx.copy()
    sum_grid = np.zeros((len(points), 3), dtype=np.float64)
    degree = np.zeros(len(points), dtype=np.int64)
    for a, b, c, d in quads:
        n = _cross(grid_idx[b] - grid_idx[a], grid_idx[d] - grid_idx[a])
        for vi in (a, b, c, d):
            sum_grid[vi] += n
            degree[vi] += 2

    limits = np.full((len(points), 3), 0.39, dtype=np.float64)
    for i in range(len(points)):
        for axis in range(3):
            value = float(sum_grid[i][axis])
            sign = 1 if value > 0.0 else -1 if value < 0.0 else 0
            if sign == 0:
                continue
            neighbor = list(points[i])
            neighbor[axis] -= sign
            if neighbor[axis] < 0 or neighbor[axis] > 255:
                continue
            other = ids.get((neighbor[0], neighbor[1], neighbor[2]))
            if other is not None and sign * float(sum_grid[other][axis]) < 0.0:
                limits[i][axis] = 0.095

    # Bounded Laplacian relaxation (three passes, previous pass only).
    for _pass in range(3):
        sum_lap = np.zeros((len(points), 3), dtype=np.float64)
        for a, b, c, d in quads:
            ac = position[a] + position[c]
            bd = position[b] + position[d]
            sum_lap[a] += bd
            sum_lap[c] += bd
            sum_lap[b] += ac
            sum_lap[d] += ac
        for i in range(len(points)):
            if degree[i] == 0:
                continue
            nxt = position[i] + 0.59 * (sum_lap[i] / float(degree[i]) - position[i])
            offset = np.clip(nxt - grid_idx[i], -limits[i], limits[i])
            position[i] = grid_idx[i] + offset

    fitted = reconstruct(grid_idx, quads, position, limits)

    world = np.asarray([
        [lo[0] + position[i][0] * scale[0],
         lo[1] + position[i][1] * scale[1],
         lo[2] + position[i][2] * scale[2]]
        for i in range(len(position))
    ], dtype=np.float64)

    # Face-area weighted normals from the reconstructed world positions.
    area = np.zeros((len(points), 3), dtype=np.float64)
    for a, b, c, d in quads:
        n = _cross(world[c] - world[a], world[d] - world[b])
        for vi in (a, b, c, d):
            area[vi] += n
    region = shading_region(quads, fitted)
    filter_normals(quads, region, area)

    vertex_normals = np.zeros((len(points), 3), dtype=np.float64)
    for i in range(len(points)):
        continuous = bool(region[i])
        n = area[i].copy() if continuous else area[i] + 0.68 * authored[i]
        if float(np.dot(n, n)) < 0.00001:
            n = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        n = _unit(n)
        if not continuous:
            n = _oct_snap(n)
        vertex_normals[i] = n

    loop_normals = [[tuple(vertex_normals[vi]) for vi in q] for q in quads]
    return {
        "vertices": [tuple(v) for v in world],
        "quads": quads,
        "colors": colors,
        "normals": [tuple(n) for n in vertex_normals],
        "loop_normals": loop_normals,
        "scale": scale,
        "min_bounds": lo,
        "smooth_vertices": len(points),
        "smooth_faces": len(quads),
    }
