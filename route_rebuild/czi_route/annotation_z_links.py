"""Conservative suggestions for acquired-plane annotation identities.

This is an operator aid, not the XY inference assembly route. Only accepted
labels participate. Neither geometry, support nor the acquisition grid changes.
"""
from collections import defaultdict
from copy import deepcopy
import hashlib
import math
from numbers import Real

import numpy as np
from scipy import ndimage

from .core import RouteError, canonical, identity

ALGORITHM = 'COMPASS_ANNOTATION_Z_LINK/1'
PROFILES = {
    '488_soma': dict(iou=.20, containment=.65, area_ratio=.20, radius=1., margin=.10, weight=.5),
    '647_soma': dict(iou=.20, containment=.65, area_ratio=.20, radius=1., margin=.10, weight=.5),
    'DAPI_nucleus': dict(iou=.35, containment=.65, area_ratio=.25, radius=.75, margin=.10, weight=.75),
}
REASONS = {
    'EXISTING': 'Уже связаны', 'UNKNOWN': 'Маска пересекает неизвестную поддержку',
    'DISCONNECTED': 'ID состоит из нескольких частей в XY', 'OVERLAP': 'Слабое перекрытие',
    'SHAPE': 'Большое изменение площади или положения', 'NOT_MUTUAL': 'Выбор не взаимный',
    'AMBIGUOUS': 'Близкий конкурирующий вариант', 'ANCHORS': 'Конфликт уже заданных ID',
    'COLLISION': 'Две маски одного Z оказались бы одним ID',
}


def require(condition, code, message):
    if not condition:
        raise RouteError(code, message)


def array_hash(array):
    array = np.ascontiguousarray(array)
    h = hashlib.sha256(canonical(dict(shape=list(array.shape), dtype=str(array.dtype))))
    h.update(array.tobytes())
    return h.hexdigest()


def capture(editor):
    """Copy accepted state on its owning thread; a reader never uses SQLite."""
    editor.require_resolved_overlap()
    editor.validate_state()
    protected = set()
    for event in editor.history[:editor.cursor]:
        details = event.get('details', {})
        tool = event['tool']
        if tool in ('LINK_ACQUIRED_PLANE', 'UNLINK_ACQUIRED_PLANE', 'SPLIT_SELECTED'):
            protected.update(details[k] for k in ('from', 'to') if k in details)
            if 'new_id' in details:
                protected.add(details['new_id'])
        elif tool == 'REASSIGN_RECTANGLE_COMPONENTS':
            protected.update(item[key] for item in details['assignments'] for key in ('from', 'new_id'))
        elif tool == 'MERGE_GLOBAL_IDS':
            protected.update(details['ids'])
            protected.add(details['destination_id'])
        elif tool == 'AUTO_LINK_ACQUIRED_Z':
            protected.update(g['destination'] for g in details['groups'])
    return dict(labels=editor.labels.copy(), support=editor.support.copy(), review=editor.review.copy(),
                lineage=deepcopy(editor.lineage), protected=sorted(protected),
                binding=dict(task=editor.task_id, lineage=identity(editor.lineage), cursor=editor.cursor,
                             event=editor.history[editor.cursor-1]['id'] if editor.cursor else None,
                             next_id=editor.next_id, last_frozen=editor.last_frozen))


def propose(state, *, boundary=lambda: None, progress=lambda *a: None):
    labels, support, review = (state[k] for k in ('labels', 'support', 'review'))
    lineage = state['lineage']
    z_source, spacing, target = (lineage.get(k) for k in ('source_z', 'spacing_zyx_um', 'target'))
    require(labels.ndim == 3 and labels.dtype == np.uint32 and min(labels.shape) > 0,
            'Z_LINK_GRID', 'Нужны принятые uint32-маски ZYX.')
    require(support.shape == labels.shape and np.isin(support, [0, 1]).all()
            and review.shape == (len(labels),) and np.isin(review, [0, 1]).all(),
            'Z_LINK_SUPPORT', 'Не согласованы поддержка и проверка слоёв.')
    require(isinstance(z_source, list) and len(z_source) == len(labels)
            and all(type(z) is int and z >= 0 for z in z_source)
            and z_source == sorted(set(z_source)), 'Z_LINK_SOURCE_Z', 'Нужны точные исходные Z.')
    require(isinstance(spacing, (list, tuple)) and len(spacing) == 3
            and all(isinstance(v, Real) and not isinstance(v, bool) for v in spacing)
            and np.isfinite(spacing).all() and min(spacing) > 0,
            'Z_LINK_SPACING', 'Нужен положительный физический шаг Z/Y/X.')
    require(target in PROFILES, 'Z_LINK_TARGET', 'Нет профиля автосвязи для этого канала.')
    profile = dict(PROFILES[target])
    sy, sx = spacing[1:]
    occurrences, features = defaultdict(set), []
    anchors = set(state['protected'])
    for z, plane in enumerate(labels):
        boundary()
        objects = {}
        ids, counts = np.unique(plane, return_counts=True)
        for ident, count in zip(ids, counts):
            boundary()
            ident = int(ident)
            if not ident:
                continue
            mask = plane == ident
            yy, xx = np.nonzero(mask)
            crop = mask[yy.min():yy.max()+1, xx.min():xx.max()+1]
            objects[ident] = dict(area=int(count), center=np.array([yy.mean()*sy, xx.mean()*sx]),
                                 unknown=bool(np.any(mask & (support[z] == 0))),
                                 pieces=ndimage.label(crop, np.ones((3, 3), bool))[1])
            occurrences[ident].add(z)
            if review[z]:
                anchors.add(ident)
        features.append(objects)
        progress(z+1, 2*len(labels), 'Проверка принятых масок')
    anchors.intersection_update(occurrences)
    anchors.update(i for i, zs in occurrences.items() if len(zs) > 1)
    pairs, gaps = [], []
    for z in range(len(labels)-1):
        boundary()
        if z_source[z+1] != z_source[z]+1:
            gaps.append([z_source[z], z_source[z+1]])
            continue
        left, right = labels[z], labels[z+1]
        common = (left > 0) & (right > 0)
        overlaps, counts = np.unique(np.stack([left[common], right[common]], axis=1), axis=0, return_counts=True)
        for (a, b), intersection in zip(overlaps, counts):
            boundary()
            a, b = int(a), int(b)
            fa, fb = features[z][a], features[z+1][b]
            small, large = sorted((fa['area'], fb['area']))
            iou = float(intersection)/(fa['area']+fb['area']-intersection)
            containment = float(intersection)/small
            displacement = float(np.linalg.norm(fa['center']-fb['center']))
            normalized = displacement/math.sqrt(small*sy*sx/math.pi)
            reason = ('EXISTING' if a == b else 'UNKNOWN' if fa['unknown'] or fb['unknown'] else
                      'DISCONNECTED' if fa['pieces'] != 1 or fb['pieces'] != 1 else
                      'OVERLAP' if iou < profile['iou'] or containment < profile['containment'] else
                      'SHAPE' if small/large < profile['area_ratio'] or normalized > profile['radius'] else None)
            pairs.append(dict(z=z, next_z=z+1, a=a, b=b, iou=iou, containment=containment,
                              area_ratio=small/large, distance_um=displacement, radius=normalized,
                              score=profile['weight']*iou+(1-profile['weight'])*containment, reason=reason))
        progress(len(labels)+z+1, 2*len(labels), 'Сопоставление соседних исходных Z')
    competition = defaultdict(list)
    for p in pairs:
        competition[(p['z'], p['a'], 'up')].append(p)
        competition[(p['next_z'], p['b'], 'down')].append(p)
    for p in pairs:
        if p['reason'] is not None:
            continue
        for key in ((p['z'], p['a'], 'up'), (p['next_z'], p['b'], 'down')):
            rivals = [other['score'] for other in competition[key] if other is not p]
            if rivals and max(rivals) >= p['score']:
                p['reason'] = 'NOT_MUTUAL'
                break
            if rivals and p['score']-max(rivals) < profile['margin']:
                p['reason'] = 'AMBIGUOUS'
                break
    accepted = [p for p in pairs if p['reason'] is None]
    adjacency = defaultdict(set)
    for p in accepted:
        adjacency[p['a']].add(p['b'])
        adjacency[p['b']].add(p['a'])
    remaining, groups = set(adjacency), []
    while remaining:
        boundary()
        pending, ids = [min(remaining)], set()
        while pending:
            ident = pending.pop()
            if ident not in ids:
                ids.add(ident)
                pending.extend(adjacency[ident]-ids)
        remaining.difference_update(ids)
        edges = [p for p in accepted if p['a'] in ids]
        locked = sorted(ids & anchors)
        planes = [z for ident in sorted(ids) for z in sorted(occurrences[ident])]
        reason = 'ANCHORS' if len(locked) > 1 else 'COLLISION' if len(planes) != len(set(planes)) else None
        if reason:
            for p in edges:
                p['reason'] = reason
            continue
        destination = locked[0] if locked else min(ids, key=lambda i: (min(occurrences[i]), i))
        group = dict(ids=sorted(ids), destination=destination, planes=sorted(planes), anchored=bool(locked),
                     mapping={str(i): destination for i in sorted(ids) if i != destination}, pairs=edges)
        group['key'] = identity(dict(ids=group['ids'], destination=destination, planes=group['planes']))
        groups.append(group)
    groups.sort(key=lambda g: (g['planes'][0], g['destination']))
    boundary()
    plan = dict(algorithm=ALGORITHM, target=target, profile=profile, binding=state['binding'],
                input=dict(labels=array_hash(labels), support=array_hash(support), review=array_hash(review),
                           source_z=z_source, spacing_zyx_um=spacing), protected=sorted(anchors),
                groups=groups, unresolved=[p for p in pairs if p['reason'] not in (None, 'EXISTING')],
                existing=sum(p['reason'] == 'EXISTING' for p in pairs), source_z_gaps=gaps,
                mask_instances=sum(len(f) for f in features), object_ids=len(occurrences),
                scientific_qualification=False, operator_acceptance_required=True)
    progress(2*len(labels), 2*len(labels), 'Предпросмотр готов')
    return dict(plan, id=identity(plan))


def apply(editor, plan, selected):
    fresh = propose(capture(editor))
    require(canonical(fresh) == canonical(plan), 'Z_LINK_STALE', 'Разметка или правила изменились. Постройте предпросмотр заново.')
    chosen = set(selected)
    require(chosen <= {g['key'] for g in fresh['groups']}, 'Z_LINK_SELECTION', 'Выбрана неизвестная цепочка.')
    groups = [g for g in fresh['groups'] if g['key'] in chosen]
    if not groups:
        return False
    changes = {}
    for z, before in enumerate(editor.labels):
        after = before.copy()
        for group in groups:
            for old, new in group['mapping'].items():
                after[before == int(old)] = new
        require(np.array_equal(after > 0, before > 0) and len(np.unique(after)) == len(np.unique(before)),
                'Z_LINK_COLLISION', 'Связь нарушила бы раздельность масок на слое.')
        if not np.array_equal(after, before):
            changes[z] = after, editor.support[z]
    return editor._transaction(changes, 'AUTO_LINK_ACQUIRED_Z',
                               dict(algorithm=ALGORITHM, proposal=plan['id'], profile=plan['profile'],
                                    input=plan['input'], binding=plan['binding'], groups=groups,
                                    geometry_unchanged=True, support_unchanged=True,
                                    operator_accepted=True, scientific_qualification=False))
