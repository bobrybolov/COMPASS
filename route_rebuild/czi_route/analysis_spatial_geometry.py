"""Exact axis-aligned observation support, including holes and acquired-Z gaps.

The disjoint boxes represent physical voxel footprints, not foreground or a
bounding-box approximation. Internal cell faces are absent from clearance.
"""
from __future__ import annotations

import numpy as np
from scipy.spatial import cKDTree

from .analysis_contracts import require


def rectangles(mask):
    """Disjoint integer [row0,col0,row1,col1] rectangles of a boolean plane."""
    active, result = {}, []
    for row, values in enumerate(np.asarray(mask, bool)):
        edges = np.flatnonzero(np.diff(np.r_[False, values, False]))
        runs = {(int(a), int(b)) for a, b in edges.reshape(-1, 2)}
        for run in list(active):
            if run not in runs:
                result.append((active.pop(run), run[0], row, run[1]))
        for run in runs:
            active.setdefault(run, row)
    for run, start in active.items():
        result.append((start, run[0], len(mask), run[1]))
    return sorted(result)


class Window:
    def __init__(self, edges_xyz, occupied_zyx):
        self.edges = tuple(np.asarray(e, float) for e in edges_xyz)
        self.occupied = np.asarray(occupied_zyx, bool)
        require(all(len(e) >= 2 and np.isfinite(e).all() and (np.diff(e) > 0).all()
                    for e in self.edges), 'SPATIAL_GRID', 'Неверные физические границы.')
        require(self.occupied.shape == tuple(len(e)-1 for e in self.edges[::-1]),
                'SPATIAL_SUPPORT', 'Support не совпадает с физической сеткой.')
        self.lower = np.array([e[0] for e in self.edges])
        self.upper = np.array([e[-1] for e in self.edges])
        self.boxes = self._boxes()
        if len(self.boxes):
            self.lower = self.boxes[:, :3].min(axis=0)
            self.upper = self.boxes[:, 3:].max(axis=0)
        self.volumes = np.prod(self.boxes[:, 3:]-self.boxes[:, :3], axis=1)
        self.volume = float(self.volumes.sum())
        self._faces = None

    @classmethod
    def from_grid(cls, support, grid, frame):
        support = np.asarray(support)
        p = np.asarray(grid['spacing_zyx_um'], float)
        o = np.asarray(grid['origin_xyz_um'], float)[::-1]
        z = np.asarray(grid['context_source_z'])
        require(support.ndim == 3 and np.isin(support, [0, 1]).all()
                and grid.get('axes') == 'ZYX'
                and grid.get('coordinate_convention') == 'VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF'
                and grid.get('shape_yx') == list(support.shape[1:])
                and len(z) == support.shape[0] and np.issubdtype(z.dtype, np.integer)
                and (np.diff(z) > 0).all() and np.isfinite(p).all() and (p > 0).all()
                and np.isfinite(o).all(), 'SPATIAL_GRID', 'Неизвестная acquired-сетка.')
        lo = np.asarray(frame['lower_xyz_um'], float)[::-1]
        hi = np.asarray(frame['upper_xyz_um'], float)[::-1]
        require(np.isfinite(lo).all() and np.isfinite(hi).all() and (hi > lo).all(),
                'SPATIAL_EMPTY_WINDOW', 'Область пуста или не определена.')
        vectors, indices = [], []
        for axis, n in enumerate(support.shape):
            cell = z if axis == 0 else np.arange(n)
            # Adjacent physical cells share *one* canonical edge expression.
            # start + pitch and (index + 1)*pitch differ by ulps for native
            # non-binary pitches; treating both as distinct coordinates creates
            # artificial holes and even drops whole intervals. Never round or
            # close genuine support gaps to work around that error.
            start = o[axis]+cell*p[axis]
            end = o[axis]+(cell+1)*p[axis]
            a, b = np.maximum(start, lo[axis]), np.minimum(end, hi[axis])
            ix = np.flatnonzero(b > a)
            require(len(ix), 'SPATIAL_EMPTY_WINDOW', 'Нет наблюдаемых физических ячеек.')
            vectors.append(np.unique(np.r_[a[ix], b[ix]]))
            indices.append((ix, np.searchsorted(vectors[-1], a[ix])))
        occ = np.zeros(tuple(len(v)-1 for v in vectors), bool)
        occ[np.ix_(*(v[1] for v in indices))] = support[np.ix_(*(v[0] for v in indices))]
        return cls(vectors[::-1], occ)

    @classmethod
    def box(cls, lower, upper):
        return cls(tuple([a, b] for a, b in zip(lower, upper)), np.ones((1, 1, 1), bool))

    def _boxes(self):
        active, out = {}, []
        x, y, z = self.edges
        # Every cell of the already clipped *acquired* grid is observed.
        # The test includes explicit gap cells; it cannot close a hole.
        if self.occupied.all():
            return np.array([[x[0], y[0], z[0], x[-1], y[-1], z[-1]]])
        for iz, plane in enumerate(self.occupied):
            current = set(rectangles(plane))
            for key in list(active):
                if key not in current:
                    a, b, c, d = key
                    out.append([x[b], y[a], z[active.pop(key)], x[d], y[c], z[iz]])
            for key in current:
                active.setdefault(key, iz)
        for (a, b, c, d), iz in active.items():
            out.append([x[b], y[a], z[iz], x[d], y[c], z[-1]])
        require(len(out) <= 200000, 'SPATIAL_GEOMETRY_BUDGET', 'Слишком сложная точная опора.')
        return np.asarray(sorted(out), float).reshape(-1, 6)

    def same_support(self, other):
        return (all(np.array_equal(a, b) for a, b in zip(self.edges, other.edges))
                and np.array_equal(self.occupied, other.occupied))

    def contains(self, points):
        points = np.asarray(points, float).reshape(-1, 3)
        ijk = [np.searchsorted(e, points[:, a], side='right')-1
               for a, e in enumerate(self.edges)]
        valid = np.isfinite(points).all(axis=1)
        for ix, e in zip(ijk, self.edges):
            valid &= (ix >= 0) & (ix < len(e)-1)
        result = np.zeros(len(points), bool)
        v = np.flatnonzero(valid)
        result[v] = self.occupied[ijk[2][v], ijk[1][v], ijk[0][v]]
        return result

    def intersection_volume(self, lower, upper):
        return float(np.prod(np.maximum(0, np.minimum(self.boxes[:, 3:], upper)
                                        - np.maximum(self.boxes[:, :3], lower)), axis=1).sum())

    def overlap(self, shifts):
        shifts = np.asarray(shifts, float).reshape(-1, 3)
        if len(self.boxes) == 1:
            return np.prod(np.maximum(0, self.upper-self.lower-np.abs(shifts)), axis=1)
        require(len(self.boxes)**2 <= 10000000, 'SPATIAL_INTERSECTION_UNSUPPORTED',
                'Точный translation-вес превышает бюджет; приближение не подставляется.')
        result = np.zeros(len(shifts))
        for i, h in enumerate(shifts):
            for a in self.boxes:
                result[i] += np.prod(np.maximum(0, np.minimum(a[3:], self.boxes[:, 3:]+h)
                                                - np.maximum(a[:3], self.boxes[:, :3]+h)), axis=1).sum()
        return result

    def faces(self):
        if self._faces is not None:
            return self._faces
        out = []
        for axis in range(3):
            # Put the normal first, remaining dimensions in increasing XYZ.
            order = [2-axis] + [2-a for a in range(3) if a != axis]
            array = self.occupied.transpose(order)
            others = [a for a in range(3) if a != axis]
            zero = np.zeros(array.shape[1:], bool)
            for i in range(len(array)+1):
                left = array[i-1] if i else zero
                right = array[i] if i < len(array) else zero
                exposed = left ^ right
                if not exposed.any():
                    continue
                for a, b, c, d in rectangles(exposed):
                    lo = np.zeros(3); hi = np.zeros(3)
                    lo[axis] = hi[axis] = self.edges[axis][i]
                    lo[others[0]], hi[others[0]] = self.edges[others[0]][[a, c]]
                    lo[others[1]], hi[others[1]] = self.edges[others[1]][[b, d]]
                    out.append(np.r_[lo, hi])
        require(len(out) <= 400000, 'SPATIAL_GEOMETRY_BUDGET', 'Слишком много граней точной опоры.')
        self._faces = np.asarray(out).reshape(-1, 6)
        return self._faces

    def clearance(self, points, boundary=lambda: None):
        points = np.asarray(points, float).reshape(-1, 3)
        result = np.zeros(len(points))
        if not len(points) or not self.volume:
            return result
        if len(self.boxes) == 1:
            result = np.maximum(0, np.minimum(points-self.lower, self.upper-points).min(axis=1))
            result[~self.contains(points)] = 0
            return result
        faces = self.faces()
        for start in range(0, len(points), 32):
            boundary(); chunk = points[start:start+32]; best = np.full(len(chunk), np.inf)
            for j in range(0, len(faces), 8192):
                f = faces[j:j+8192]
                d = np.maximum(np.maximum(f[None, :, :3]-chunk[:, None],
                                          chunk[:, None]-f[None, :, 3:]), 0)
                best = np.minimum(best, np.einsum('ijk,ijk->ij', d, d).min(axis=1))
            result[start:start+len(chunk)] = np.sqrt(best)
        result[~self.contains(points)] = 0
        return result

    def uniform(self, unit_points):
        """Volume-weighted disjoint-box sampling; Sobol input has four columns."""
        u = np.asarray(unit_points, float)
        require(self.volume > 0 and u.ndim == 2 and u.shape[1] == 4,
                'SPATIAL_EMPTY_WINDOW', 'Нет положительного объёма для проб.')
        weights = np.cumsum(self.volumes)/self.volume
        ix = np.minimum(np.searchsorted(weights, u[:, 0], side='right'), len(weights)-1)
        return self.boxes[ix, :3]+u[:, 1:]*(self.boxes[ix, 3:]-self.boxes[ix, :3])

    def xy_regions(self, z, frame=None, block=None):
        b = self.boxes[(self.boxes[:, 2] <= z) & (z < self.boxes[:, 5])].copy()
        if frame is not None:
            lo, hi = np.asarray(frame['lower_xyz_um']), np.asarray(frame['upper_xyz_um'])
            require(lo[2] <= z < hi[2], 'SPATIAL_CONDITIONAL_Z', 'Z вне индивидуального guard-frame.')
            b[:, :3] = np.maximum(b[:, :3], lo); b[:, 3:] = np.minimum(b[:, 3:], hi)
        if block is not None:
            b[:, :2] = np.maximum(b[:, :2], block[0]); b[:, 3:5] = np.minimum(b[:, 3:5], block[1])
        area = np.prod(np.maximum(0, b[:, 3:5]-b[:, :2]), axis=1)
        b, area = b[area > 0], area[area > 0]
        require(len(b), 'SPATIAL_CONDITIONAL_SUPPORT_EMPTY', 'Нет допустимого XY при сохранённом Z.')
        return b[:, [0, 1, 3, 4]], np.cumsum(area)/area.sum()


def physical_mask_volume(labels, support, grid, frame, selected_ids=None):
    p = np.asarray(grid['spacing_zyx_um']); o = np.asarray(grid['origin_xyz_um'])[::-1]
    lo = np.asarray(frame['lower_xyz_um'])[::-1]; hi = np.asarray(frame['upper_xyz_um'])[::-1]
    vectors = []
    for axis, n in enumerate(labels.shape):
        cell = np.asarray(grid['context_source_z']) if axis == 0 else np.arange(n)
        starts = o[axis]+cell*p[axis]; ends = o[axis]+(cell+1)*p[axis]
        vectors.append(np.maximum(0, np.minimum(ends, hi[axis])-np.maximum(starts, lo[axis])))
    ix = [np.flatnonzero(v > 0) for v in vectors]
    if any(not len(v) for v in ix):
        return 0.
    sub = labels[np.ix_(*ix)]
    foreground = sub > 0 if selected_ids is None else np.isin(sub, selected_ids)
    valid = foreground & np.asarray(support, bool)[np.ix_(*ix)]
    return float(np.einsum('i,j,k,ijk->', *(v[i] for v, i in zip(vectors, ix)), valid, optimize=True))


def nearest(source_points, target_points, source_ids, target_ids, same_population=False):
    a = np.asarray(source_points, float).reshape(-1, 3)
    b = np.asarray(target_points, float).reshape(-1, 3)
    distances = np.full(len(a), np.inf); ids = [None]*len(a)
    if not len(a) or not len(b):
        return distances, ids
    # k=2 is sufficient for one unique self-ID, including coincident positions.
    k = min(2 if same_population else 1, len(b))
    d, ix = cKDTree(b).query(a, k=k)
    d, ix = np.asarray(d).reshape(len(a), k), np.asarray(ix).reshape(len(a), k)
    for i in range(len(a)):
        candidates = [(d[i, j], str(target_ids[ix[i, j]]), ix[i, j]) for j in range(k)
                      if not same_population or source_ids[i] != target_ids[ix[i, j]]]
        if candidates:
            distance, _, j = min(candidates)
            distances[i], ids[i] = float(distance), target_ids[j]
    return distances, ids
