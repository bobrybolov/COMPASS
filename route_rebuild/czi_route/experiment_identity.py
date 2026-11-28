"""Versioned project identity evidence; labels never establish acquisition identity."""
from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import sqlite3

from .analysis_contracts import sealed, verify_sealed
from .core import TARGETS
from .project import now
from .remote_contracts import digest, require

SCHEMA = 'compass.experiment-identities/1'
SNAPSHOT = 'compass.project-identity-snapshot/1'
PROOF = 'compass.experiment-project-identity-proof/1'
OBSERVATION_PROOF = 'compass.experiment-observation-link/1'
RELATIONS = ('SAME_ACQUISITION', 'DIFFERENT_OBSERVATION', 'DIFFERENT_SPECIMEN', 'UNDETERMINED')


def project_revision(directory):
    path=Path(directory).resolve()/'project.sqlite3'
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as db:
        return json.loads(db.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()[0])


def snapshot(directory):
    """Small coherent projection. Does not load rating arrays or claim a writer."""
    path = Path(directory).expanduser().resolve() / 'project.sqlite3'
    require(path.is_file(), 'IDENTITY_ORIGIN_UNAVAILABLE', 'Не найдена база исходного проекта.')
    with sqlite3.connect(path.as_uri()+'?mode=ro', uri=True) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        meta = {k: json.loads(v) for k, v in db.execute(
            "SELECT key,value FROM metadata WHERE key IN ('id','revision','title','schema','biological_n')")}
        require(meta.get('schema') == 'czi-route.project/1' and meta.get('biological_n') == 1,
                'IDENTITY_PROJECT_SCHEMA', 'Нужен проект одного биологического образца.')
        rows = [dict(kind=k, id=i, value=json.loads(v)) for k, i, v in db.execute(
            "SELECT kind,id,value FROM records WHERE kind IN ('scene','file') ORDER BY kind,id")]
    for row in rows:
        keys=('source_sha256','selectors','channel_map','source_z','shape_yx','spacing_xyz_um') if row['kind']=='scene' else (
            'sha256','content_sha256','identity','bytes','dimensions','metadata_sha256','reader','version')
        row['value']={k:v for k,v in row['value'].items() if k in keys}
    return sealed(dict(schema=SNAPSHOT, project_id=meta['id'], revision=meta['revision'],
                       title=meta['title'], source_locator=str(path.parent), scenes=[r for r in rows if r['kind']=='scene'],
                       files=[r for r in rows if r['kind']=='file']))


def empty():
    return sealed(dict(schema=SCHEMA, aliases={}, observations={}, decisions=[]))


def resolve(identities, project_id):
    """Single canonical resolver; aliases are one hop to a registered project."""
    row = (identities or {}).get('aliases', {}).get(project_id)
    return row['canonical_project_id'] if row else project_id


def scene_scope(manager,project_id):
    identities=manager.get('_identities') or {}
    row=identities.get('aliases',{}).get(project_id)
    return project_id if row and row['relationship']=='DIFFERENT_OBSERVATION' else resolve(identities,project_id)


def scene_key(manager,project_id,scene_id):
    """Resolve historical scene IDs by the proven native address, never a label."""
    row=(manager.get('_identities') or {}).get('aliases',{}).get(project_id)
    if row and row['relationship']=='SAME_ACQUISITION':
        maps=getattr(manager['projects'],'scene_maps',{})
        if project_id not in maps:
            p=row['proof'];axes=p['axes']['files']
            def address(record):
                s=record['value']
                return digest(_address(s,_selectors(s,axes[s['source_sha256']])))
            current={address(r):r['id'] for r in p['current_snapshot']['scenes']}
            maps[project_id]={r['id']:current[address(r)] for r in p['old_snapshot']['scenes']}
        require(scene_id in maps[project_id],'IDENTITY_SCENE_UNKNOWN',
                'Историческая сцена отсутствует в доказанной native-описи. Обновите согласование.')
        scene_id=maps[project_id][scene_id]
    return scene_scope(manager,project_id),scene_id


def native_inventory(value):
    return digest(dict(scenes=value['scenes'],files=value['files']))


def assignment_text(design,values):
    if not values:return 'Не заданы'
    labels=[]
    for factor in design['factors']:
        key=factor['factor_id'];value=values.get(key)
        level=next((row.get('label',row['level_id']) for row in factor.get('levels',[])
                    if row['level_id']==value),value)
        labels.append(factor.get('label',key)+': '+('неизвестно' if level is None else str(level)))
    return '; '.join(labels)


def acquisition_inventory(value):
    """Coarse duplicate-owner detector, never evidence for automatic aliasing."""
    result=[]
    for row in value['scenes']:
        scene=row['value'];sha=scene.get('source_sha256');selectors=scene.get('selectors') or {}
        if isinstance(sha,str) and len(sha)==64:
            result.append(dict(sha256=sha,selectors={k:v for k,v in selectors.items() if k not in ('X','Y','Z','C')}))
    return result


def validate_acquisition_owners(manager,identities):
    owners={}
    rows=[(pid,p.get('acquisition_inventory',[])) for pid,p in manager['projects'].items()]
    rows.extend((r['canonical_project_id'],acquisition_inventory(r['proof']['old_snapshot']))
                for r in identities.get('aliases',{}).values() if r['relationship']=='DIFFERENT_OBSERVATION')
    for pid,inventory in rows:
        for address in inventory:
            prior=owners.setdefault(address['sha256'],[])
            for other,selectors in prior:
                common=selectors.keys() & address['selectors'].keys()
                require(other==pid or any(selectors[k]!=address['selectors'][k] for k in common),
                        'IDENTITY_RECONCILIATION_REQUIRED',
                        'Эта исходная сцена уже связана с другим образцом. Проверьте UUID/наблюдение вместо добавления нового n.')
            prior.append((pid,address['selectors']))


class Projects(dict):
    """Canonical iteration/counting; immutable historical IDs remain addressable.

    This is a view, not another alias registry. JSON serialization keeps only
    canonical keys; old source/model/run documents are never rewritten.
    """
    def __init__(self, rows, identities):
        super().__init__(rows)
        self.identities = identities
        self.scene_maps = {}

    def __getitem__(self, key):
        primary=super().__getitem__(resolve(self.identities,key))
        row=self.identities.get('aliases',{}).get(key)
        if row and row['relationship']=='DIFFERENT_OBSERVATION':
            old=row['proof']['old_snapshot']
            return dict(primary,project_id=key,canonical_project_id=row['canonical_project_id'],
                        directory=row['directory'],source_revision=old['revision'],
                        native_inventory_sha256=native_inventory(old))
        return primary

    def __contains__(self, key):
        return super().__contains__(resolve(self.identities, key))

    def get(self, key, default=None):
        return self[key] if key in self else default


def view(manager, identities, commit):
    result = deepcopy(manager)
    result['projects'] = Projects(result['projects'], identities)
    result['_identities'] = deepcopy(identities)
    result['_composite_commit'] = commit
    return result


def plain(manager):
    return {k: deepcopy(dict(v) if k == 'projects' else v)
            for k, v in manager.items() if not k.startswith('_')}


def _geometry(scene):
    values = scene.get('spacing_xyz_um')
    shape = scene.get('shape_yx')
    z = scene.get('source_z')
    require(isinstance(values, (list, tuple)) and len(values)==3
            and all(type(x) in (int, float) and math.isfinite(x) and x>0 for x in values)
            and isinstance(shape, (list, tuple)) and len(shape)==2
            and all(type(n) is int and n>0 for n in shape)
            and isinstance(z, (list, tuple)) and z and all(type(n) is int for n in z)
            and len(set(z))==len(z), 'IDENTITY_GEOMETRY', 'Не закреплена физическая геометрия сцены.')
    channels = scene.get('channel_map')
    require(isinstance(channels, dict) and set(channels)==set(TARGETS)
            and all(type(n) is int and n>=0 for n in channels.values())
            and len(set(channels.values()))==len(channels),
            'IDENTITY_CHANNEL_MAP', 'Не закреплена полная карта трёх каналов.')


def _selectors(scene, axes):
    value = dict(scene.get('selectors') or {})
    require(all(isinstance(k, str) and type(v) is int and v>=0 for k, v in value.items()),
            'IDENTITY_SELECTORS', 'Недопустимые native selectors.')
    # Only a verified singleton range may complete an omitted axis.
    dimensions = axes.get('dimensions') if axes else None
    require(isinstance(dimensions, list) and dimensions, 'IDENTITY_AXES_UNKNOWN',
            'Нужны сохранённые проверенные диапазоны осей CZI.')
    require(all(isinstance(d,dict) and all(isinstance(r,list) and len(r)==2
                and all(type(x) is int for x in r) and 0<=r[0]<r[1] for r in d.values()) for d in dimensions),
            'IDENTITY_SELECTORS','Некорректные проверенные диапазоны осей.')
    candidates = [d for d in dimensions if all(k in d and d[k][0]<=v<d[k][1]
                                              for k,v in value.items())]
    require(candidates, 'IDENTITY_SELECTORS', 'Селекторы вне проверенных диапазонов CZI.')
    for axis in sorted(set().union(*(set(d) for d in candidates)) - {'X','Y','Z','C'}):
        if axis not in value:
            ranges = [d.get(axis) for d in candidates]
            require(all(r == [0,1] for r in ranges), 'IDENTITY_AXES_UNKNOWN',
                    'Опущенная ось не подтверждена как singleton: '+axis)
            value[axis] = 0
    for axis in ('H','T'):
        if axis not in value:
            require(all(d.get(axis)==[0,1] for d in candidates), 'IDENTITY_AXES_UNKNOWN',
                    'Опущенная ось '+axis+' не подтверждена CZI.')
            value[axis] = 0
    return value


def axes_from_snapshots(*snapshots):
    files={}
    for snap in snapshots:
        verify_sealed(snap,SNAPSHOT)
        for row in snap['files']:
            value=row['value'];sha=value.get('content_sha256',value.get('sha256'))
            size=value.get('bytes',(value.get('identity') or {}).get('size_bytes'))
            if not sha or not size or not value.get('dimensions'):continue
            evidence=dict(source_sha256=sha,bytes=size,dimensions=value['dimensions'],
                          reader=value.get('reader'),metadata_sha256=value.get('metadata_sha256'))
            require(sha not in files or files[sha]==evidence,'IDENTITY_CONFLICT',
                    'Для одного SHA CZI сохранены разные диапазоны осей.')
            files[sha]=evidence
    return dict(schema='compass.comparison-czi-axes/1',files=files,
                evidence_kind='REGISTERED_CZI_READER_METADATA',source_snapshots=[s['id'] for s in snapshots])


def acquisition_rows(value, axes):
    verify_sealed(value, SNAPSHOT)
    require(isinstance(axes, dict) and axes.get('files'), 'IDENTITY_AXES_UNKNOWN',
            'Нужна квитанция осей исходных CZI, привязанная к SHA.')
    result = []
    for row in value['scenes']:
        s = row['value']; _geometry(s)
        sha = s.get('source_sha256')
        require(isinstance(sha,str) and len(sha)==64 and all(c in '0123456789abcdef' for c in sha), 'IDENTITY_SOURCE_SHA', 'Нет SHA исходного CZI.')
        evidence = axes['files'].get(sha)
        require(evidence and evidence.get('source_sha256')==sha and evidence.get('bytes',0)>0,
                'IDENTITY_SOURCE_SHA', 'Диапазоны осей относятся к другому исходному CZI.')
        selectors = _selectors(s, evidence)
        candidates=[d for d in evidence['dimensions'] if all(k in d and d[k][0]<=v<d[k][1] for k,v in selectors.items())]
        require(candidates and all(s['source_z']==list(range(*d['Z']))
                and s['shape_yx']==[d['Y'][1]-d['Y'][0],d['X'][1]-d['X'][0]]
                and all(d['C'][0]<=n<d['C'][1] for n in s['channel_map'].values()) for d in candidates),
                'IDENTITY_GEOMETRY','Ожидается полный приобретённый Z и native XY/channel grid, не обработанное окно.')
        result.append(_address(s,selectors))
    require(result and len({digest(r) for r in result})==len(result),
            'IDENTITY_SCENE_ROSTER', 'Пустой или дублированный состав acquisition scenes.')
    return sorted(result,key=digest)


def _address(scene,selectors):
    return dict(source_sha256=scene['source_sha256'],selectors=selectors,
                channel_map=scene['channel_map'],source_z=scene['source_z'],
                shape_yx=scene['shape_yx'],spacing_xyz_um=scene['spacing_xyz_um'])


def proof(old, current, biological_unit_id, *, axes, author, reason):
    require(old['project_id']!=current['project_id'] and author.strip() and reason.strip()
            and biological_unit_id.strip(), 'IDENTITY_PROOF', 'Укажите разные UUID, автора и основание.')
    left, right = acquisition_rows(old, axes), acquisition_rows(current, axes)
    require(left==right, 'IDENTITY_CONFLICT',
            'Различаются исходные CZI, native selectors, каналы, Z или геометрия. Объединение запрещено.')
    return sealed(dict(schema=PROOF, relationship='SAME_ACQUISITION',
        source_project_id=old['project_id'], canonical_project_id=current['project_id'],
        biological_unit_id=biological_unit_id, old_snapshot=old, current_snapshot=current,
        acquisition_rows=right, axes=axes, author=author.strip(), reason=reason.strip()))


def verify_proof(value):
    if value.get('schema')==OBSERVATION_PROOF:
        verify_sealed(value,OBSERVATION_PROOF)
        for key in ('old_snapshot','current_snapshot'):verify_sealed(value[key],SNAPSHOT)
        require(value.get('relationship')=='DIFFERENT_OBSERVATION' and value.get('owner_confirmed') is True
                and value['author'].strip() and value['reason'].strip()
                and value['source_project_id']==value['old_snapshot']['project_id']
                and value['canonical_project_id']==value['current_snapshot']['project_id']
                and value['source_project_id']!=value['canonical_project_id'],
                'IDENTITY_PROOF','Не подтверждена связь разных наблюдений одного образца.')
        return value
    verify_sealed(value, PROOF)
    require(value.get('relationship')=='SAME_ACQUISITION', 'IDENTITY_PROOF', 'Неизвестный тип proof.')
    rebuilt = proof(value['old_snapshot'], value['current_snapshot'], value['biological_unit_id'],
                    axes=value['axes'], author=value['author'], reason=value['reason'])
    require(rebuilt==value, 'IDENTITY_PROOF', 'Proof не совпал с исходными описями.')
    return value


def observation_link(old,current,biological_unit_id,*,author,reason,owner_confirmed):
    return verify_proof(sealed(dict(schema=OBSERVATION_PROOF,relationship='DIFFERENT_OBSERVATION',
        source_project_id=old['project_id'],canonical_project_id=current['project_id'],
        biological_unit_id=biological_unit_id,old_snapshot=old,current_snapshot=current,
        owner_confirmed=owner_confirmed,author=author.strip(),reason=reason.strip())))


def install(identities, manager, value):
    verify_proof(value)
    result=deepcopy(identities); alias=value['source_project_id'];pid=value['canonical_project_id']
    require(pid in dict(manager['projects']) and alias not in dict(manager['projects'])
            and manager['projects'][pid]['biological_unit_id']==value['biological_unit_id'],
            'IDENTITY_CONFLICT', 'Другой canonical project или биологический владелец.')
    row=dict(canonical_project_id=pid, biological_unit_id=value['biological_unit_id'],
             relationship=value['relationship'], proof=value,
             directory=value['old_snapshot']['source_locator'])
    previous=result['aliases'].get(alias)
    if previous is not None and previous!=row:
        require(previous['canonical_project_id']==pid and previous['biological_unit_id']==row['biological_unit_id']
                and previous['relationship']==row['relationship']
                and native_inventory(previous['proof']['old_snapshot'])==native_inventory(value['old_snapshot'])
                and native_inventory(previous['proof']['current_snapshot'])==native_inventory(value['current_snapshot']),
                'IDENTITY_CONFLICT','Этот UUID уже связан с другой съёмкой, наблюдением или владельцем.')
        result['decisions'].append(dict(previous_proof=previous['proof']['id'],proof=value['id'],
                                        author=value['author'],reason=value['reason']))
    result['aliases'][alias]=row
    return sealed(result)


def counts(manager, comparison, identities):
    real={p['biological_unit_id'] for p in manager['projects'].values() if p['environment']=='REAL'}
    syn={p['biological_unit_id'] for p in manager['projects'].values() if p['environment']=='SYNTHETIC'}
    members=list(comparison['membership']['projects'].values())
    units=[m.get('experimental_unit_id') for m in members if m['environment']=='REAL']
    return dict(real_biological_n=len(real), synthetic_units=len(syn),
                independent_assignment_n=len(set(units)) if units and all(units) else None,
                observations=len(identities['observations']), aliases=len(identities['aliases']))


def reconcile_membership(manager, comparison, identities):
    """Only the current index is rekeyed. Frozen old documents keep their bytes."""
    from . import experiment_comparison as C
    values={}; observations=deepcopy(identities['observations'])
    for source, row in comparison['membership']['projects'].items():
        pid=resolve(identities, source)
        require(pid in dict(manager['projects']), 'IDENTITY_LOST_REFS',
                'Не разрешена membership: '+source)
        require(row['biological_unit_id']==manager['projects'][pid]['biological_unit_id']
                and row['environment']==manager['projects'][pid]['environment'],
                'IDENTITY_CONFLICT', 'Разные биологические владельцы или REAL/SYN.')
        member=dict(row,project_id=pid)
        if identities['aliases'].get(source,{}).get('relationship')=='DIFFERENT_OBSERVATION':
            observations[row['observation_id']]=dict(project_id=pid,
                biological_unit_id=row['biological_unit_id'],sample_id=row['sample_id'],
                observation_id=row['observation_id'],source_project_id=source,values=deepcopy(row['values']),
                directory=identities['aliases'][source].get('directory',manager['projects'][pid]['directory']))
            continue
        require(pid not in values or values[pid]==member, 'IDENTITY_MEMBERSHIP_CONFLICT',
                'Несколько несовместимых назначений для одного наблюдения.')
        values[pid]=member
        observations.setdefault(row['observation_id'], dict(project_id=pid,
            biological_unit_id=row['biological_unit_id'], sample_id=row['sample_id'],
            observation_id=row['observation_id'], source_project_id=source,
            values=deepcopy(row['values']), directory=manager['projects'][pid]['directory']))
    temp=deepcopy(comparison);temp['membership']=sealed(dict(schema=C.MEMBERSHIP,projects=values))
    defaults=C.members(manager,temp)
    for pid,row in defaults.items():
        observations[row['observation_id']]=dict(project_id=pid,
            biological_unit_id=row['biological_unit_id'],sample_id=row['sample_id'],
            observation_id=row['observation_id'],source_project_id=pid,values=deepcopy(row['values']),
            directory=manager['projects'][pid]['directory'])
    for alias,row in identities['aliases'].items():
        if row['relationship']=='DIFFERENT_OBSERVATION' and alias not in comparison['membership']['projects']:
            observations.setdefault(alias,dict(project_id=row['canonical_project_id'],
                biological_unit_id=row['biological_unit_id'],sample_id=alias,observation_id=alias,
                source_project_id=alias,values={},directory=row.get('directory')))
    temp['membership']=sealed(dict(schema=C.MEMBERSHIP,projects=defaults))
    result=deepcopy(identities);result['observations']=observations
    # Binding indexes may use an old UUID. Their referenced immutable bytes do not change.
    bindings={}
    for key, refs in temp['bindings'].items():
        pid=resolve(identities,key)
        require(pid in dict(manager['projects']),'IDENTITY_LOST_REFS','Не разрешена сводка '+key)
        dest=bindings.setdefault(pid,[])
        for ref in refs:
            if not any(r['id']==ref['id'] for r in dest):dest.append(ref)
    temp['bindings']=bindings
    return sealed(temp),sealed(result)
