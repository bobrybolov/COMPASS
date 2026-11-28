"""Conservative preregistered conditional Monte Carlo tests and full-family Holm."""
from __future__ import annotations

import math
import numpy as np
from scipy.stats import rankdata

from .analysis_contracts import require


def required_B(m, alpha=.05):
    require(type(m) is int and m >= 0 and 0 < alpha < 1, 'SPATIAL_HYPOTHESES', 'Неверное семейство.')
    return max(0, math.ceil(m/alpha)-1)


def global_envelope(observed, simulated, alpha=.05):
    observed = np.asarray(observed, float)
    simulated = np.asarray(simulated, float)
    require(simulated.ndim == 2 and simulated.shape[1:] == observed.shape,
            'SPATIAL_ENVELOPE', 'Не совпали закреплённые радиусы.')
    require(len(simulated) and len(observed) and np.isfinite(observed).all()
            and np.isfinite(simulated).all(), 'SPATIAL_ENVELOPE_MISSING',
            'Global envelope требует полный заранее закреплённый вектор.')
    curves = np.vstack([observed, simulated])
    low = rankdata(curves, method='min', axis=0)
    high = rankdata(-curves, method='min', axis=0)
    extreme = np.minimum(low, high).min(axis=1)
    # Including the observed curve prevents zero p-values. All extreme-rank
    # ties count against rejection: the p+ endpoint is intentionally conservative.
    p_plus = float((extreme <= extreme[0]).sum()/len(curves))
    p_minus = float((extreme < extreme[0]).sum()/len(curves))
    levels = np.unique(extreme)
    critical = max(k for k in levels if (extreme < k).sum()/len(curves) <= alpha)
    retained = curves[extreme >= critical]
    return dict(p_value=p_plus, p_interval=[p_minus, p_plus], minimum_p=1/len(curves),
                critical_rank=float(critical), lower=retained.min(0).tolist(),
                upper=retained.max(0).tolist(), B=len(simulated),
                ties='CONSERVATIVE_EXTREME_RANK_P_PLUS',
                reject_unadjusted=p_plus <= alpha, alpha=alpha)


def holm(rows, alpha=.05):
    """Missing preregistered tests remain in m, with p=1 for correction only."""
    m = len(rows)
    ordered = sorted(enumerate(rows), key=lambda item: (
        1. if item[1].get('p_value') is None else item[1]['p_value'], item[1]['hypothesis_id']))
    out = [dict(r, family_size=m, alpha=alpha) for r in rows]
    running = 0.
    for rank, (index, row) in enumerate(ordered):
        p = row.get('p_value')
        running = min(1., max(running, (m-rank)*(1. if p is None else p)))
        out[index]['p_holm'] = running if p is not None else None
        out[index]['reject'] = running <= alpha if p is not None else None
        out[index]['missing_retained_in_family'] = p is None
    return out
