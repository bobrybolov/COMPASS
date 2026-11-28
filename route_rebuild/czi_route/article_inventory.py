"""Read-only preview of the rc3 field roster returned for article calculations."""
from collections import Counter
from hashlib import sha256
import json
from math import isclose, isfinite
from pathlib import Path
import re

from .core import RouteError, TARGETS
from .ui_text import ui


MAX_BYTES = 64 * 1024**2
SHA = re.compile(r"[0-9a-f]{64}")


def _identifier(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _indices(value):
    return (isinstance(value, list) and bool(value)
            and all(type(i) is int and i >= 0 for i in value)
            and value == sorted(set(value)))


def _vector(value, length, *, positive=False, integer=False):
    return (isinstance(value, list) and len(value) == length
            and all((type(v) is int if integer else type(v) in (int, float))
                    and isfinite(v) and (not positive or v > 0) for v in value))


def _file_ref(value):
    return (isinstance(value, dict) and _identifier(value.get('sha256'))
            and type(value.get('bytes')) is int and value['bytes'] > 0)


def _physical(row):
    """Validate persisted coordinates without opening any locator in the roster."""
    selectors, grid, capture = row['selector'], row['grid'], row['capture']
    if not (isinstance(selectors, dict) and set(selectors) >= {'H','S','T'}
            and all(type(v) is int and v >= 0 for v in selectors.values())
            and isinstance(grid, dict) and isinstance(capture, dict)
            and capture.get('selectors') == selectors and capture.get('id') == row['scene']
            and grid.get('axes') == 'ZYX'
            and grid.get('coordinate_convention') == 'VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF'
            and _vector(grid.get('origin_xyz_um'), 3)
            and _vector(grid.get('shape_yx'), 2, integer=True, positive=True)
            and _vector(capture.get('shape_yx'), 2, integer=True, positive=True)
            and _vector(grid.get('spacing_zyx_um'), 3, positive=True)
            and _vector(capture.get('spacing_xyz_um'), 3, positive=True)
            and _vector(row['native_pitch'], 3, positive=True)
            and row['native_pitch'] == capture['spacing_xyz_um'][::-1]
            and _vector(row['uncertainty'], 3) and min(row['uncertainty']) >= 0):
        raise ValueError('grid / capture / selector')
    # rc3's verified same-scene registration preserves the acquired field extent
    # when resampling native XY to the working grid.
    if row['registration'] == 'VERIFIED_SAME_SOURCE_SCENE_AXES':
        working = grid['spacing_zyx_um']
        native = row['native_pitch']
        if not (grid['origin_xyz_um'] == [0,0,0] and isclose(working[0], native[0], rel_tol=1e-9)
                and all(isclose(n * dx, m * dy, rel_tol=1e-9)
                        for n, dx, m, dy in zip(grid['shape_yx'], working[1:],
                            capture['shape_yx'], native[1:], strict=True))):
            raise ValueError('native / working extent')
    core, context, acquired = grid['core_source_z'], grid['context_source_z'], capture['source_z']
    if not (all(_indices(v) for v in (core, context, acquired))
            and len(core) == core[-1]-core[0]+1 and len(context) == context[-1]-context[0]+1
            and set(core) <= set(context) <= set(acquired)):
        raise ValueError('CORE / CONTEXT / native Z')
    channels = capture['channel_map']
    if not (isinstance(channels, dict) and set(TARGETS) <= channels.keys()
            and all(type(channels[t]) is int and channels[t] >= 0 for t in TARGETS)
            and len({channels[t] for t in TARGETS}) == len(TARGETS)):
        raise ValueError('channel_map')
    return row['source_sha'], tuple(sorted(selectors.items()))


def _pairs(items):
    obj = dict(items)
    if len(items) != len(obj):
        raise ValueError('Duplicate JSON key')
    return obj


def read_catalog(path, bindings=()):
    """Compare declared snapshots with the selected bindings; never register results."""
    path = Path(path)
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise RouteError('ARTICLE_CATALOG_FILE', ui('Нужен файл описи размером до 64 МиБ.'))
    with path.open('rb') as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise RouteError('ARTICLE_CATALOG_FILE', ui('Нужен файл описи размером до 64 МиБ.'))
    try:
        rows = json.loads(data, object_pairs_hook=_pairs)
    except (ValueError, RecursionError) as exc:
        raise RouteError('ARTICLE_CATALOG_JSON', ui('Не удалось прочитать JSON описи.')) from exc
    if not isinstance(rows, list) or not rows:
        raise RouteError('ARTICLE_CATALOG_EMPTY', ui('Опись должна содержать список поканальных записей.'))
    animals, fields, physical_owners, units, snapshots = {}, {}, {}, set(), {}
    for number, row in enumerate(rows, 1):
        try:
            animal, scene, target, snap = (row[k] for k in ('animal','scene','target','snapshot'))
            if not (all(_text(k) for k in (animal, scene, row['method'], row['mode'], row['authority'], row['registration']))
                    and type(row['week']) is int and row['week'] >= 0 and target in TARGETS
                    and all(_identifier(row[k]) for k in ('snapshot','source_sha','unit','model'))
                    and _file_ref(row['label']) and (row['support'] is None or _file_ref(row['support']))):
                raise ValueError('identity / label / support / model')
            address = _physical(row)
            key = (animal, scene)
            identity = (snap, row['week'])
            if physical_owners.setdefault(address, key) != key or snapshots.setdefault(snap, animal) != animal:
                raise ValueError('conflicting physical field / snapshot')
            if row['unit'] in units:
                raise ValueError('duplicate unit')
            units.add(row['unit'])
            project = animals.setdefault(animal, dict(identity=identity, sources=set(), coverage=Counter(),
                                                      variants=Counter(), supports=Counter(), registrations=Counter()))
            if project['identity'] != identity:
                raise ValueError('conflicting snapshot / week')
            descriptor = (address, row['grid'], row['capture'], row['uncertainty'], row['registration'])
            previous, targets = fields.setdefault(key, (descriptor, set()))
            if previous != descriptor or target in targets:
                raise ValueError('conflicting channel geometry / duplicate target')
            targets.add(target)
            project['sources'].add(address[0])
            project['coverage'][target] += 1
            project['variants'][target,row['mode'],row['method'],row['model']] += 1
            project['supports'][row['authority'], row['support'] is not None] += 1
            project['registrations'][row['registration']] += 1
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            raise RouteError('ARTICLE_CATALOG_ROW', ui('Ошибка в строке {0}: {1}', number, str(exc))) from exc

    by_snapshot = {}
    missing = []
    for binding in bindings:
        snap = binding.get('numeric_id')
        if snap:
            if snap in by_snapshot:
                raise RouteError('ARTICLE_CATALOG_AMBIGUOUS', ui('Один снимок выбран для нескольких проектов.'))
            by_snapshot[snap] = binding
        if snap not in snapshots:
            missing.append(dict(binding))

    gaps = {}
    for (animal, scene), (_, present) in fields.items():
        if len(present) < len(TARGETS):
            gaps.setdefault(animal, []).append((scene, [t for t in TARGETS if t not in present]))
    field_counts = Counter(animal for animal, _ in fields)
    complete = Counter(animal for (animal, _), (_, targets) in fields.items() if len(targets) == len(TARGETS))
    projects = []
    for animal, group in sorted(animals.items(), key=lambda item: (item[1]['identity'][1], item[0])):
        snapshot, week = group['identity']
        binding = by_snapshot.get(snapshot)
        projects.append(dict(animal=animal, week=week, snapshot=snapshot, fields=field_counts[animal],
            czi=len(group['sources']), complete=complete[animal], binding=binding,
            coverage={t:group['coverage'][t] for t in TARGETS},
            gaps=sorted(gaps.get(animal, [])),
            variants=[(*k,v) for k,v in sorted(group['variants'].items())],
            supports=[(*k,v) for k,v in sorted(group['supports'].items())],
            registrations=sorted(group['registrations'].items())))
    return dict(sha256=sha256(data).hexdigest(), rows=len(rows), fields=len(fields),
                czi=len({key[0] for key in physical_owners}), projects=projects,
                missing=sorted(missing, key=lambda r:r['project_id']))
