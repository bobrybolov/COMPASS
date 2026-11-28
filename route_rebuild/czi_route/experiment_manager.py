"""Live experiment registry. No project writer, GT or legacy P12 mutation."""
from __future__ import annotations

import copy
import fcntl
import json
import os
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

from .core import TARGETS, atomic_json, file_hash
from .project import now
from .remote_contracts import digest, read_json, require, relative

SCHEMA = 'compass.experiment-manager/1'


def canonical(value, project_id):
    from .experiment_identity import resolve
    return resolve(value.get('_identities'),project_id)


def scene_scope(value,project_id):
    from .experiment_identity import scene_scope as scope
    return scope(value,project_id)


def scene_key(value,project_id,scene_id):
    from .experiment_identity import scene_key as key
    return key(value,project_id,scene_id)


def project_metadata(directory):
    from .experiment_identity import snapshot,native_inventory,acquisition_inventory
    value=snapshot(directory)
    return dict(project_id=value['project_id'],title=value['title'],source_revision=value['revision'],
                native_inventory_sha256=native_inventory(value),acquisition_inventory=acquisition_inventory(value))


def read_snapshot(path,*,expected_commit=None):
    """Restore the same resolver after a manager view crosses JSON/server IO."""
    from . import experiment_identity as I,experiment_state as S
    from .analysis_contracts import verify_sealed
    value=read_json(path)
    if '_composite_state' in value:
        state=verify_sealed(value['_composite_state'],S.SCHEMA)
        identities=verify_sealed(value['_identities'],I.SCHEMA);plain=I.plain(value)
        require(state['id']==value['_composite_commit'] and (expected_commit is None or state['id']==expected_commit)
                and state['experiment_id']==plain['experiment_id'] and state['minimum_reader']==S.MINIMUM_READER
                and state['components']['manager']['file']=='components/manager-'+digest(plain)+'.json'
                and state['components']['identities']['file']=='components/identities-'+digest(identities)+'.json',
                'EXPERIMENT_SNAPSHOT_CHANGED','Изменён frozen snapshot или его canonical resolver.')
        value=I.view(plain,identities,state['id']);value['_composite_state']=state
    else:require(expected_commit is None and '_identities' not in value,
                 'EXPERIMENT_SNAPSHOT_CHANGED','Не подтверждён composite snapshot.')
    validate(value)
    return value


def project_snapshot(directory, *, record_kinds=None):
    """Consistent read-only SQLite transaction; never claims the project writer."""
    directory = Path(directory).expanduser().resolve()
    file = directory / 'project.sqlite3'
    require(file.is_file(), 'EXPERIMENT_PROJECT_MISSING', 'Не найден проект COMPASS.')
    with sqlite3.connect(file.as_uri() + '?mode=ro', uri=True) as db:
        db.execute('BEGIN')
        meta = {k: json.loads(v) for k, v in db.execute('SELECT key,value FROM metadata')}
        require(meta.get('schema') == 'czi-route.project/1' and meta.get('biological_n') == 1,
                'EXPERIMENT_PROJECT_SCHEMA', 'Нужен поддерживаемый проект одного образца.')
        query = 'SELECT kind,id,value FROM records'
        args = tuple(record_kinds or ())
        if record_kinds is not None:
            require(args, 'EXPERIMENT_PROJECT_SCHEMA', 'Укажите типы читаемых записей.')
            query += ' WHERE kind IN (' + ','.join('?' for _ in args) + ')'
        records = [dict(kind=k, id=i, value=json.loads(v)) for k, i, v in
                   db.execute(query + ' ORDER BY kind,id', args)]
    return dict(schema='compass.project-snapshot/1', project_id=meta['id'], title=meta['title'],
                biological_n=1, source_revision=meta['revision'], records=records), meta


@contextmanager
def writer(root):
    require(not (Path(root)/'PORTABLE.json').exists(),'EXPERIMENT_READ_ONLY_REPLICA','Переносимый снимок доступен только для просмотра.')
    with (Path(root) / 'registry.lock').open('a+b') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            require(False, 'EXPERIMENT_BUSY', 'Эксперимент сейчас изменяется другим процессом.')
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def read(root):
    root = Path(root).expanduser().resolve()
    from . import experiment_state as S
    if S.managed(root):
        value=S.manager_view(S.read(root))
        if (root/'PORTABLE.json').exists():
            from .experiment_portable import view
            value=view(root,value)
        return value
    head = read_json(root / 'HEAD.json')
    file = root / relative(head['file'])
    require(file.resolve().is_relative_to(root) and not file.is_symlink()
            and file_hash(file) == head['sha256'], 'EXPERIMENT_CHANGED', 'Изменён реестр эксперимента.')
    value = read_json(file)
    validate(value)
    require(value['revision'] == head['revision'], 'EXPERIMENT_CHANGED', 'Не совпала версия реестра.')
    return value


def validate(value):
    require(value.get('schema') == SCHEMA and value.get('experiment_id')
            and type(value.get('revision')) is int and value['revision'] >= 1,
            'EXPERIMENT_SCHEMA', 'Неподдерживаемый реестр эксперимента.')
    projects = value['projects']
    require(len({p['biological_unit_id'] for p in projects.values()}) == len(projects),
            'EXPERIMENT_DUPLICATE_N', 'Один образец нельзя зарегистрировать как несколько n.')
    for pid, row in projects.items():
        require(row['project_id'] == pid and row['biological_unit_id'].strip()
                and row['environment'] in ('REAL', 'SYNTHETIC'), 'EXPERIMENT_PROJECT_ID', 'Чужая идентичность проекта.')
    for key, row in value['sources'].items():
        require(row['id'] == key and row['project_id'] in projects
                and row['biological_unit_id'] == projects[row['project_id']]['biological_unit_id']
                and row['role'] in ('TRAIN', 'CHECK', 'PROJECT') and row['target'] in TARGETS,
                'EXPERIMENT_SOURCE_ID', 'Неверная принадлежность стека.')
    for key, row in value['models'].items():
        require(row['id'] == key and row['target'] in TARGETS
                and row['route'] in ('XY', 'ORTHOGONAL') and row['experiment_id'] == value['experiment_id'],
                'EXPERIMENT_MODEL_ID', 'Чужая модель эксперимента.')
        parent = row.get('parent_model_id')
        require(parent is None or parent in value['models'] and parent != key,
                'EXPERIMENT_MODEL_PARENT', 'Не найден предшественник модели.')
        require(set(row.get('selection_model_ids',[]))<=set(value['models']),
                'EXPERIMENT_MODEL_PARENT','Не найдена модель, использованная при подборе.')
        seen = {key}
        while parent:
            require(parent not in seen, 'EXPERIMENT_MODEL_CYCLE', 'Цикл происхождения моделей.')
            seen.add(parent)
            parent = value['models'][parent].get('parent_model_id')
        lineage(value,key)
    if 'catalog' in value:
        from .learning_catalog_contracts import validate_catalog
        validate_catalog(value)
    return value


def _publish(root, value):
    from . import experiment_state as S
    require(not S.managed(root),'EXPERIMENT_HEAD_SCHEMA','Управляемый реестр требует общей транзакции.')
    validate(value)
    path = Path(root) / 'registry' / (f"{value['revision']:08d}-" + digest(value) + '.json')
    require(not path.exists(), 'EXPERIMENT_REVISION_EXISTS', 'Версия реестра уже существует.')
    atomic_json(path, value)
    atomic_json(Path(root) / 'HEAD.json', dict(revision=value['revision'], file=str(path.relative_to(root)), sha256=file_hash(path)))
    return value


def create(root, title, *, expected_n=None, experiment_id=None, managed=False):
    root = Path(root).expanduser().resolve()
    require(title.strip() and (expected_n is None or type(expected_n) is int and expected_n > 0),
            'EXPERIMENT_OPTIONS', 'Задайте название и ожидаемое число n, если оно известно.')
    root.mkdir(parents=True, exist_ok=True)
    with writer(root):
        require(not (root / 'HEAD.json').exists(), 'EXPERIMENT_EXISTS', 'Эксперимент уже существует.')
        value=dict(schema=SCHEMA, experiment_id=experiment_id or str(uuid.uuid4()),
                    title=title.strip(), expected_n=expected_n, revision=1, created_at=now(),
                    projects={}, sources={}, models={}, runs={}, common_sets={}, report_bindings=[])
        if managed:
            from .experiment_state import initialize
            return initialize(root,value)
        return _publish(root,value)


def update(root, fn, *, expected_revision=None):
    from . import experiment_state as S
    if S.managed(root):return S.update_manager(root,fn,expected_revision=expected_revision)
    with writer(root):
        value = read(root)
        require(expected_revision is None or value['revision'] == expected_revision,
                'EXPERIMENT_STALE', 'Состав изменился. Обновите эксперимент перед сохранением.')
        value = copy.deepcopy(value)
        fn(value)
        value['revision'] += 1
        return _publish(root, value)


def add_project(root, directory, biological_unit_id, *, condition=None, timepoint=None, environment='REAL', expected_revision=None):
    snap = project_metadata(directory)
    bio = biological_unit_id.strip()
    require(bio, 'EXPERIMENT_BIO_ID', 'Задайте постоянный ID биологического образца.')
    pid = snap['project_id']
    def change(value):
        from .experiment_comparison import read_registry
        require(pid not in read_registry(root,value)['aliases'],'EXPERIMENT_DUPLICATE_PROJECT',
                'Этот UUID уже согласован с подключённым образцом.')
        require(pid not in value['projects'], 'EXPERIMENT_DUPLICATE_PROJECT', 'Этот проект уже подключён; для копии используйте смену расположения.')
        require(bio not in {p['biological_unit_id'] for p in value['projects'].values()},
                'EXPERIMENT_DUPLICATE_N', 'Этот биологический образец уже подключён.')
        value['projects'][pid] = dict(project_id=pid, biological_unit_id=bio, title=snap['title'],
                directory=str(Path(directory).expanduser().resolve()), condition=condition, timepoint=timepoint,
                environment=environment, archived=False, source_revision=snap['source_revision'],
                native_inventory_sha256=snap['native_inventory_sha256'],acquisition_inventory=snap['acquisition_inventory'])
        from .experiment_identity import validate_acquisition_owners
        validate_acquisition_owners(value,value.get('_identities',{}))
    return update(root, change, expected_revision=expected_revision)


def relocate(root, project_id, directory, *, expected_revision=None):
    snap = project_metadata(directory)
    require(snap['project_id'] == project_id, 'EXPERIMENT_WRONG_PROJECT', 'В выбранной папке другой проект.')
    original=read(root);previous=original['projects'][project_id]
    require(not previous.get('native_inventory_sha256') or
            previous['native_inventory_sha256']==snap['native_inventory_sha256'],
            'IDENTITY_CONFLICT','У копии того же UUID другой состав исходных сцен.')
    if original.get('_identities',{}).get('aliases',{}).get(project_id,{}).get('relationship')=='DIFFERENT_OBSERVATION':
        from . import experiment_state as S
        def move(m,c,i):
            require(expected_revision is None or m['revision']==expected_revision,'EXPERIMENT_STALE','Состав изменился.')
            i['aliases'][project_id]['directory']=str(Path(directory).resolve())
            for row in i['observations'].values():
                if row['source_project_id']==project_id:row['directory']=str(Path(directory).resolve())
        return S.manager_view(S.transaction(root,original['_composite_commit'],move,reason='Перенос расположения наблюдения'))
    def change(v):
        v['projects'][project_id]['directory'] = str(Path(directory).expanduser().resolve())
    return update(root, change, expected_revision=expected_revision)


def archive(root, project_id, archived=True, *, expected_revision=None):
    return update(root, lambda v: v['projects'][project_id].update(archived=bool(archived)), expected_revision=expected_revision)


def detach(root,project_id,*,expected_revision=None):
    """Detach only unused membership; retained lineage never becomes an orphan."""
    def change(v):
        from .experiment_comparison import read_registry
        pid=canonical(v,project_id);comparison=read_registry(root,v)
        require(not comparison['bindings'].get(pid),
                'EXPERIMENT_PROJECT_IN_USE','У проекта уже есть закреплённая сводка. Используйте архивирование.')
        bio=v['projects'][pid]['biological_unit_id']
        def references(value):
            if isinstance(value,str):return canonical(v,value)==pid
            if isinstance(value,dict):return any(references(r) for r in value.values())
            if isinstance(value,(list,tuple)):return any(references(r) for r in value)
            return False
        from .experiment_comparison import load,PLAN,SNAPSHOT
        used_documents=any(references(load(root,ref,schema))
            for field,schema in [('plans',PLAN),('snapshots',SNAPSHOT),('aliases','compass.experiment-project-alias/1')]
            for ref in comparison[field].values())
        require(not any(canonical(v,s['project_id'])==pid for s in v['sources'].values())
                and not any(bio in m.get('trained_biological_units',[]) for m in v['models'].values())
                and not any(r['canonical_project_id']==pid for r in v.get('_identities',{}).get('aliases',{}).values())
                and not used_documents and not references(v['runs']) and not references(v['common_sets']),
                'EXPERIMENT_PROJECT_IN_USE','У проекта уже есть источники или история. Используйте архивирование.')
        del v['projects'][pid]
    return update(root,change,expected_revision=expected_revision)


def capture(root, path, *, expected_sha256=None,immutable=False):
    """Content-addressed verified copy. Existing immutable data is never moved."""
    root = Path(root).resolve(); path = Path(path).resolve()
    require(not (root/'PORTABLE.json').exists(),'EXPERIMENT_READ_ONLY_REPLICA','Новые объекты не записываются в переносимый снимок.')
    h = file_hash(path)
    require(expected_sha256 in (None, h), 'EXPERIMENT_FILE_CHANGED', 'Изменился выбранный файл.')
    dest = root / 'objects' / h
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        require(shutil.disk_usage(root).free >= path.stat().st_size + 64*1024**2,
                'CATALOG_DISK','Недостаточно места для неизменяемой копии; реестр не изменён.')
        stage = dest.with_name('.' + h + '.' + str(uuid.uuid4()))
        try:
            # Read-only mode and an objects/<sha> name do not make another
            # owner's inode immutable. A new closure owns its copy.
            shutil.copyfile(path, stage)
            require(file_hash(stage) == h, 'EXPERIMENT_FILE_CHANGED', 'Файл изменился при копировании.')
            with stage.open('rb') as f: os.fsync(f.fileno())
            os.replace(stage, dest)
            dest.chmod(0o444)
        finally:
            if stage.exists(): stage.unlink()
    require(not dest.is_symlink() and file_hash(dest) == h, 'EXPERIMENT_OBJECT_CHANGED', 'Повреждён объект эксперимента.')
    return dict(file=str(dest.relative_to(root)), sha256=h, bytes=dest.stat().st_size)


def checked(root, row):
    path = Path(root) / relative(row['file'])
    require(path.resolve().is_relative_to(Path(root).resolve()) and not path.is_symlink()
            and path.is_file() and file_hash(path) == row['sha256'],
            'EXPERIMENT_OBJECT_CHANGED', 'Объект отсутствует или изменён.')
    return path


def add_sources(root, rows, *, expected_revision=None):
    rows = copy.deepcopy(rows)
    def change(v):
        install_sources(root,v,rows)
    return update(root, change, expected_revision=expected_revision)


def install_sources(root,v,rows):
    """Same validator inside an atomic catalogue transaction."""
    for supplied in rows:
        # Historical observation IDs are persisted contracts. Resolve them for
        # comparison, never rewrite them during an unrelated registry update.
        row=copy.deepcopy(supplied)
        project = v['projects'][row['project_id']]
        require(row['biological_unit_id'] == project['biological_unit_id'] and row['environment'] == project['environment'],
                'EXPERIMENT_SOURCE_ID', 'Стек относится к другому образцу или типу данных.')
        row.pop('registered_revision',None)
        row['id'] = digest({k: x for k, x in row.items() if k != 'id'})
        # REAL source identity is native content + scene/grid, not a filename.
        for old in v['sources'].values():
            same_scene=scene_key(v,old['project_id'],old['scene_id'])==scene_key(v,row['project_id'],row['scene_id'])
            if old['native_identity'] == row['native_identity'] or same_scene:
                require(canonical(v,old['project_id']) == canonical(v,row['project_id']) and (old['role'] == row['role'] or 'PROJECT' in (old['role'],row['role'])),
                        'EXPERIMENT_SOURCE_ALIAS', 'Один источник нельзя выдать за другой n или сменить TRAIN/CHECK.')
        checked(root, row['data'])
        row['registered_revision']=v['sources'].get(row['id'],{}).get('registered_revision',v['revision']+1)
        v['sources'][row['id']] = row

def register_model(root, row, *, expected_revision=None):
    row = copy.deepcopy(row)
    for key in ('weights', 'card'):
        checked(root, row[key])
    row['id'] = digest({k: x for k, x in row.items() if k != 'id'})
    def change(v):
        require(row['experiment_id'] == v['experiment_id'], 'EXPERIMENT_MODEL_ID', 'Модель другого эксперимента.')
        check_model_conflict(v,row)
        v['models'][row['id']] = row
    value = update(root, change, expected_revision=expected_revision)
    return row['id'], value


def check_model_conflict(value,row):
    for old in value['models'].values():
        if old['weights']['sha256']==row['weights']['sha256'] and old['target']==row['target']:
            require(old['route']==row['route'] and old['model_engine']==row['model_engine']
                    and (old['run_id']!=row['run_id'] or old['card']['sha256']==row['card']['sha256']),
                    'MODEL_PROVENANCE_CONFLICT','Те же веса имеют противоречащую карту или маршрут. Прежняя запись сохранена.')


def lineage(value, model_id):
    """Ordered transitive exposure, including validation/selection, not just gradients."""
    out = []; seen = set(); active=set()
    def visit(mid):
        require(mid not in active,'EXPERIMENT_MODEL_CYCLE','Цикл происхождения моделей.')
        if mid in seen:return
        require(mid in value['models'],'MODEL_PARENT_MISSING','Не найден предшественник модели.')
        active.add(mid);row=value['models'][mid];out.append(copy.deepcopy(row));seen.add(mid)
        for parent in dict.fromkeys([row.get('parent_model_id'),*row.get('selection_model_ids',[])]):
            if parent:visit(parent)
        active.remove(mid)
    if model_id:visit(model_id)
    return out


def exposures(value, model_id):
    rows = lineage(value, model_id) if model_id else []
    identities={s for row in rows for s in row['exposure']['source_identities']}
    # Preparation/GT revisions of an already observed acquisition do not make
    # that scene unseen. Registry history retains the original identity anchors.
    scenes={scene_key(value,s['project_id'],s['scene_id']) for s in value['sources'].values() if s['role']=='TRAIN' and s['native_identity'] in identities}
    identities.update(s['native_identity'] for s in value['sources'].values() if s['role']=='TRAIN' and scene_key(value,s['project_id'],s['scene_id']) in scenes)
    return dict(source_identities=sorted(identities),
                biological_units=sorted({s for row in rows for s in row['exposure']['biological_units']}),
                history_known=all(row['exposure']['history_known'] for row in rows))


def readiness(root, value=None):
    value = value or read(root); out = []
    for pid, p in value['projects'].items():
        rows = [s for s in latest_sources(value) if canonical(value,s['project_id']) == pid]
        out.append(dict(p, state='ARCHIVED' if p['archived'] else 'AVAILABLE' if (Path(p['directory'])/'project.sqlite3').is_file() else 'ORIGIN_UNAVAILABLE',
                    TRAIN=len({scene_key(value,r['project_id'],r['scene_id']) for r in rows if r['role'] == 'TRAIN'}),
                    CHECK=len({scene_key(value,r['project_id'],r['scene_id']) for r in rows if r['role'] == 'CHECK'}),
                    targets={t: dict(TRAIN=sum(r['role']=='TRAIN' and r['target']==t for r in rows),
                                     CHECK=sum(r['role']=='CHECK' and r['target']==t for r in rows)) for t in TARGETS}))
    return out


def project_context(directory):
    snap,meta=project_snapshot(directory);directory=Path(directory).resolve()
    owners=[r['value'] for r in snap['records'] if r['kind']=='owner_data_bundle']
    active=next((r for r in owners if r.get('id')==meta.get('setting:owner_data_bundle_id') and meta.get('setting:owner_data_bundle_id')),None)
    bundle=directory/(active or owners[-1])['path']/'bundle.json' if active or owners else None
    train=str(bundle) if bundle else meta.get('setting:real_train_input_manifest','')
    checks=[r['value'] for r in snap['records'] if r['kind']=='check_data_bundle']
    check=str(bundle) if bundle else str(directory/checks[-1]['path']/'bundle.json') if checks else ''
    return dict(snapshot=snap,directory=str(directory),training_manifest=train,check_manifest=check,
                checkpoint=meta.get('setting:cellpose_checkpoint','') or str(Path.home()/'.local/share/compass-czi63x/model-inputs/cpsam_v2-0f1cc3f7ecdd8a03/cpsam_v2'),
                python=meta.get('setting:cellpose_python',''))


def latest_sources(value):
    groups={}
    for row in value['sources'].values():
        key=(*scene_key(value,row['project_id'],row['scene_id']),row['target'],row['role'])
        previous=groups.get(key)
        if previous is None or (row.get('registered_revision',0),row['id'])>(previous.get('registered_revision',0),previous['id']):groups[key]=row
    return list(groups.values())
