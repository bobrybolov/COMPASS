"""Read the committed numerical inputs of a dataset without opening its writer."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import re

from .analysis_contracts import TARGETS, inside, require, sealed, verify_sealed
from .core import check_cancel, file_hash, identity

TABLES = ('SCENES', 'MODEL_PROVENANCE', 'NATIVE_RETENTION', 'EVIDENCE_READINESS', 'SUPPORTS',
          'PAIRED_SCENES', 'CHECK_ROSTER', 'CHECK_PREDICTIONS', 'CHECK_SCORES',
          'CLUSTER_MODELS', 'CLUSTER_ASSIGNMENTS')
RAW_INVENTORY_TABLES = frozenset(('SCENES', 'MODEL_PROVENANCE', 'SUPPORTS'))
SNAPSHOT = 'compass.dataset-analysis-snapshot/1'
PASSPORT = 'compass.dataset-input-passport/1'
HISTORICAL_BINDINGS = Path(__file__).parent / 'spec/revisions/2026-11-22-summary/input-bindings.json'


def is_sha(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def is_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _reject_constant(value):
    raise ValueError(value)


def _json(data):
    return json.loads(data, parse_constant=_reject_constant)


def _read_bytes(path, maximum, expected=None, *, size=None):
    require(path.is_file(), 'PASSPORT_FILE', f'Файл {path.name} отсутствует или недоступен.')
    with path.open('rb') as stream:
        data = stream.read(maximum + 1)
    require(len(data) <= maximum and (size is None or len(data) == size),
            'PASSPORT_BYTES', f'Недопустимый размер файла {path.name}.')
    digest = sha256(data).hexdigest()
    require(expected is None or expected == digest, 'PASSPORT_SHA',
            f'Контрольная сумма файла {path.name} изменилась.')
    return data, digest


@dataclass(frozen=True)
class AddressedRow:
    data: dict
    address: dict


@dataclass(frozen=True)
class InputSource:
    passport: dict
    cohorts: dict
    supports: dict
    pairs: dict
    units: dict
    scenes: dict
    directory: Path | None = None
    experiment: Path | None = None

    @property
    def groups(self):
        return sorted({key[0] for key in self.units})


def _addressed_rows(root, snapshot_id, table, manifest, files, seen, cancel):
    shards = manifest.get('shards')
    require(type(manifest.get('rows')) is int and manifest['rows'] >= 0 and isinstance(shards, list),
            'PASSPORT_ROSTER', f'Нарушена опись таблицы {table}.')
    total = 0
    for shard in shards:
        check_cancel(cancel)
        name = shard['file']
        require(isinstance(name, str) and Path(name).name == name and name.endswith('.jsonl'),
                'PASSPORT_SHARD_PATH', f'Недопустимый путь части таблицы {table}.')
        path = f'tables/{name}'
        expected = shard['sha256']
        require(path not in seen and is_sha(expected) and files.get(path) == expected
                and type(shard.get('bytes')) is int and 0 < shard['bytes'] <= 32 * 1024**2
                and type(shard.get('rows')) is int and shard['rows'] > 0,
                'PASSPORT_SHARD', f'Часть таблицы {table} не соответствует commit.json.')
        seen.add(path)
        data, _ = _read_bytes(inside(root, path), shard['bytes'], expected, size=shard['bytes'])
        count = 0
        for count, line in enumerate(BytesIO(data), 1):
            if count % 128 == 0:
                check_cancel(cancel)
            require(line.endswith(b'\n'), 'PASSPORT_ROW', f'Неполная строка в {name}.')
            row = _json(line)
            require(isinstance(row, dict) and row.get('snapshot_id') == snapshot_id,
                    'PASSPORT_ROW_SCOPE', f'Строка другой редакции в {name}.')
            yield row, path, count, expected, line
        require(count == shard['rows'], 'PASSPORT_ROSTER', f'Число строк не совпало в {name}.')
        total += count
    require(total == manifest['rows'], 'PASSPORT_ROSTER', f'Число строк не совпало в {table}.')


def _project_binding(snapshot, manifest_sha, commit_sha, experiment):
    value = verify_sealed(_json(HISTORICAL_BINDINGS.read_bytes()), 'compass.dataset-input-bindings/1')
    entry = value['snapshots'].get(snapshot['id'])
    if entry is None and experiment is not None:
        return _registered_project(snapshot, experiment), {}
    if entry is None:
        return dict(state='SOURCE_PROJECT_ONLY', canonical_project_id=snapshot['project_id'],
                    biological_unit_id=None, factors={}, authority=None), {}
    require((entry['source_project_id'], entry['snapshot_id'], entry['manifest_sha256'], entry['commit_sha256'])
            == (snapshot['project_id'], snapshot['snapshot_id'], manifest_sha, commit_sha),
            'PASSPORT_PIN_CONFLICT', 'Файлы исторической сводки отличаются от закреплённой поставки.')
    return dict(entry['identity'], state='REGISTERED', authority=value['registry']), entry


def _registered_project(snapshot, experiment):
    from . import experiment_comparison as C, experiment_identity as I

    source = snapshot['project_id']
    manager = C.M.read(experiment)
    state = C.read_registry(experiment, manager)
    identities = manager.get('_identities') or {}
    canonical = I.resolve(identities, source)
    alias_ref = state['aliases'].get(source)
    # The older numeric aliases bind a particular numerical result, not every
    # future result that happens to carry the historical UUID.
    if alias_ref:
        alias = C.load(experiment, alias_ref, 'compass.experiment-project-alias/1')
        require(alias['source_project_id'] == source and alias['numeric_id'] == snapshot['id']
                and (canonical == source or canonical == alias['registered_project_id']),
                'PASSPORT_ALIAS_CONFLICT', 'Исторический UUID закреплён за другой численной редакцией.')
        canonical = alias['registered_project_id']
    member = manager['projects'].get(canonical)
    require(member is not None, 'PASSPORT_EXPERIMENT_PROJECT', 'Проект снимка отсутствует в этом эксперименте.')
    refs = state['bindings'].get(canonical, [])
    matched = next((ref for ref in refs if ref.get('numeric_id') == snapshot['id']
                    and ref.get('source_project_id') == source), None)
    require(matched is not None or alias_ref is not None,
            'PASSPORT_EXPERIMENT_BINDING', 'Численный снимок ещё не закреплён за проектом в реестре.')
    membership = state['membership']['projects'].get(canonical, {})
    return dict(state='REGISTERED', canonical_project_id=canonical,
        biological_unit_id=member['biological_unit_id'], factors=membership.get('values', {}),
        authority=dict(experiment_id=manager['experiment_id'], registry_id=state.get('id'),
                       binding=(matched or alias_ref)['id']))


def _known_grid(grid):
    if not isinstance(grid, dict) or grid.get('axes') != 'ZYX':
        return False
    spacing = grid.get('spacing_zyx_um') or ()
    origin = grid.get('origin_xyz_um') or ()
    shape = grid.get('shape_yx') or ()
    context, core = grid.get('context_source_z') or (), grid.get('core_source_z') or ()
    return (len(spacing) == len(origin) == 3 and all(is_number(x) and x > 0 for x in spacing)
            and all(is_number(x) for x in origin) and len(shape) == 2
            and all(type(x) is int and x > 0 for x in shape)
            and bool(core) and all(type(x) is int for x in (*context, *core))
            and sorted(set(context)) == list(context) and sorted(set(core)) == list(core)
            and set(core) <= set(context))


def _file_declared(row):
    return (isinstance(row, dict) and is_sha(row.get('sha256')) and type(row.get('bytes')) is int
            and row['bytes'] > 0 and isinstance(row.get('path'), str) and bool(row['path']))


def _committed_artifact(root, name, expected, files, cancel):
    """A committed path and a declared digest must agree before probing the file."""
    if not name or not is_sha(expected):
        return 'NOT_DECLARED'
    if files.get(name) != expected:
        return 'DECLARED_ONLY'
    target = inside(root, name)
    if not target.is_file():
        return 'NOT_ON_THIS_COPY'
    require(file_hash(target, cancel) == expected, 'PASSPORT_SHA', f'Изменён файл {name}.')
    return 'VERIFIED'


def _insert(index, key, item, table):
    require(key not in index, 'PASSPORT_AMBIGUOUS', f'Повтор адреса в {table}.')
    index[key] = item


def open_source(folder, *, cancel=None, progress=lambda *_: None, experiment=None, raw_inventory=False):
    """Verify the manifest and all consumed shards before publishing any result.

    Only addressable CORE rows and compact provenance are retained in memory.
    External paths are evidence of origin. The reader does not open those paths.
    RAW acquisition inventory consumes only the roster, native address and support.
    """
    folder = Path(folder).expanduser().resolve()
    if folder.name == 'snapshot.json' and folder.is_file():
        folder = folder.parent
    try:
        return _open_source(folder, cancel, progress, experiment, raw_inventory)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as error:
        require(False, 'PASSPORT_READ', f'Не удалось прочитать численный снимок. {error}')


def _open_source(root, cancel, progress, experiment, raw_inventory):
    check_cancel(cancel)
    raw, manifest_sha = _read_bytes(inside(root, 'snapshot.json'), 32 * 1024**2)
    snapshot = verify_sealed(_json(raw), SNAPSHOT)
    raw, commit_sha = _read_bytes(inside(root, 'commit.json'), 32 * 1024**2)
    commit = verify_sealed(_json(raw), 'compass.analysis-commit/1')
    sid = snapshot['snapshot_id']
    files = commit['files']
    require(commit['kind'] == 'DATASET_NUMERIC' and commit['binding'] == {'snapshot_id': sid}
            and files.get('snapshot.json') == manifest_sha and is_sha(sid)
            and isinstance(snapshot.get('project_id'), str) and bool(snapshot['project_id'])
            and type(snapshot.get('biological_n')) is int and snapshot['biological_n'] == 1,
            'PASSPORT_BINDING', 'Манифест и commit должны описывать один численный снимок одного образца.')
    binding, history = _project_binding(snapshot, manifest_sha, commit_sha, experiment)
    audit = history.get('audit', {})
    summary = snapshot['summary']
    cohorts = summary['cohorts']
    roster = cohorts['ALL_EXPECTED']['scene_ids']
    expected = set(roster)
    require(len(expected) == len(roster) == summary['scenes']
            and all(isinstance(s, str) and s for s in roster)
            and all(is_sha(c['id']) and len(set(c['scene_ids'])) == len(c['scene_ids'])
                    and set(c['scene_ids']) <= expected for c in cohorts.values()),
            'PASSPORT_ROSTER', 'Состав полей не согласован с сохранёнными выборками.')
    scenes, units, supports, pairs, tables = {}, {}, {}, {}, {}
    seen = set()
    channels = {target: Counter() for target in TARGETS}
    methods, p10, weights, clusters, gt_scenes = (defaultdict(set) for _ in range(5))
    diagnostics = []
    for i, table in enumerate(TABLES, 1):
        check_cancel(cancel)
        if raw_inventory and table not in RAW_INVENTORY_TABLES:
            tables[table] = dict(state='NOT_CONSUMED', rows=None, shards=0)
            continue
        progress(table, i, len(TABLES))
        manifest = snapshot['tables'].get(table)
        if manifest is None:
            tables[table] = dict(state='NOT_DECLARED', rows=None, shards=0)
            continue
        tables[table] = dict(state='VERIFIED', rows=manifest['rows'], shards=len(manifest['shards']))
        for row, path, line, digest, raw_line in _addressed_rows(root, sid, table, manifest, files, seen, cancel):
            target = row.get('target')
            scene = row.get('scene_id')
            if target is not None:
                require(target in channels, 'PASSPORT_TARGET', f'Неизвестный канал в {table}.')
                channels[target][table] += 1

            def addressed(data):
                return AddressedRow(data, dict(table=table, file=path, line=line, file_sha256=digest,
                                              row_sha256=sha256(raw_line).hexdigest()))

            if table in ('SCENES', 'MODEL_PROVENANCE', 'NATIVE_RETENTION', 'SUPPORTS', 'PAIRED_SCENES', 'CLUSTER_ASSIGNMENTS'):
                require(scene in expected, 'PASSPORT_FOREIGN_SCENE', f'Чужое поле в {table}.')
            if table == 'SCENES':
                _insert(scenes, scene, row, table)
            elif table == 'MODEL_PROVENANCE':
                require(row['project_id'] == snapshot['project_id'], 'PASSPORT_FOREIGN_PROJECT',
                        'Происхождение масок относится к другому проекту.')
                k = (row['analysis_group'], scene, target)
                _insert(units, k, addressed(row), table)
                counts = channels[target]
                counts['labels_declared'] += _file_declared(row.get('labels'))
                counts['grid_known'] += _known_grid(row.get('grid'))
                counts['raw_declared'] += _file_declared((row.get('native') or {}).get('file'))
                if row.get('method'):
                    methods[target].add(row['method'])
                if is_sha(row.get('model_sha256')):
                    weights[target].add(row['model_sha256'])
            elif table == 'NATIVE_RETENTION':
                channels[target]['raw_numeric'] += row.get('state') == 'OBSERVED'
            elif table == 'SUPPORTS':
                if row['domain'] == 'COMMON_CORE':
                    key = (row['analysis_group'], scene, target, row['filter'], row['depth'])
                    values = {k: row.get(k) for k in (
                        'unit_key', 'support_key', 'domain_id', 'family', 'parent', 'scale', 'state', 'reason',
                        'V', 'Vm', 'N_anchor', 'N_intersect', 'N_P10')}
                    if raw_inventory and row['filter']=='ALL_IDS' and row['depth']=='OBSERVED_CORE':
                        values.update(raw_support=row.get('raw_support'), raw_unit=row.get('raw_unit'),
                                      raw_reason=row.get('raw_reason'),
                                      whole_raw=(row.get('digital_statistics') or {}).get('WHOLE'))
                    _insert(supports, key, addressed(values), table)
                    if row['filter'] == 'ALL_IDS' and row['depth'] == 'OBSERVED_CORE':
                        if row.get('N_P10') is not None:
                            channels[target]['p10_numeric'] += 1
            elif table == 'PAIRED_SCENES':
                a, b = row['A'], row['B']
                if row['domain'] == 'COMMON_CORE' and row['count_rule'] == 'N_intersect':
                    key = (row['analysis_group'], scene, a, b, row['filter'], row['depth'])
                    _insert(pairs, key, addressed({k: row.get(k) for k in (
                        'V', 'V_B', 'V_intersect', 'domain_id', 'source_ids')}), table)
            elif table == 'CHECK_PREDICTIONS':
                if is_sha(row.get('GT_identity')):
                    gt_scenes[target].add(scene)
                channels[target]['check_model_sha'] += is_sha(row.get('model_sha256'))
            elif table == 'CLUSTER_MODELS' and row.get('mode') == 'MORPHOLOGY':
                status = _committed_artifact(root, row.get('model_path'), row.get('model_sha256'), files, cancel)
                clusters[target].add((row['state'], status, row.get('model_id')))
            elif table == 'CLUSTER_ASSIGNMENTS' and row.get('mode') == 'MORPHOLOGY':
                channels[target]['morph_assignments'] += 1
            elif table == 'EVIDENCE_READINESS':
                diagnostics.append({k: row.get(k) for k in ('kind', 'state', 'ready', 'expected', 'profile_id', 'reason')})
                if row.get('kind') == 'P10' and row.get('profile_id'):
                    for key in TARGETS:
                        p10[key].add(row['profile_id'])
    if tables['SCENES']['state'] == 'VERIFIED':
        require(set(scenes) == expected, 'PASSPORT_ROSTER', 'Не совпадает опись SCENES.')
    if tables['MODEL_PROVENANCE']['state'] == 'VERIFIED':
        require(len(units) == summary['units'], 'PASSPORT_ROSTER', 'Не совпадает число поканальных объёмов.')
        for key, row in supports.items():
            unit = units.get(key[:3])
            require(unit is not None and unit.data['unit_key'] == row.data['unit_key'],
                    'PASSPORT_UNIT_BINDING', 'Строка опоры относится к другому поканальному объёму.')
    check_cancel(cancel)
    inventory = {
        t: dict(channels[t], methods=sorted(methods[t]), model_sha256=sorted(weights[t]),
                check_gt_scenes=len(gt_scenes[t]),
                p10_revisions=sorted(p10[t]), morphology=[dict(state=s, file_state=f, model_id=m)
                    for s, f, m in sorted(clusters[t], key=str)],
                archived_evidence=audit.get(t, {}))
        for t in TARGETS
    }
    verification = 'MANIFEST_AND_RAW_INVENTORY_TABLES' if raw_inventory else 'MANIFEST_AND_CONSUMED_TABLES'
    passport = sealed(dict(schema=PASSPORT, verification=verification,
        source_project_id=snapshot['project_id'], project=binding, biological_n=1,
        numeric_id=snapshot['id'], snapshot_id=sid, manifest_sha256=manifest_sha, commit_sha256=commit_sha,
        commit_id=commit['id'], generation_id=snapshot.get('generation_id'), environment=snapshot.get('environment'),
        measurement_id=snapshot.get('measurement_id'), confirmed_qc=snapshot.get('confirmed_QC'),
        fields=summary['scenes'], units=summary['units'], native_numeric_units=summary.get('numeric_RAW_units'),
        registered_tissue_units=summary.get('tissue_units'), cohort_sizes={k: len(v['scene_ids']) for k, v in cohorts.items()},
        tables=tables, channels=inventory, diagnostics=diagnostics,
        evidence={k: history[k] for k in ('delivery', 'server') if k in history},
        scientific_qualification=False))
    return InputSource(passport, cohorts, supports, pairs, units, scenes, root,
                       Path(experiment).resolve() if experiment is not None else None)


def verify_all(folder, expected_passport, *, cancel=None):
    """Optional full-byte verification of a complete historical delivery."""
    root = Path(folder).resolve()
    raw, _ = _read_bytes(inside(root, 'commit.json'), 32 * 1024**2, expected_passport['commit_sha256'])
    commit = verify_sealed(_json(raw), 'compass.analysis-commit/1')
    for name, digest in sorted(commit['files'].items()):
        check_cancel(cancel)
        require(file_hash(inside(root, name), cancel) == digest, 'PASSPORT_SHA', f'Изменён файл {name}.')
    return len(commit['files'])
