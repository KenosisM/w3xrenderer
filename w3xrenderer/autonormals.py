"""Smooth voxel lighting normals.

This is a Python port of Weaver's js/core/autonormals.js, itself a port of
VXLSE's Tangent Plane AutoNormals v8.4.  It operates on a dense voxel color
grid and returns a parallel normal-index grid.  The normal table used here is
Weaver's 244-entry RA2 table (mode 5 in vxl_normals.py).
"""

from __future__ import annotations

from collections import deque

import numpy as np

from .vxl_normals import NORMALS


RA2_MAGIC_NUMBER = 3.5449077018110320545963349666812
PESO = (0.0, 0.000001, 0.0001, 0.01, 1.0, 0.1)
PESO_SUPERFICIE = 1.0
PESO_PARTE_DO_VOLUME = 0.1
C_TAMANHO_RAYCASTING = 12


def _flood_fill(m: np.ndarray, W: int, H: int, D: int, sx: int, sy: int, sz: int, target: int):
    start = m[sx, sy, sz]
    m[sx, sy, sz] = target
    queue = deque([(sx, sy, sz)])
    while queue:
        x, y, z = queue.popleft()
        for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
            nx, ny, nz = x + dx, y + dy, z + dz
            if nx < 0 or nx >= W or ny < 0 or ny >= H or nz < 0 or nz >= D:
                continue
            if m[nx, ny, nz] == target:
                continue
            m[nx, ny, nz] = target
            queue.append((nx, ny, nz))


def _map_influences(map_arr: np.ndarray, used_pad: np.ndarray):
    W, H, D = used_pad.shape
    for x in range(W):
        for y in range(H):
            idx = np.flatnonzero(used_pad[x, y])
            if idx.size:
                map_arr[x, y, int(idx[0]):int(idx[-1]) + 1] += 1
    for y in range(H):
        for z in range(D):
            idx = np.flatnonzero(used_pad[:, y, z])
            if idx.size:
                map_arr[int(idx[0]):int(idx[-1]) + 1, y, z] += 1
    for x in range(W):
        for z in range(D):
            idx = np.flatnonzero(used_pad[x, :, z])
            if idx.size:
                map_arr[x, int(idx[0]):int(idx[-1]) + 1, z] += 1


def _map_surfaces(map_arr: np.ndarray, W: int, H: int, D: int, value: int = 4):
    for z in range(D):
        for y in range(H):
            for x in range(W):
                if map_arr[x, y, z] != value:
                    continue
                all_inside = True
                for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                    nx, ny, nz = x + dx, y + dy, z + dz
                    if nx < 0 or nx >= W or ny < 0 or ny >= H or nz < 0 or nz >= D:
                        all_inside = False
                        break
                    if map_arr[nx, ny, nz] < value:
                        all_inside = False
                        break
                if all_inside:
                    map_arr[x, y, z] = 5


def _generate_filter(radius: float, alcance: int):
    size = 2 * alcance + 1
    fx = np.zeros((size, size, size), dtype=np.float32)
    fy = np.zeros((size, size, size), dtype=np.float32)
    fz = np.zeros((size, size, size), dtype=np.float32)
    for z in range(size):
        for y in range(size):
            for x in range(size):
                dx = x - alcance
                dy = y - alcance
                dz = z - alcance
                d = (dx * dx + dy * dy + dz * dz) ** 0.5
                if d > 0 and d <= radius:
                    d3 = d * d * d
                    fx[x, y, z] = (alcance - x) / d3 if alcance != x else 0.0
                    fy[x, y, z] = (alcance - y) / d3 if alcance != y else 0.0
                    fz[x, y, z] = (alcance - z) / d3 if alcance != z else 0.0
    return fx, fy, fz


def _plane_ranges(plane: str, alcance: int, limit_min, limit_max, size: int):
    lo = limit_min[:]
    hi = limit_max[:]
    first = lambda k: (max(0, lo[k]), min(size - 1, alcance))
    second = lambda k: (max(0, alcance), min(size - 1, hi[k]))
    full = lambda k: (max(0, lo[k]), min(size - 1, hi[k]))
    if plane == "yz":
        p1, p2 = 1, 2
    elif plane == "xz":
        p1, p2 = 0, 2
    else:
        p1, p2 = 0, 1
    other = next(k for k in (0, 1, 2) if k not in (p1, p2))
    out = []
    for m1, m2 in ((False, False), (False, True), (True, False), (True, True)):
        ranges = [(0, 0), (0, 0), (0, 0)]
        ranges[p1] = second(p1) if m1 else first(p1)
        ranges[p2] = second(p2) if m2 else first(p2)
        ranges[other] = full(other)
        out.append(ranges)
    return out


def _tangent_corner(fx, fy, fz, sup, alcance, limit_min, limit_max, plane: str):
    sw = [0.0, 0.0, 0.0]
    nw = [0.0, 0.0, 0.0]
    se = [0.0, 0.0, 0.0]
    ne = [0.0, 0.0, 0.0]
    fs = fx.shape[0]
    ranges = _plane_ranges(plane, alcance, limit_min, limit_max, fs)
    for q in range(4):
        out = (sw, nw, se, ne)[q]
        rr = ranges[q]
        for a in range(rr[0][0], rr[0][1] + 1):
            for b in range(rr[1][0], rr[1][1] + 1):
                for c in range(rr[2][0], rr[2][1] + 1):
                    if not (0 <= a < fs and 0 <= b < fs and 0 <= c < fs):
                        continue
                    if not sup[a, b, c]:
                        continue
                    out[0] += fx[a, b, c]
                    out[1] += fy[a, b, c]
                    out[2] += fz[a, b, c]
    return sw, nw, se, ne


def _detect_continuous(map_arr, fx, fy, fz, sup, gx, gy, gz, pmin_x, pmin_y, pmin_z,
                       W, H, D, limit_min, limit_max):
    fs = fx.shape[0]
    visitas = np.zeros((fs, fs, fs), dtype=np.uint8)
    sup.fill(0)
    middle = fs // 2
    sup[middle, middle, middle] = 1
    visitas[middle, middle, middle] = 1
    queue = [(gx, gy, gz, 0, 0, 0)]
    head = 0

    def add(mx, my, mz, xd, yd, zd, qx, qy, qz):
        if not (0 <= mx < W and 0 <= my < H and 0 <= mz < D):
            return
        if not (0 <= qx <= fs - 1 and 0 <= qy <= fs - 1 and 0 <= qz <= fs - 1):
            return
        if visitas[qx, qy, qz]:
            return
        visitas[qx, qy, qz] = 1
        mv = float(map_arr[mx, my, mz])
        fv = bool(fx[qx, qy, qz] != 0 or fy[qx, qy, qz] != 0 or fz[qx, qy, qz] != 0)
        if mv >= PESO_SUPERFICIE and fv:
            queue.append((mx, my, mz, xd, yd, zd))
            if qx > limit_max[0]:
                limit_max[0] = qx
            elif qx < limit_min[0]:
                limit_min[0] = qx
            if qy > limit_max[1]:
                limit_max[1] = qy
            elif qy < limit_min[1]:
                limit_min[1] = qy
            if qz > limit_max[2]:
                limit_max[2] = qz
            elif qz < limit_min[2]:
                limit_min[2] = qz
            sup[qx, qy, qz] = 1
        else:
            sup[qx, qy, qz] = 0

    while head < len(queue):
        xx, yy, zz, xd, yd, zd = queue[head]
        head += 1
        px, py, pz = xx - pmin_x, yy - pmin_y, zz - pmin_z
        if xd != -1:
            add(xx + 1, yy, zz, 1, yd, zd, px + 1, py, pz)
        if xd != 1:
            add(xx - 1, yy, zz, -1, yd, zd, px - 1, py, pz)
        if yd != -1:
            add(xx, yy + 1, zz, xd, 1, zd, px, py + 1, pz)
            if xd != -1:
                add(xx + 1, yy + 1, zz, 1, 1, zd, px + 1, py + 1, pz)
            if xd != 1:
                add(xx - 1, yy + 1, zz, -1, 1, zd, px - 1, py + 1, pz)
        if yd != 1:
            add(xx, yy - 1, zz, xd, -1, zd, px, py - 1, pz)
            if xd != -1:
                add(xx + 1, yy - 1, zz, 1, -1, zd, px + 1, py - 1, pz)
            if xd != 1:
                add(xx - 1, yy - 1, zz, -1, -1, zd, px - 1, py - 1, pz)
        if zd != -1:
            add(xx, yy, zz + 1, xd, yd, 1, px, py, pz + 1)
            if xd != -1:
                add(xx + 1, yy, zz + 1, 1, yd, 1, px + 1, py, pz + 1)
            if xd != 1:
                add(xx - 1, yy, zz + 1, 1, yd, 1, px - 1, py, pz + 1)
            if yd != -1:
                add(xx, yy + 1, zz + 1, xd, 1, 1, px, py + 1, pz + 1)
                if xd != -1:
                    add(xx + 1, yy + 1, zz + 1, 1, 1, 1, px + 1, py + 1, pz + 1)
                if xd != 1:
                    add(xx - 1, yy + 1, zz + 1, -1, 1, 1, px - 1, py + 1, pz + 1)
            elif yd != 1:
                add(xx, yy - 1, zz + 1, xd, -1, 1, px, py - 1, pz + 1)
                if xd == 1:
                    add(xx + 1, yy - 1, zz + 1, 1, -1, 1, px + 1, py - 1, pz + 1)
                if xd == -1:
                    add(xx - 1, yy - 1, zz + 1, -1, -1, 1, px - 1, py - 1, pz + 1)
        if zz != 1:
            add(xx, yy, zz - 1, xd, yd, -1, px, py, pz - 1)
            if xd != -1:
                add(xx + 1, yy, zz - 1, -1, yd, -1, px + 1, py, pz - 1)
            if xd != 1:
                add(xx - 1, yy, zz - 1, -1, yd, -1, px - 1, py, pz - 1)
            if yd != -1:
                add(xx, yy + 1, zz - 1, xd, 1, -1, px, py + 1, pz - 1)
                if xd != -1:
                    add(xx + 1, yy + 1, zz - 1, 1, 1, -1, px + 1, py + 1, pz - 1)
                else:
                    if xd != 1:
                        add(xx - 1, yy + 1, zz - 1, -1, 1, -1, px - 1, py + 1, pz - 1)
            if yd != 1:
                add(xx, yy - 1, zz - 1, xd, -1, -1, px, py - 1, pz - 1)
                if xd != -1:
                    add(xx + 1, yy - 1, zz - 1, 1, -1, -1, px + 1, py - 1, pz - 1)
                if xd != 1:
                    add(xx - 1, yy - 1, zz - 1, -1, -1, -1, px - 1, py - 1, pz - 1)


def _point_value(map_arr, last, x, y, z, W, H, D):
    ix, iy, iz = int(x), int(y), int(z)
    if ix < 0 or ix >= W or iy < 0 or iy >= H or iz < 0 or iz >= D:
        return 0.0
    if last[0] == ix and last[1] == iy and last[2] == iz:
        return 0.0
    last[0], last[1], last[2] = ix, iy, iz
    value = float(map_arr[ix, iy, iz])
    if value >= PESO_PARTE_DO_VOLUME:
        value = PESO_SUPERFICIE
    return value if value == PESO_SUPERFICIE else 0.0


def _normal_id(table: np.ndarray, x: float, y: float, z: float) -> int:
    diff = table - np.array([x, y, z], dtype=np.float64)
    dist = np.sum(diff * diff, axis=1)
    return int(np.argmin(dist))


def _apply_filter(map_arr, fx, fy, fz, alcance, vx, vy, vz, W, H, D,
                  normal_table, normal_grid):
    fs = fx.shape[0]
    sup = np.zeros((fs, fs, fs), dtype=np.uint8)
    x, y, z = alcance + vx, alcance + vy, alcance + vz
    limit_min = [fs - 1, fs - 1, fs - 1]
    limit_max = [0, 0, 0]
    _detect_continuous(
        map_arr, fx, fy, fz, sup, x, y, z, vx, vy, vz, W, H, D, limit_min, limit_max
    )
    problematic = 0
    for axis in range(3):
        if limit_max[axis] - limit_min[axis] < 3:
            problematic += 1
    nx = ny = nz = 0.0
    if problematic == 3:
        pass
    elif problematic == 2:
        if limit_max[0] - limit_min[0] < 1:
            nx = 1.0
        if limit_max[1] - limit_min[1] < 1:
            ny = 1.0
        if limit_max[2] - limit_min[2] < 1:
            nz = 1.0
        if nx == 0 and ny == 0 and nz == 0:
            for a in range(max(0, alcance - 1), min(fs - 1, alcance + 1) + 1):
                for b in range(max(0, alcance - 1), min(fs - 1, alcance + 1) + 1):
                    for c in range(max(0, alcance - 1), min(fs - 1, alcance + 1) + 1):
                        if sup[a, b, c]:
                            nx += fx[a, b, c]
                            ny += fy[a, b, c]
                            nz += fz[a, b, c]
    else:
        # Four bucket sums use the same sign rules as the VXLSE port.
        ne_x = ne_y = ne_z = 0.0
        sw_x = sw_y = sw_z = 0.0
        for a in range(fs):
            for b in range(fs):
                for c in range(fs):
                    if not sup[a, b, c]:
                        continue
                    vx_ = fx[a, b, c]
                    vy_ = fy[a, b, c]
                    vz_ = fz[a, b, c]
                    if vx_ >= 0:
                        ne_x += vx_
                    else:
                        sw_x += vx_
                    if vy_ >= 0:
                        ne_y += vy_
                    else:
                        sw_y += vy_
                    if vz_ >= 0:
                        ne_z += vz_
                    else:
                        sw_z += vz_
        d_x = ne_x - sw_x
        d_y = ne_y - sw_y
        d_z = ne_z - sw_z
        if d_x > d_y:
            plane = "xy" if d_y > d_z else "xz"
        elif d_x > d_z:
            plane = "xy"
        else:
            plane = "yz"
        sw, nw, se, ne = _tangent_corner(fx, fy, fz, sup, alcance, limit_min, limit_max, plane)
        nx = (ne[1] - se[1]) * (sw[2] - se[2]) - (sw[1] - se[1]) * (ne[2] - se[2])
        ny = (ne[2] - se[2]) * (sw[0] - se[0]) - (sw[2] - se[2]) * (ne[0] - se[0])
        nz = (ne[0] - se[0]) * (sw[1] - se[1]) - (sw[0] - se[0]) * (ne[1] - se[1])
        if nx == 0 and ny == 0 and nz == 0:
            nx = (nw[1] - ne[1]) * (se[2] - ne[2]) - (se[1] - ne[1]) * (nw[2] - ne[2])
            ny = (nw[2] - ne[2]) * (se[0] - ne[0]) - (se[2] - ne[2]) * (nw[0] - ne[0])
            nz = (nw[0] - ne[0]) * (se[1] - ne[1]) - (se[0] - ne[0]) * (nw[1] - ne[1])
        if nx == 0 and ny == 0 and nz == 0:
            nx = (sw[1] - nw[1]) * (ne[2] - nw[2]) - (ne[1] - nw[1]) * (sw[2] - nw[2])
            ny = (sw[2] - nw[2]) * (ne[0] - nw[0]) - (ne[2] - nw[2]) * (sw[0] - nw[0])
            nz = (sw[0] - nw[0]) * (ne[1] - nw[1]) - (ne[0] - nw[0]) * (sw[1] - nw[1])
        if nx == 0 and ny == 0 and nz == 0:
            nx = (se[1] - sw[1]) * (nw[2] - sw[2]) - (nw[1] - sw[1]) * (se[2] - sw[2])
            ny = (se[2] - sw[2]) * (nw[0] - sw[0]) - (nw[2] - sw[2]) * (se[0] - sw[0])
            nz = (se[0] - sw[0]) * (nw[1] - sw[1]) - (nw[0] - sw[0]) * (se[1] - sw[1])
    length = (nx * nx + ny * ny + nz * nz) ** 0.5
    if length > 0:
        nx, ny, nz = nx / length, ny / length, nz / length
    center_x, center_y, center_z = x + 0.5, y + 0.5, z + 0.5
    pos_x, pos_y, pos_z = center_x, center_y, center_z
    op_x, op_y, op_z = center_x, center_y, center_z
    last = [x, y, z]
    last_op = [x, y, z]
    direction = 0.0
    for _ in range(C_TAMANHO_RAYCASTING):
        pos_x += nx
        pos_y += ny
        pos_z += nz
        op_x -= nx
        op_y -= ny
        op_z -= nz
        direction += _point_value(map_arr, last, pos_x, pos_y, pos_z, W, H, D)
        direction -= _point_value(map_arr, last_op, op_x, op_y, op_z, W, H, D)
    if direction > 0 or (direction == 0 and nz < 0):
        nx, ny, nz = -nx, -ny, -nz
    normal_grid[vx, vy, vz] = _normal_id(normal_table, nx, ny, nz)


def auto_normals(grid: np.ndarray, normal_table: np.ndarray | None = None) -> np.ndarray:
    """Return a normal-index grid for a dense VOX/VXL color grid.

    ``grid`` is indexed [x, y, z] with 0 = empty.  Non-surface voxels keep
    normal index 0.
    """
    grid = np.asarray(grid, dtype=np.uint8)
    xs, ys, zs = grid.shape
    if normal_table is None:
        normal_table = np.asarray(NORMALS[5], dtype=np.float64)
    used = grid != 0
    alcance = int(RA2_MAGIC_NUMBER)
    W, H, D = xs + 2 * alcance, ys + 2 * alcance, zs + 2 * alcance
    used_pad = np.zeros((W, H, D), dtype=bool)
    used_pad[alcance:alcance + xs, alcance:alcance + ys, alcance:alcance + zs] = used
    map_arr = np.zeros((W, H, D), dtype=np.float32)
    map_arr[used_pad] = 1.0
    filled = np.ones((W, H, D), dtype=np.uint8)
    filled[used_pad] = 0
    _flood_fill(filled, W, H, D, 0, 0, 0, 0)
    map_arr[filled == 1] = 1.0
    _map_influences(map_arr, used_pad)
    _map_surfaces(map_arr, W, H, D)
    map_arr = np.asarray(PESO, dtype=np.float32)[map_arr.astype(np.int32)]
    fx, fy, fz = _generate_filter(RA2_MAGIC_NUMBER, alcance)
    normal_grid = np.zeros((xs, ys, zs), dtype=np.uint8)
    for z in range(zs):
        for y in range(ys):
            for x in range(xs):
                if not used[x, y, z]:
                    continue
                if map_arr[x + alcance, y + alcance, z + alcance] != PESO_SUPERFICIE:
                    continue
                _apply_filter(
                    map_arr, fx, fy, fz, alcance, x, y, z, W, H, D,
                    normal_table, normal_grid,
                )
    return normal_grid
