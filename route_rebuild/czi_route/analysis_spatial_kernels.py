"""Local physical point-pattern descriptors; no fitted biological model."""
from __future__ import annotations

import numpy as np
from scipy.spatial import cKDTree
from scipy.stats import qmc, rankdata

from .analysis_spatial_geometry import nearest
from .core import RouteError
from .analysis_contracts import require


def radii(window, spacing_zyx):
    step = float(max(spacing_zyx))
    maximum = min(25., float(np.min(window.upper-window.lower))/2)
    return np.arange(1, int(np.ceil(maximum/step)))*step


def safe_fraction(numerator, denominator):
    a, b = np.broadcast_arrays(np.asarray(numerator, float), np.asarray(denominator, float))
    return np.divide(a, b, out=np.full(a.shape, np.nan), where=b > 0)


def neighbours(a, b, a_ids, b_ids, window, rs, *, same=False, boundary=lambda: None,
               excluded_links=None):
    a, b = np.asarray(a, float).reshape(-1, 3), np.asarray(b, float).reshape(-1, 3)
    clear = window.clearance(a, boundary)
    distance, ids = nearest(a, b, a_ids, b_ids, same)
    counts = np.zeros((len(a), len(rs)), int)
    # Blocks avoid a project-wide distance matrix and retain distinct zero pairs.
    for start in range(0, len(a), 256):
        boundary(); chunk = a[start:start+256]
        if not len(b):
            continue
        d = np.linalg.norm(chunk[:, None, :]-b[None, :, :], axis=2)
        if same:
            self_pair = np.asarray(a_ids[start:start+len(chunk)], object)[:, None] == np.asarray(b_ids, object)[None, :]
            d[self_pair] = np.inf
        if excluded_links:
            for i in range(len(chunk)):
                for j in range(len(b)):
                    if (a_ids[start+i], b_ids[j]) in excluded_links:
                        d[i, j] = np.inf
            k = np.argmin(d, axis=1)
            distance[start:start+len(chunk)] = d[np.arange(len(chunk)), k]
            for i, j in enumerate(k):
                ids[start+i] = b_ids[j] if np.isfinite(d[i, j]) else None
        for k, r in enumerate(rs):
            counts[start:start+len(chunk), k] = (d <= r).sum(axis=1)
    eligible = clear[:, None] > np.asarray(rs)[None, :]
    denominator = eligible.sum(axis=0)
    g_num = (eligible & (distance[:, None] <= np.asarray(rs)[None, :])).sum(axis=0)
    n_num = (counts*eligible).sum(axis=0)
    sphere = 4*np.pi/3*np.asarray(rs)**3
    density = safe_fraction(n_num, denominator*sphere)
    enrichment = density/(len(b)/window.volume) if len(b) and window.volume else np.full(len(rs), np.nan)
    return dict(distance=distance, neighbour_ids=ids, clearance=clear, counts=counts,
                G=safe_fraction(g_num, denominator), G_numerator=g_num,
                eligible=eligible, denominator=denominator,
                neighbours_numerator=n_num, eta_um3=density, enrichment=enrichment)


def pair_statistics(points, ids, window, rs, marks=None, *, boundary=lambda: None):
    points = np.asarray(points, float).reshape(-1, 3)
    rs = np.asarray(rs, float)
    n = len(points)
    result = {k: np.full(len(rs), np.nan) for k in ('K', 'g', 'Az', 'cos2theta')}
    result.update(pair_count=np.zeros(len(rs), int), weight_sum=np.zeros(len(rs)),
                  K_numerator=np.zeros(len(rs)), zero_pairs=0, zero_K=0., marks={})
    for name, values in (marks or {}).items():
        result['marks'][name] = dict(gamma=np.full(len(rs), np.nan),
            pair_count=np.zeros(len(rs), int), numerator=np.zeros(len(rs)),
            weight_sum=np.zeros(len(rs)), eligible=int(np.isfinite(values).sum()))
    if n < 2 or not len(rs):
        return result
    pairs = cKDTree(points).query_pairs(float(rs[-1]), output_type='ndarray')
    if len(pairs):
        delta = points[pairs[:, 1]]-points[pairs[:, 0]]
        distance = np.linalg.norm(delta, axis=1)
        try:
            overlaps = window.overlap(delta)
        except RouteError as error:
            if error.code not in ('SPATIAL_INTERSECTION_UNSUPPORTED', 'SPATIAL_GEOMETRY_BUDGET'): raise
            result['reason'] = error.code
            return result
        # A zero overlap is an unsupported exact weight, never an approximate one.
        if (overlaps <= 0).any():
            result['reason'] = 'TRANSLATION_OVERLAP_ZERO'
            return result
        weight = 1/overlaps
    else:
        delta = np.empty((0, 3)); distance = weight = np.empty(0)
    result['zero_pairs'] = int((distance == 0).sum())*2
    factor = window.volume**2/(n*(n-1))
    result['zero_K'] = float(factor*2*weight[distance == 0].sum())
    for k, r in enumerate(rs):
        boundary(); chosen = distance <= r
        result['K_numerator'][k] = 2*weight[chosen].sum()
        result['K'][k] = factor*result['K_numerator'][k]
        previous = rs[k-1] if k else 0.
        shell = (distance > previous) & (distance <= r)
        w = weight[shell]; v = delta[shell]; d = distance[shell]
        result['pair_count'][k] = int(shell.sum())*2
        result['weight_sum'][k] = float(2*w.sum())
        result['g'][k] = (factor*2*w.sum())/(4*np.pi/3*(r**3-previous**3))
        if len(w):
            result['Az'][k] = float(np.dot(w, (v[:, 2]/d)**2)/w.sum())
            xy = v[:, 0]**2+v[:, 1]**2
            valid = xy > 0
            if valid.any():
                result['cos2theta'][k] = float(np.dot(w[valid],
                    (v[valid, 0]**2-v[valid, 1]**2)/xy[valid])/w[valid].sum())
    for name, values in (marks or {}).items():
        values = np.asarray(values, float); valid = np.isfinite(values)
        ranks = np.full(n, np.nan)
        ranks[valid] = (rankdata(values[valid], method='average')-.5)/valid.sum() if valid.any() else []
        output = dict(gamma=np.full(len(rs), np.nan), pair_count=np.zeros(len(rs), int),
                      numerator=np.zeros(len(rs)), weight_sum=np.zeros(len(rs)), eligible=int(valid.sum()))
        valid_pairs = valid[pairs[:, 0]] & valid[pairs[:, 1]] if len(pairs) else np.zeros(0, bool)
        for k, r in enumerate(rs):
            selected = valid_pairs & (distance > (rs[k-1] if k else 0)) & (distance <= r)
            w = weight[selected]; pp = pairs[selected]
            num = float(np.dot(w, (ranks[pp[:, 0]]-ranks[pp[:, 1]])**2)) if len(w) else 0.
            output['numerator'][k] = num
            output['weight_sum'][k] = float(w.sum())
            output['pair_count'][k] = len(w)
            if w.sum() > 0:
                output['gamma'][k] = num/(2*w.sum())
        result['marks'][name] = output
    return result


def spearman_values(x, y):
    x, y = np.asarray(x, float), np.asarray(y, float)
    valid = np.isfinite(x) & np.isfinite(y)
    a, b = rankdata(x[valid]), rankdata(y[valid])
    if len(a) < 3 or np.ptp(a) == 0 or np.ptp(b) == 0:
        return None, int(valid.sum()), 'INSUFFICIENT_NONCONSTANT_PAIRS'
    return float(np.corrcoef(a, b)[0, 1]), int(valid.sum()), None


def empty_space(points, window, rs, seed, *, minimum_power=14, maximum_power=18,
                tolerance=.01, boundary=lambda: None):
    engine = qmc.Sobol(4, scramble=True, rng=np.random.default_rng(seed))
    probes = engine.random_base2(maximum_power)
    # Physical-volume transform is independent of foreground.
    points_q = window.uniform(probes)
    tree = cKDTree(points) if len(points) else None
    clear = np.empty(len(points_q)); d = np.empty(len(points_q)); processed = 0
    previous = None
    for power in range(minimum_power, maximum_power+1):
        boundary(); n = 2**power
        new = points_q[processed:n]
        clear[processed:n] = window.clearance(new, boundary)
        d[processed:n] = tree.query(new)[0] if tree else np.inf
        processed = n
        eligible = clear[:n, None] > np.asarray(rs)[None, :]
        denominator = eligible.sum(axis=0)
        numerator = (eligible & (d[:n, None] <= np.asarray(rs)[None, :])).sum(axis=0)
        values = safe_fraction(numerator, denominator)
        supported = denominator > 0
        change = None
        if previous is not None:
            same_support = np.array_equal(np.isfinite(previous), supported)
            change = float(np.max(np.abs(previous[supported]-values[supported]))) if supported.any() and same_support else 0. if same_support else np.inf
            if change <= tolerance:
                break
        previous = values
    stable = change is not None and change <= tolerance
    return dict(F=values, denominator=denominator, numerator=numerator, points=points_q[:n],
                clearance=clear[:n], probes=n, change=change,
                state='OBSERVED' if stable else 'INSUFFICIENT_ACCURACY', seed=seed)


def probe_curve(points, probe_points, probe_clearance, rs):
    d = cKDTree(points).query(probe_points)[0] if len(points) else np.full(len(probe_points), np.inf)
    eligible = probe_clearance[:, None] > np.asarray(rs)[None, :]
    return safe_fraction((eligible & (d[:, None] <= np.asarray(rs)[None, :])).sum(0), eligible.sum(0))


class ConditionalSampler:
    """Preserve identities/Z/marks; only XY is randomised in exact W_i sections."""
    def __init__(self, points, window, frames=None, model='M0', block_origin=None):
        self.points = np.asarray(points, float).reshape(-1, 3)
        self.regions = []
        frames = frames if frames is not None else [None]*len(points)
        require(len(frames) == len(points), 'SPATIAL_CONDITIONAL_FRAME', 'Не совпало число индивидуальных областей.')
        origin = window.lower[:2] if block_origin is None else np.asarray(block_origin, float)
        for point, frame in zip(self.points, frames):
            block = None
            if model == 'M1':
                low = origin+np.floor((point[:2]-origin)/50.)*50.
                block = (low, low+50.)
            self.regions.append(window.xy_regions(point[2], frame, block))

    def sample(self, seed):
        rng = np.random.default_rng(seed); output = self.points.copy()
        for i, (boxes, cumulative) in enumerate(self.regions):
            u = rng.random(3); index = min(np.searchsorted(cumulative, u[0], side='right'), len(boxes)-1)
            output[i, :2] = boxes[index, :2]+u[1:]*(boxes[index, 2:]-boxes[index, :2])
        return output
