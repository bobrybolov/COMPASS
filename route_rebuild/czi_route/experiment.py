"""Versioned independent experiment workspace and immutable P12 releases."""
from __future__ import annotations

import copy
import fcntl
import json
import os
import re
import shutil
import stat
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from .core import RouteError, atomic_bytes, atomic_json, file_hash, identity
from .experiment_metrics import ARM, cells, derive, synthetic_evidence

SCHEMA = 'czi-route.experiment-workspace/1'
RELEASE = 'czi-route.experiment-release/1'
LIMIT = 128*1024**2
BASE = Path(__file__).parent/'spec/documents/docs/design/sources/CZI63x_protocols_2026-10-21_v6/12_Experiment_comparison_v0.4'


def read(path):
    return json.loads(Path(path).read_text(), parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))


def now():
    return datetime.now(timezone.utc).isoformat()


def path_in(root, name):
    p = PurePosixPath(name)
    if not name or '\\' in name or p.is_absolute() or any(x in ('', '.', '..') for x in name.split('/')):
        raise RouteError('EXPERIMENT_PATH', 'Недопустимый путь в пакете эксперимента.')
    path = Path(root)/name
    if not path.resolve().is_relative_to(Path(root).resolve()):
        raise RouteError('EXPERIMENT_PATH', 'Путь выходит за границу эксперимента.')
    return path


@contextmanager
def writer(root):
    with (Path(root)/'writer.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise RouteError('EXPERIMENT_BUSY', 'Эксперимент уже изменяется другим процессом.') from e
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def source_descriptor(folder):
    folder = Path(folder)
    if (folder/'synthetic.json').exists():
        evidence = read(folder/'synthetic.json')
        if evidence.get('synthetic_only') is not True or evidence.get('schema') != 'czi-route.P12-synthetic-scalars/1':
            raise RouteError('EXPERIMENT_SYNTHETIC', 'Неверный класс SYN-примера.')
        if folder.name != identity(evidence):
            raise RouteError('EXPERIMENT_SOURCE_CHANGED', 'Содержимое SYN-источника не соответствует его сохранённому ID.')
        return dict(source_id=folder.name, kind='SYNTHETIC_SCALARS', title=evidence['project_id'],
                    project_id=evidence['project_id'], release_hash=file_hash(folder/'synthetic.json'),
                    expected_scenes=len(evidence['expected_scene_ids']), primary_done=0,
                    **{k: evidence[k] for k in ('policies', 'scenes', 'expected_scene_ids', 'biological_unit_id')})
    from .project_report import validate_release
    data, manifest = validate_release(folder)
    if folder.name != identity({'manifest': file_hash(folder/'report_release.json'), 'snapshot': data['id']}):
        raise RouteError('EXPERIMENT_SOURCE_CHANGED', 'Версия P11 не соответствует сохранённому ID источника.')
    return dict(source_id=folder.name, kind='P11_REPORT_NOT_QUALIFIED_C',
                title=data['project']['title'], project_id=data['project']['id'],
                snapshot_id=data['id'], release_hash=file_hash(folder/'report_release.json'),
                validation_scope=data['project'].get('validation_scope'), policies={},
                expected_scenes=data['primary']['scene_count'], expected_units=data['primary']['expected'],
                primary_done=data['primary']['completed'], scientific_model_C=False,
                acquisition_source_ids=sorted({s['source_sha256'] for s in data['scenes'] if s.get('source_sha256')}))


def validate_identity(meta, registry):
    if meta.get('schema') != SCHEMA or meta.get('scope') not in ('SOURCE_REGISTRY', 'SYNTHETIC_DEMONSTRATION'):
        raise RouteError('EXPERIMENT_IDENTITY', 'Неизвестная версия или класс эксперимента.')
    try:
        uuid.UUID(meta['id']);uuid.UUID(registry['id'])
        if not isinstance(meta['title'], str) or not meta['title'].strip():
            raise ValueError('title')
        if registry['experiment_id'] != meta['id'] or registry['scope'] != meta['scope']:
            raise ValueError('registry/experiment binding')
        previous = registry.get('previous')
        if previous is not None:
            uuid.UUID(previous['id'])
            if previous['id'] == registry['id'] or not re.fullmatch('[0-9a-f]{64}', previous['sha256']):
                raise ValueError('previous registry binding')
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise RouteError('EXPERIMENT_IDENTITY', 'Идентичность реестра и эксперимента не согласована.') from error


def validate_registry(registry, sources):
    if registry.get('schema') != 'czi-route.experiment-registry/1' or registry.get('scope') not in ('SOURCE_REGISTRY', 'SYNTHETIC_DEMONSTRATION'):
        raise RouteError('EXPERIMENT_REGISTRY', 'Неизвестная версия или класс реестра.')
    if [r['design_cell_id'] for r in registry['rows']] != [c[0] for c in cells()]:
        raise RouteError('EXPERIMENT_CELLS', 'Требуются все восемь ячеек в исходном порядке.')
    project_ids, unit_ids, acquired = set(), set(), set()
    for row, (key, treatment, week) in zip(registry['rows'], cells()):
        if (type(row['weeks_after_exposure']) is not int or type(row['biological_n_expected']) is not int or
                (row['treatment'], row['weeks_after_exposure'], row['biological_n_expected'], row['primary_arm_id']) != (treatment, week, 1, ARM)):
            raise RouteError('EXPERIMENT_DESIGN', 'Дизайн и первичный вариант фиксированы источником.')
        for field, used in [('project_id', project_ids), ('biological_unit_id', unit_ids)]:
            value = row[field]
            if value is not None:
                if not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > 200:
                    raise RouteError('EXPERIMENT_ID', 'Нужен непустой идентификатор длиной до200знаков.')
                if value in used:
                    raise RouteError('EXPERIMENT_DUPLICATE_UNIT', 'Проект или биологическая единица уже заняли другую ячейку.')
                used.add(value)
        sid = row.get('source_id')
        if sid is None:
            if row['project_id'] is not None or row['biological_unit_id'] is not None or row['registry_status'] != 'UNMAPPED':
                raise RouteError('EXPERIMENT_BINDING', 'Проект должен быть связан с сохранённым источником.')
            continue
        source = sources.get(sid)
        if not source or source['project_id'] != row['project_id']:
            raise RouteError('EXPERIMENT_BINDING', 'Идентичность проекта не соответствует источнику.')
        synthetic = source['kind'] == 'SYNTHETIC_SCALARS'
        if synthetic != (registry['scope'] == 'SYNTHETIC_DEMONSTRATION'):
            raise RouteError('EXPERIMENT_MIXED_SCOPE', 'SYN-пример и реальные источники имеют разные реестры.')
        if synthetic and row['biological_unit_id'] != source['biological_unit_id']:
            raise RouteError('EXPERIMENT_SYNTHETIC', 'SYN-ячейка не является реальным biological n.')
        if row['registry_status'] != ('SYNTHETIC_ONLY' if synthetic else 'MAPPED_UNQUALIFIED'):
            raise RouteError('EXPERIMENT_BINDING', 'Статус ячейки не соответствует классу источника.')
        aliases = set(source.get('acquisition_source_ids', []))
        if aliases & acquired:
            raise RouteError('EXPERIMENT_SOURCE_ALIAS', 'Одни исходные CZI не могут создавать несколько независимых n.')
        acquired.update(aliases)
    return registry


def load_workspace(root):
    root = Path(root).resolve()
    try:
        meta = read(root/'experiment.json')
        if meta['schema'] != SCHEMA:
            raise ValueError('workspace schema')
        head = read(root/'HEAD.json')
        uuid.UUID(head['id'])
        path = root/'registries'/head['id']/'registry.json'
        if file_hash(path) != head['sha256']:
            raise ValueError('head binding')
        registry = read(path)
        validate_identity(meta, registry)
        if registry['id'] != head['id']:
            raise ValueError('registry identity')
        sources = {p.name: source_descriptor(p) for p in sorted((root/'sources').iterdir()) if p.is_dir() and not p.name.startswith('.')}
        if len(sources) > 32:
            raise ValueError('source budget')
        validate_registry(registry, sources)
        return meta, registry, sources
    except (OSError, ValueError, TypeError, KeyError) as e:
        raise RouteError('EXPERIMENT_UNAVAILABLE', 'Реестр не прошёл проверку; предыдущие версии сохранены.', detail=str(e)) from e


def _save(root, registry, expected_id):
    head = read(root/'HEAD.json') if (root/'HEAD.json').exists() else None
    if (head['id'] if head else None) != expected_id:
        raise RouteError('EXPERIMENT_STALE_HEAD', 'Реестр изменился; откройте свежую версию перед сохранением.')
    registry = copy.deepcopy(registry)
    registry.update(id=str(uuid.uuid4()), previous=head, created_at=now())
    folder = root/'registries'/registry['id']
    folder.mkdir()
    atomic_json(folder/'registry.json', registry)
    atomic_json(root/'HEAD.json', dict(id=registry['id'], sha256=file_hash(folder/'registry.json')))
    return registry


def create_workspace(root, title, *, synthetic=False):
    root = Path(root).resolve()
    if not title.strip():
        raise RouteError('EXPERIMENT_TITLE', 'Введите название эксперимента.')
    root.mkdir(parents=True, exist_ok=False)
    for name in ('registries', 'sources', 'releases', 'exports'):
        (root/name).mkdir()
    meta = dict(schema=SCHEMA, id=str(uuid.uuid4()), title=title.strip(), created_at=now(),
                scope='SYNTHETIC_DEMONSTRATION' if synthetic else 'SOURCE_REGISTRY')
    atomic_json(root/'experiment.json', meta)
    rows = copy.deepcopy(read(BASE/'experiment_registry_template.json')['rows'])
    for row in rows:
        row['source_id'] = None
        row['registry_status'] = 'UNMAPPED'
    registry = dict(schema='czi-route.experiment-registry/1', experiment_id=meta['id'], scope=meta['scope'], rows=rows)
    with writer(root):
        if synthetic:
            for i, row in enumerate(rows):
                value = synthetic_evidence(row['design_cell_id'], i)
                sid = identity(value)
                folder = root/'sources'/sid
                folder.mkdir()
                atomic_json(folder/'synthetic.json', value)
                row.update(source_id=sid, project_id=value['project_id'], biological_unit_id=value['biological_unit_id'], registry_status='SYNTHETIC_ONLY')
        sources = {p.name: source_descriptor(p) for p in (root/'sources').iterdir()}
        validate_registry(registry, sources)
        _save(root, registry, None)
    return root


def import_source(root, report):
    from .project_report import import_report, validate_release
    root, report = Path(root).resolve(), Path(report).resolve()
    with writer(root):
        meta, registry, sources = load_workspace(root)
        if meta['scope'] != 'SOURCE_REGISTRY':
            raise RouteError('EXPERIMENT_MIXED_SCOPE', 'Для P11-отчёта откройте обычный эксперимент.')
        if report.is_file():
            report = import_report(report, root/'.import-cache')
        data, manifest = validate_release(report)
        sid = identity({'manifest': file_hash(report/'report_release.json'), 'snapshot': data['id']})
        if sid in sources:
            return sid
        if len(sources) >= 32:
            raise RouteError('EXPERIMENT_BUDGET', 'Не более32 источников в одном эксперименте.')
        building = root/'sources'/('.building-'+uuid.uuid4().hex)
        building.mkdir()
        for name in ['report_release.json', *manifest['required']]:
            dst = path_in(building, name)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path_in(report, name), dst)
        validate_release(building)
        os.rename(building, root/'sources'/sid)
        return sid


def assign_source(root, cell_id, source_id, biological_unit_id, expected_id):
    root = Path(root).resolve()
    with writer(root):
        meta, registry, sources = load_workspace(root)
        if meta['scope'] != 'SOURCE_REGISTRY':
            raise RouteError('EXPERIMENT_SYNTHETIC', 'SYN-идентичности фиксированы отдельно от реальных образцов.')
        row = next((r for r in registry['rows'] if r['design_cell_id'] == cell_id), None)
        if row is None:
            raise RouteError('EXPERIMENT_CELLS', 'Нет такой ячейки.')
        source = sources.get(source_id)
        if source_id is not None and not source:
            raise RouteError('EXPERIMENT_BINDING', 'Выберите зарегистрированный источник.')
        row.update(source_id=source_id, project_id=source['project_id'] if source else None,
                   biological_unit_id=biological_unit_id.strip() or None,
                   registry_status='MAPPED_UNQUALIFIED' if source else 'UNMAPPED')
        validate_registry(registry, sources)
        return _save(root, registry, expected_id)


def confound_synthetic(root, expected_id):
    """A new immutable fixture generation demonstrating a real comparability gate."""
    root = Path(root).resolve()
    with writer(root):
        meta, registry, sources = load_workspace(root)
        if meta['scope'] != 'SYNTHETIC_DEMONSTRATION':
            raise RouteError('EXPERIMENT_SYNTHETIC', 'Действие доступно только SYN-примеру.')
        if registry['id'] != expected_id:
            raise RouteError('EXPERIMENT_STALE_HEAD', 'Реестр изменился; обновите его перед созданием поколения.')
        row = registry['rows'][-1]
        evidence = read(root/'sources'/row['source_id']/'synthetic.json')
        evidence['policies']['model_set_hash'] = identity({'different_frozen_SYN_model': True})
        sid = identity(evidence)
        folder = root/'sources'/sid
        if not folder.exists():
            folder.mkdir()
            atomic_json(folder/'synthetic.json', evidence)
        row['source_id'] = sid
        validate_registry(registry, {**sources, sid: source_descriptor(folder)})
        return _save(root, registry, expected_id)


def build_payload(meta, registry, sources, release_id, created_at, renderer_profile='P12_OFFLINE_PLOTLY_V4'):
    validate_identity(meta, registry)
    validate_registry(registry, sources)
    if renderer_profile not in ('P12_OFFLINE_PLOTLY_V1', 'P12_OFFLINE_PLOTLY_V2', 'P12_OFFLINE_PLOTLY_V3', 'P12_OFFLINE_PLOTLY_V4'):
        raise RouteError('EXPERIMENT_RENDER_PROFILE', 'Неизвестная редакция представления эксперимента.')
    charts = read(BASE/'chart_catalogue_v0_2.json')[:20]
    result = derive(registry, sources)
    for chart in charts:
        chart['binding_state'] = ('PARTIAL' if chart['id'] in ('E01', 'E19') else
                                  'SYNTHETIC_ONLY' if result['synthetic_comparison_ready'] and chart['id'] in ('E02', 'E03', 'E04', 'E13', 'E20') else 'NOT_RUN')
        chart['reason'] = 'ENGINEERING_REGISTRY_ONLY' if chart['binding_state'] == 'PARTIAL' else 'SYNTHETIC_SCALARS_NOT_BIOLOGY' if chart['binding_state'] == 'SYNTHETIC_ONLY' else 'REQUIRED_QUALIFIED_INPUT_OR_VIEW_NOT_IMPLEMENTED'
    for table in (result['project_metrics'], result['same_time_contrasts']):
        for row in table:
            row['experiment_release_id'] = release_id
    spec = {name: file_hash(BASE/name) for name in ('experiment_comparison_protocol_v0_4.json',
            'chart_catalogue_v0_2.json', 'experiment_registry_template.json')}
    return dict(schema='czi-route.experiment-snapshot/1', id=release_id, created_at=created_at,
                experiment=meta, registry=registry, sources=sources, charts=charts,
                specification=dict(protocol='P12', revision='0.4', files_sha256=spec),
                renderer_profile=renderer_profile,
                biological_n_expected=8, no_pvalues_or_biological_CI=True,
                scientific_qualification=False, source_fingerprint=identity({'registry': registry, 'sources': sources}), **result)


def create_release(root, *, renderer_profile='P12_OFFLINE_PLOTLY_V4', expected_registry_id=None):
    from .experiment_report import report_files
    root = Path(root).resolve()
    with writer(root):
        meta, registry, sources = load_workspace(root)
        if expected_registry_id is not None and registry['id'] != expected_registry_id:
            raise RouteError('EXPERIMENT_STALE_HEAD', 'Реестр изменился после просмотра; обновите его перед сохранением снимка.')
        rid = str(uuid.uuid4())
        building = root/'releases'/('.building-'+rid)
        building.mkdir()
        payload = build_payload(meta, registry, sources, rid, now(), renderer_profile)
        for name, data in report_files(payload).items():
            atomic_bytes(building/name, data)
        for name in payload['specification']['files_sha256']:
            atomic_bytes(building/'specification'/name, (BASE/name).read_bytes())
        for sid in sources:
            src = root/'sources'/sid
            shutil.copytree(src, building/'bound_sources'/sid)
        files = {str(p.relative_to(building)): dict(sha256=file_hash(p), bytes=p.stat().st_size)
                 for p in sorted(building.rglob('*')) if p.is_file()}
        if sum(v['bytes'] for v in files.values()) > LIMIT:
            raise RouteError('EXPERIMENT_BUDGET', 'Снимок превышает128MiB; старые версии сохранены.')
        atomic_json(building/'manifest.json', dict(schema=RELEASE, id=rid, immutable=True, files=files))
        validate_release(building)
        committed = root/'releases'/rid
        os.rename(building, committed)
        return committed


def validate_release(root):
    from .experiment_report import report_files
    root = Path(root).resolve()
    try:
        manifest = read(root/'manifest.json')
        if manifest['schema'] != RELEASE or manifest['immutable'] is not True:
            raise ValueError('manifest schema')
        uuid.UUID(manifest['id'])
        files = manifest['files']
        if len(files) > 4000 or sum(v['bytes'] for v in files.values()) > LIMIT:
            raise ValueError('budget')
        actual = {str(p.relative_to(root)) for p in root.rglob('*') if p.is_file()}
        if any(p.is_symlink() for p in root.rglob('*')):
            raise ValueError('symlink')
        if actual != set(files) | {'manifest.json'}:
            raise ValueError('file universe')
        for name, d in files.items():
            p = path_in(root, name)
            if p.is_symlink() or not 0 <= d['bytes'] <= LIMIT or p.stat().st_size != d['bytes'] or file_hash(p) != d['sha256']:
                raise ValueError('changed '+name)
        data = read(root/'snapshot.json')
        if data['id'] != manifest['id']:
            raise ValueError('release identity')
        sources = {p.name: source_descriptor(p) for p in sorted((root/'bound_sources').iterdir())} if (root/'bound_sources').exists() else {}
        if sources != data['sources']:
            raise ValueError('source binding')
        validate_registry(data['registry'], sources)
        expected = build_payload(data['experiment'], data['registry'], sources, data['id'], data['created_at'], data['renderer_profile'])
        if expected != data:
            raise ValueError('semantic payload')
        for name, digest in data['specification']['files_sha256'].items():
            if file_hash(path_in(root, 'specification/'+name)) != digest:
                raise ValueError('source revision binding')
        for name, content in report_files(expected).items():
            if (root/name).read_bytes() != content:
                raise ValueError('table or HTML binding '+name)
        return data
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise RouteError('EXPERIMENT_RELEASE_CHANGED', 'Снимок эксперимента не прошёл проверку согласованности.', detail=str(e)) from e


def export_release(root, target):
    root, target = Path(root).resolve(), Path(target).resolve()
    validate_release(root)
    if target.exists() or target.is_relative_to(root):
        raise RouteError('EXPERIMENT_EXPORT_EXISTS', 'Выберите новое имя вне неизменяемого снимка.')
    from .artifact_paths import protect_destination
    protect_destination(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name('.'+target.name+'.'+uuid.uuid4().hex+'.tmp')
    try:
        with zipfile.ZipFile(temporary, 'w', zipfile.ZIP_DEFLATED) as z:
            for p in sorted(root.rglob('*')):
                if p.is_file():
                    z.write(p, str(p.relative_to(root)))
        os.link(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()
    return dict(path=str(target), sha256=file_hash(target), bytes=target.stat().st_size)


def import_release(archive, cache):
    archive, cache = Path(archive).resolve(), Path(cache).resolve()
    if archive.stat().st_size > LIMIT:
        raise RouteError('EXPERIMENT_BUDGET', 'ZIP превышает128MiB.')
    digest = file_hash(archive)
    cache.mkdir(parents=True, exist_ok=True)
    final = cache/digest
    if final.exists():
        validate_release(final)
        return final
    building = cache/('.import-'+uuid.uuid4().hex)
    building.mkdir()
    try:
        with zipfile.ZipFile(archive) as z:
            items = z.infolist()
            if len(items) > 4001 or len({i.filename for i in items}) != len(items) or sum(i.file_size for i in items) > LIMIT:
                raise RouteError('EXPERIMENT_BUDGET', 'Неверный состав ZIP.')
            for item in items:
                if item.is_dir() or stat.S_ISLNK(item.external_attr >> 16) or item.flag_bits & 1:
                    raise RouteError('EXPERIMENT_PATH', 'Ссылки и зашифрованные записи не допускаются.')
                dst = path_in(building, item.filename)
                dst.parent.mkdir(parents=True, exist_ok=True)
                with z.open(item) as source, dst.open('xb') as out:
                    shutil.copyfileobj(source, out, 1024*1024)
        validate_release(building)
        if file_hash(archive) != digest:
            raise RouteError('EXPERIMENT_IMPORT_CHANGED', 'ZIP изменился во время чтения.')
        os.rename(building, final)
        return final
    finally:
        if building.exists():
            shutil.rmtree(building)
