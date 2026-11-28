"""One versioned experiment commit point, with legacy roots kept intact."""
from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import platform
import shutil
import tempfile
import uuid

from .analysis_contracts import sealed, verify_sealed
from .core import file_hash
from .project import now
from .remote_contracts import digest, read_json, relative, require
from .xy_volume_acceptance import durable_json, sync
from . import experiment_identity as I

SCHEMA = 'compass.experiment-state/1'
HEAD = 'compass.experiment-head/2'
PORTABLE_HEAD = 'compass.experiment-portable-head/1'
MINIMUM_READER = 'MULTIPROJECT_STATE_V1'


def writer_source():
    from . import __version__
    folder=Path(__file__).parent
    return dict(version=__version__,files={name:file_hash(folder/name) for name in
        ('experiment_state.py','experiment_identity.py','experiment_manager.py','experiment_comparison.py')})


def host_identity():
    path=Path('/etc/machine-id')
    return digest(dict(platform=platform.system(), identity=path.read_text().strip()
                       if path.is_file() else platform.node()))


def managed(root):
    path=Path(root)/'HEAD.json'
    if not path.exists():return False
    schema=read_json(path).get('schema')
    require(schema in (None, HEAD, PORTABLE_HEAD), 'EXPERIMENT_HEAD_SCHEMA', 'Неподдерживаемая редакция HEAD эксперимента.')
    return schema in (HEAD, PORTABLE_HEAD)


def _file(root, ref):
    root=Path(root).resolve();path=root/relative(ref['file'])
    require(not any((root/Path(*path.relative_to(root).parts[:i])).is_symlink()
                    for i in range(1,len(path.relative_to(root).parts)+1))
            and path.resolve().is_relative_to(root) and path.is_file()
            and path.stat().st_size==ref['bytes'] and file_hash(path)==ref['sha256'],
            'EXPERIMENT_COMPONENT_CHANGED', 'Изменён компонент реестра: '+ref['file'])
    return path


def _write(root, kind, value):
    path=Path(root)/'components'/(kind+'-'+digest(value)+'.json')
    if path.exists():
        require(read_json(path)==value,'EXPERIMENT_COMPONENT_CHANGED','Подменён immutable компонент.')
    else:
        path.parent.mkdir(parents=True,exist_ok=True);durable_json(path,value)
    return dict(file=path.relative_to(root).as_posix(),sha256=file_hash(path),bytes=path.stat().st_size)


def _legacy_aliases(root, manager, comparison):
    from . import experiment_comparison as C
    identities=I.empty()
    for alias,ref in comparison['aliases'].items():
        value=C.load(root,ref,'compass.experiment-project-alias/1')
        pid=value['registered_project_id']
        require(alias==value['source_project_id'] and pid in manager['projects']
                and value['biological_unit_id']==manager['projects'][pid]['biological_unit_id'],
                'IDENTITY_CONFLICT','Исторический alias относится к другому образцу.')
        identities['aliases'][alias]=dict(canonical_project_id=pid,
            biological_unit_id=value['biological_unit_id'],relationship='LEGACY_NUMERIC_ALIAS',
            legacy_reference=deepcopy(ref))
    return sealed(identities)


def audit(manager, comparison, identities):
    """Reference validation is independent of titles and object/scene labels."""
    from . import experiment_manager as M, experiment_comparison as C
    M.validate(I.view(manager,identities,''))
    I.validate_acquisition_owners(manager,identities)
    verify_sealed(comparison, C.REGISTRY)
    verify_sealed(comparison['design'], C.DESIGN)
    verify_sealed(comparison['membership'], C.MEMBERSHIP)
    verify_sealed(identities,I.SCHEMA)
    require(comparison['experiment_id']==manager['experiment_id'],
            'IDENTITY_CONFLICT','Реестры разных экспериментов.')
    projects=set(manager['projects'])
    for alias,row in identities['aliases'].items():
        pid=row['canonical_project_id']
        require(alias not in projects and pid in projects
                and row['biological_unit_id']==manager['projects'][pid]['biological_unit_id'],
                'IDENTITY_CONFLICT','Цикл, другой владелец или конфликт alias.')
        if row['relationship'] in ('SAME_ACQUISITION','DIFFERENT_OBSERVATION'):I.verify_proof(row['proof'])
        else:require(row['relationship'] in ('LEGACY_NUMERIC_ALIAS','DIFFERENT_OBSERVATION'),
                     'IDENTITY_CONFLICT','Неизвестное отношение проектов.')
    lost=[]
    def inspect(value,where):
        if isinstance(value,dict):
            for k,v in value.items():
                if k in ('project_id','source_project_id','registered_project_id','canonical_project_id') and isinstance(v,str):
                    if I.resolve(identities,v) not in projects:lost.append(dict(reference=v,where=where+'.'+k))
                elif k in ('project_ids','trained_project_ids') and isinstance(v,list):
                    lost.extend(dict(reference=p,where=where+'.'+k) for p in v if I.resolve(identities,p) not in projects)
                elif k not in ('proof','legacy_reference'):inspect(v,where+'.'+k)
        elif isinstance(value,list):
            for i,v in enumerate(value):inspect(v,where+f'[{i}]')
    for key in ('sources','models','runs','common_sets'):inspect(manager[key],'manager.'+key)
    for key in comparison['membership']['projects']:
        if I.resolve(identities,key) not in projects:lost.append(dict(reference=key,where='membership'))
    for field in ('bindings','analysis_offers','analysis_workspaces'):
        for key in comparison.get(field,{}):
            if I.resolve(identities,key) not in projects:lost.append(dict(reference=key,where=field))
    for row in identities['observations'].values():
        require(row['project_id'] in projects and row['biological_unit_id']==manager['projects'][row['project_id']]['biological_unit_id'],
                'IDENTITY_CONFLICT','Наблюдение относится к другому образцу.')
    require(not lost,'IDENTITY_LOST_REFS','Не разрешены ссылки: '+json.dumps(lost,ensure_ascii=False))
    factors={f['factor_id']:f for f in comparison['design']['factors']}
    for pid,row in comparison['membership']['projects'].items():
        C.assignments(factors,row['values'])
        require(row['project_id']==pid and row['biological_unit_id']==manager['projects'][pid]['biological_unit_id'],
                'IDENTITY_CONFLICT','Назначения принадлежат другому наблюдению.')
    return dict(lost_refs=0,**I.counts(manager,comparison,identities))


def validate_references(root,comparison,*,parent=None,full=False):
    from . import experiment_comparison as C, experiment_analysis_binding as B
    for field,schema in [('aliases',B.ALIAS)]:
        for ref in comparison[field].values():C.load(root,ref,schema)
    for ref in comparison['plans'].values():C.load_plan(root,ref)
    for ref in comparison['snapshots'].values():C.load_snapshot(root,ref)
    for key,ref in comparison.get('question_looks',{}).items():
        value=C.load(root,ref,'compass.experiment-question-look/1')
        require(value['id']==key and value['snapshot_id'] in comparison['snapshots'],
            'D08_LOOK','История просмотра относится к другому снимку.')
    if comparison.get('article_supplements'):
        from .article_intake import FOLDER as ARTICLE_FOLDER, open_result
        head = comparison.get('article_supplement_head')
        require(not head or head in comparison['article_supplements'],'ARTICLE_REFERENCE')
        for key, ref in comparison['article_supplements'].items():
            require(ref['id'] == key and ref['file'] == ARTICLE_FOLDER+'/'+key+'.json', 'ARTICLE_REFERENCE')
            if full and ref != (parent or {}).get('article_supplements', {}).get(key):
                open_result(root, ref,comparison=comparison)
    domain_results=comparison.get('article_domain_results',{})
    if domain_results or comparison.get('article_domain_heads') or (parent or {}).get('article_domain_results'):
        require(all(domain_results.get(k,{}).get('supplement')==s for s,k in comparison.get('article_domain_heads',{}).items()),'ARTICLE_REFERENCE')
        from .article_domains import open_result as open_domains
        previous=(parent or {}).get('article_domain_results',{})
        require(all(domain_results.get(k)==v for k,v in previous.items()),'ARTICLE_REFERENCE')
        for k,ref in domain_results.items():
            require(ref['id']==k,'ARTICLE_REFERENCE')
            open_domains(root,ref,comparison=comparison,verify_files=full and ref!=previous.get(k))
    if any('article_photometry_results' in v or 'article_photometry_heads' in v for v in (comparison,parent or {})):
        from .article_photometry import SLOT, HEADS, open_result as open_photometry
        rows = comparison.get(SLOT,{})
        old = (parent or {}).get(SLOT,{})
        require(all(rows.get(k)==v for k,v in old.items()) and all(rows.get(k,{}).get('geometry')==g
                for g,k in comparison.get(HEADS,{}).items()),'ARTICLE_REFERENCE')
        for k,ref in rows.items():
            require(k==ref['id'],'ARTICLE_REFERENCE')
            open_photometry(root,ref,comparison=comparison,verify_files=full and old.get(k)!=ref)
    if any('article_profile_results' in v or 'article_profile_heads' in v for v in (comparison,parent or {})):
        from .article_profiles import SLOT, HEADS, open_result as open_profiles
        rows, old = comparison.get(SLOT,{}), (parent or {}).get(SLOT,{})
        require(all(rows.get(k)==r for k,r in old.items()) and all(rows.get(k,{}).get('photometry')==p
                for p,k in comparison.get(HEADS,{}).items()), 'ARTICLE_REFERENCE')
        for k,r in rows.items():
            require(k==r['id'], 'ARTICLE_REFERENCE')
            open_profiles(root,r,comparison=comparison,verify_files=full and old.get(k)!=r)
    if any('article_technical_results' in v or 'article_technical_heads' in v for v in (comparison,parent or {})):
        from .article_technical import SLOT, HEADS, open_result as open_technical
        rows,old=comparison.get(SLOT,{}),(parent or {}).get(SLOT,{})
        require(all(rows.get(k)==r for k,r in old.items()) and all(rows.get(k,{}).get('geometry')==g
                for g,k in comparison.get(HEADS,{}).items()),'ARTICLE_REFERENCE')
        for k,r in rows.items():
            require(k==r['id'],'ARTICLE_REFERENCE')
            open_technical(root,r,comparison=comparison,verify_files=full and old.get(k)!=r)
    if any('article_cumulative_results' in v or 'article_cumulative_heads' in v for v in (comparison,parent or {})):
        from .article_cumulative import SLOT, HEADS, open_result as open_cumulative
        rows,old=comparison.get(SLOT,{}),(parent or {}).get(SLOT,{})
        require(all(rows.get(k)==r for k,r in old.items()) and all(rows.get(k,{}).get('technical')==f
                for f,k in comparison.get(HEADS,{}).items()),'ARTICLE_REFERENCE')
        for k,r in rows.items():
            require(k==r['id'],'ARTICLE_REFERENCE')
            open_cumulative(root,r,comparison=comparison,verify_files=full and old.get(k)!=r)
    if comparison.get('raw_inventories'):
        from .experiment_raw_inventory import FOLDER, load as load_raw_inventory
        previous_raw=(parent or {}).get('raw_inventories',{})
        for key,ref in comparison['raw_inventories'].items():
            require(ref['id']==key and ref['file']==FOLDER+'/'+key+'.json','RAW_INVENTORY_BINDING','Адрес паспорта RAW изменён.')
            if full and ref!=previous_raw.get(key):
                value=load_raw_inventory(root,ref)
                require(value['experiment_id']==comparison['experiment_id'],'RAW_INVENTORY_BINDING','Паспорт чужого эксперимента.')
    if any('common_cluster_documents' in v or 'common_cluster_active' in v for v in (comparison,parent or {})):
        from .experiment_clusters import validate_registry as validate_clusters
        validate_clusters(root,comparison,parent=parent,full=full)
    if 'method_provenance' in comparison or 'method_provenance' in (parent or {}):
        from .learning_method_provenance import validate_registry as validate_methods
        validate_methods(root,comparison,parent=parent,full=full)
    if 'fluorometry' in comparison or 'fluorometry' in (parent or {}):
        from .experiment_fluorometry_registry import validate_registry as validate_fluorometry
        validate_fluorometry(root,comparison,parent=parent,full=full)
    if any(key in comparison or key in (parent or {})
           for key in ('channel_checks','channel_density_thresholds','channel_density_plans','channel_archive_looks')):
        from .learning_channel_validation import validate_registry
        validate_registry(root,comparison,parent=parent,full=full)
    from .experiment_measurement import load_profile
    for ref in comparison['profiles'].values():load_profile(root,ref)
    common=comparison.get('common_p10',{})
    require(isinstance(common,dict) and set(common)<={'REAL','SYNTHETIC'},'COMMON_P10_REFERENCE','Неверная область эталона P10.')
    require(all(common.get(environment)==ref for environment,ref in (parent or {}).get('common_p10',{}).items()),
            'COMMON_P10_ALREADY_FROZEN','Нельзя заменить закреплённый общий P10.')
    if common:
        from .experiment_p10 import validate_profile
        for environment,ref in common.items():
            validate_profile(C.load(root,ref,'compass.guard-reference/1'),comparison['experiment_id'],environment)
    from . import project_analysis_handoff as H
    for field,schema in [('analysis_offers',H.SCHEMA),('analysis_workspaces',H.WORKSPACE)]:
        for pid,rows in comparison.get(field,{}).items():
            for ref in rows:
                value=C.load(root,ref,schema)
                require(value['project_id']==pid,'ANALYSIS_PROJECT','Ссылка Analysis другого проекта.')
    previous={r['id'] for rows in (parent or {}).get('bindings',{}).values() for r in rows}
    for rows in comparison['bindings'].values():
        for ref in rows:
            if full and ref['id'] not in previous:B.open_binding(root,ref)
            else:
                p=C.root_path(root)/'bindings'/C.identifier(ref['id'])/'binding.json'
                require(not p.is_symlink() and file_hash(p)==ref['sha256'],
                        'COMPARISON_BINDING_CHANGED','Изменена закреплённая сводка.')
                value=verify_sealed(read_json(p),B.SCHEMA)
                require(value['id']==ref['id'],'COMPARISON_BINDING_CHANGED','Подменена сводка.')


def read_components(root, commit_id=None):
    """Read the sealed registry and identities without opening linked results.

    Read-only inspection must validate each artifact it actually uses.
    Writers and execution gates use read(), with full reference validation.
    """
    root=Path(root).expanduser().resolve();head=read_json(root/'HEAD.json')
    if head.get('schema')==PORTABLE_HEAD:
        wrapper=verify_sealed(head,PORTABLE_HEAD)
        marker=verify_sealed(read_json(root/'PORTABLE.json'),'compass.experiment-portable-root/1')
        require(wrapper['export_id']==marker['export_id'] and wrapper['head']['file']=='SOURCE_HEAD.json',
            'EXPERIMENT_IMPORT_IDENTITY','Переносимый заголовок другой редакции.')
        head=read_json(_file(root,wrapper['head']))
        require(head['commit']['id']==marker['source_commit'],'EXPERIMENT_IMPORT_IDENTITY','Исходный HEAD не совпал.')
    require(head.get('schema')==HEAD,'EXPERIMENT_HEAD_SCHEMA','Нужен управляемый реестр head/2.')
    if commit_id is None:value=verify_sealed(read_json(_file(root,head['commit'])),SCHEMA)
    else:
        require(isinstance(commit_id,str) and len(commit_id)==64 and all(x in '0123456789abcdef' for x in commit_id),
                'EXPERIMENT_COMMIT','Недопустимый адрес commit.')
        path=root/'commits'/(commit_id+'.json')
        require(not path.is_symlink() and path.is_file(),'EXPERIMENT_COMMIT','Недоступна сохранённая редакция.')
        value=verify_sealed(read_json(path),SCHEMA)
    require((value['id']==commit_id if commit_id is not None else
             value['id']==head['commit']['id'] and value['authority_id']==head['authority_id']
             and value['authority_epoch']==head['authority_epoch'] and value['revision']==head['revision'])
            and value['minimum_reader']==MINIMUM_READER,
            'EXPERIMENT_COMMIT','Не совпал commit эксперимента.')
    require(set(value['components'])=={'manager','comparison','identities'},
            'EXPERIMENT_COMMIT','Неполный состав обязательных компонентов.')
    parts={k:read_json(_file(root,r)) for k,r in value['components'].items()}
    require(value['experiment_id']==parts['manager']['experiment_id']
            and type(value['authority_epoch']) is int and value['authority_epoch']>=1,
            'EXPERIMENT_COMMIT','Компоненты относятся к другому эксперименту или epoch.')
    audit(**parts)
    return dict(value,**parts)


def read(root, commit_id=None):
    root = Path(root).expanduser().resolve()
    bundle = read_components(root,commit_id)
    validate_references(root,bundle['comparison'])
    return bundle


def manager_view(bundle):
    result=I.view(bundle['manager'],bundle['identities'],bundle['id'])
    result['_composite_state']={k:deepcopy(v) for k,v in bundle.items() if k not in ('manager','comparison','identities')}
    return result


def writable(bundle,root):
    require(not (Path(root)/'PORTABLE.json').exists(),'EXPERIMENT_READ_ONLY_REPLICA',
            'Это переносимый снимок для просмотра. Автоматического writer или продолжения заданий нет.')
    require(bundle['owner_host']==host_identity() and bundle['owner_root']==str(Path(root).resolve()),'EXPERIMENT_READ_ONLY_REPLICA',
            'Это реплика другого authority. Просмотр доступен; запись требует отдельного переноса authority.')
    release=Path(root)/'authority-release.json'
    if release.exists():
        value=verify_sealed(read_json(release),'compass.experiment-authority-release/1')
        require(value['authority_epoch']<bundle['authority_epoch'],'EXPERIMENT_AUTHORITY_RELEASED',
                'Право записи этой редакции передано. История остаётся доступной.')


def _publish(root, manager, comparison, identities, *, parent=None, migration=None,
             author, reason, owner_root=None, fault=lambda phase:None):
    from . import experiment_comparison as C
    manager=I.plain(manager)
    identities=deepcopy(identities)
    for alias,row in _legacy_aliases(root,manager,comparison)['aliases'].items():
        previous=identities['aliases'].get(alias)
        require(previous is None or previous['canonical_project_id']==row['canonical_project_id'],
                'IDENTITY_CONFLICT','Новая сводка конфликтует с canonical identity.')
        identities['aliases'].setdefault(alias,row)
    identities=sealed(identities)
    comparison,identities=I.reconcile_membership(manager,comparison,identities)
    comparison=sealed(comparison);identities=sealed(identities)
    audit(manager,comparison,identities)
    validate_references(root,comparison,parent=parent['comparison'] if parent else None,full=True)
    parts={}
    for key,value in [('manager',manager),('comparison',comparison),('identities',identities)]:
        parts[key]=_write(root,key,value);fault('after_'+key)
    value=sealed(dict(schema=SCHEMA,experiment_id=manager['experiment_id'],
        authority_id=parent['authority_id'] if parent else str(uuid.uuid4()),
        authority_epoch=parent['authority_epoch'] if parent else 1,
        owner_host=parent['owner_host'] if parent else host_identity(),
        owner_root=parent['owner_root'] if parent else str(Path(owner_root or root).resolve()),
        revision=parent['revision']+1 if parent else 1,parent_commit=parent['id'] if parent else None,
        minimum_reader=MINIMUM_READER,capabilities=[MINIMUM_READER,'CANONICAL_PROJECT_RESOLVER_V1'],
        writer_source=writer_source(),
        components=parts,author=author,reason=reason,at=now(),migration=migration if parent is None else parent['migration']))
    path=Path(root)/'commits'/(value['id']+'.json');path.parent.mkdir(parents=True,exist_ok=True)
    durable_json(path,value);fault('after_commit')
    ref=dict(id=value['id'],file=path.relative_to(root).as_posix(),bytes=path.stat().st_size,sha256=file_hash(path))
    fault('before_head')
    durable_json(Path(root)/'HEAD.json',dict(schema=HEAD,commit=ref,revision=value['revision'],
                  authority_id=value['authority_id'],authority_epoch=value['authority_epoch']))
    sync(root);fault('after_head')
    return read(root)


def transaction(root, expected_commit, action, *, author='COMPASS', reason='registry update', fault=lambda phase:None):
    from .experiment_manager import writer
    with writer(root):
        old=read(root);writable(old,root)
        require(expected_commit==old['id'],'EXPERIMENT_STALE','Сохранённый предпросмотр устарел. Обновите его.')
        m,c,i=deepcopy(old['manager']),deepcopy(old['comparison']),deepcopy(old['identities'])
        action(m,c,i)
        if (m,c,i)==(old['manager'],old['comparison'],old['identities']):return old
        m['revision']+=1
        c.update(revision=c['revision']+1,manager_revision=m['revision']);c=sealed(c)
        return _publish(root,m,c,i,parent=old,author=author,reason=reason,fault=fault)


def update_manager(root, action, *, expected_revision=None):
    old=read(root)
    def change(m,c,i):
        require(expected_revision is None or m['revision']==expected_revision,
                'EXPERIMENT_STALE','Состав изменился. Обновите эксперимент.')
        v=I.view(m,i,old['id']);action(v);m.clear();m.update(I.plain(v))
        removed=set(old['manager']['projects'])-set(m['projects'])
        if removed:
            c['membership']=sealed(dict(schema=c['membership']['schema'],projects={
                p:r for p,r in c['membership']['projects'].items() if p not in removed}))
            i['observations']={k:r for k,r in i['observations'].items() if r['project_id'] not in removed}
    return manager_view(transaction(root,old['id'],change))


def update_comparison(root, expected, action):
    old=read(root)
    def change(m,c,i):
        require(tuple(expected)==(m['revision'],c['revision']),
                'COMPARISON_STALE','Состав эксперимента изменился. Обновите просмотр.')
        action(I.view(m,i,old['id']),c)
    return transaction(root,old['id'],change)['comparison']


def source_token(root):
    root=Path(root).resolve()
    if managed(root):return read(root)['id']
    files=[root/'HEAD.json',root/'comparison/HEAD.json']
    return digest({p.relative_to(root).as_posix():file_hash(p) if p.is_file() else None for p in files})


def preview(root, proofs=()):
    from . import experiment_manager as M, experiment_comparison as C
    token=source_token(root)
    is_managed=managed(root)
    if is_managed:
        old=read(root);m,c,i=old['manager'],old['comparison'],old['identities']
    else:
        m=M.read(root);c=C.read_registry(root,m);i=_legacy_aliases(root,m,c)
    before=I.counts(m,c,i);conflicts=[]
    m=deepcopy(m)
    selected={p['canonical_project_id'] for p in proofs}
    for pid,project in m['projects'].items():
        if is_managed and pid not in selected:continue
        if (Path(project['directory'])/'project.sqlite3').is_file():
            snap=I.snapshot(project['directory'])
            require(snap['project_id']==project['project_id'],'IDENTITY_CONFLICT','В рабочем locator другой UUID.')
            project.update(source_revision=snap['revision'],native_inventory_sha256=I.native_inventory(snap),
                           acquisition_inventory=I.acquisition_inventory(snap))
    for p in proofs:
        try:
            require(I.snapshot(m['projects'][p['canonical_project_id']]['directory'])==p['current_snapshot'],
                    'EXPERIMENT_STALE','Рабочий проект изменился после проверки proof.')
            i=I.install(i,m,p)
        except Exception as error:conflicts.append(dict(code=getattr(error,'code','IDENTITY_CONFLICT'),reason=str(error)))
    try:
        c,i=I.reconcile_membership(m,c,i);after=audit(m,c,i)
    except Exception as error:
        conflicts.append(dict(code=getattr(error,'code','IDENTITY_CONFLICT'),reason=str(error)));after=None
    require(source_token(root)==token,'EXPERIMENT_STALE','Исходный реестр изменился во время проверки.')
    return sealed(dict(schema='compass.experiment-migration-preview/1',source_root=str(Path(root).resolve()),
        source_token=token,before=before,after=after,conflicts=conflicts,proofs=list(proofs),
        state='READY' if not conflicts else 'IDENTITY_CONFLICT',manager=m,comparison=c,identities=i))


def migrate(root, destination, reviewed, *, author, reason, maximum_bytes=8*1024**3,
            progress=lambda **kw:None, fault=lambda phase:None):
    """New root only; no SQLite links, source rewriting or automatic job replay."""
    from . import experiment_manager as M
    verify_sealed(reviewed,'compass.experiment-migration-preview/1')
    root=Path(root).resolve();destination=Path(destination).expanduser().absolute()
    require(not destination.is_symlink(),'EXPERIMENT_MIGRATION_PATH','Ссылка вместо нового каталога.')
    destination=destination.resolve()
    require(reviewed['source_root']==str(root) and reviewed['state']=='READY' and author.strip() and reason.strip(),
            'IDENTITY_CONFLICT','Сначала завершите непротиворечивый предпросмотр и укажите основание.')
    require(not managed(root),'EXPERIMENT_MIGRATION','Управляемый root согласуется транзакцией.')
    require(source_token(root)==reviewed['source_token'],'EXPERIMENT_STALE','Исходный реестр изменился.')
    if destination.exists():
        previous=read(destination)
        require(previous['migration']['preview_id']==reviewed['id'],
                'EXPERIMENT_DESTINATION_EXISTS','Каталог принадлежит другому переходу.')
        return previous
    require(not destination.is_symlink() and not destination.is_relative_to(root),
            'EXPERIMENT_MIGRATION_PATH','Выберите новый каталог вне исходного эксперимента.')
    destination.parent.mkdir(parents=True,exist_ok=True)
    # Heavy copying and validation never hold the live legacy registry writer.
    require(source_token(root)==reviewed['source_token'],'EXPERIMENT_STALE','Состав изменился до записи.')
    fresh=preview(root,reviewed['proofs'])
    require(fresh==reviewed,'EXPERIMENT_STALE','Предпросмотр больше не совпадает с источником.')
    files=[];total=0
    for folder in ('registry','comparison','objects'):
        base=root/folder
        if base.exists():
            for p in sorted(base.rglob('*')):
                if any(part.startswith('.') for part in p.relative_to(base).parts):continue
                require(not p.is_symlink(),'EXPERIMENT_MIGRATION_PATH','Ссылка в исходном реестре.')
                if p.is_file():
                    total+=p.stat().st_size;files.append(p)
                    require(total<=maximum_bytes and len(files)<=100000,
                            'EXPERIMENT_MIGRATION_BUDGET','Превышен бюджет переноса реестра.')
    require(shutil.disk_usage(destination.parent).free>=total+64*1024**2,
            'EXPERIMENT_MIGRATION_DISK','Недостаточно места для согласованной копии.')
    stage=Path(tempfile.mkdtemp(prefix='.experiment-incoming-',dir=destination.parent))
    try:
        inventory={}
        for n,p in enumerate(files):
            q=stage/p.relative_to(root);q.parent.mkdir(parents=True,exist_ok=True)
            before=file_hash(p);shutil.copyfile(p,q)
            require(file_hash(q)==before==file_hash(p),'EXPERIMENT_SOURCE_CHANGED','Изменился переносимый файл.')
            with q.open('rb') as stream:os.fsync(stream.fileno())
            inventory[q.relative_to(stage).as_posix()]=dict(bytes=q.stat().st_size,sha256=before)
            progress(stage='COPY',done=n+1,total=len(files))
        migration=sealed(dict(schema='compass.experiment-migration/1',source_root=str(root),
            source_token=reviewed['source_token'],preview_id=reviewed['id'],source_head=read_json(root/'HEAD.json'),
            comparison_head=read_json(root/'comparison/HEAD.json') if (root/'comparison/HEAD.json').exists() else None,
            copied_files=inventory,scientific_jobs_replayed=0,source_mutated=False))
        result=_publish(stage,reviewed['manager'],reviewed['comparison'],reviewed['identities'],
                        author=author,reason=reason,migration=migration,owner_root=destination,fault=fault)
        require(source_token(root)==reviewed['source_token'],'EXPERIMENT_STALE','Состав изменился при переносе.')
        require(preview(root,reviewed['proofs'])==reviewed,'EXPERIMENT_STALE','Доказательства изменились при переносе.')
        require(not destination.exists(),'EXPERIMENT_DESTINATION_EXISTS','Новый каталог уже существует.')
        with M.writer(root):
            require(source_token(root)==reviewed['source_token'],'EXPERIMENT_STALE','Исходная редакция изменилась перед публикацией.')
            for project in reviewed['manager']['projects'].values():
                if (Path(project['directory'])/'project.sqlite3').is_file():
                    require(I.project_revision(project['directory'])==project['source_revision'],'EXPERIMENT_STALE','Проект изменился перед публикацией.')
            os.rename(stage,destination);sync(destination.parent)
        return read(destination)
    finally:
        if stage.exists():shutil.rmtree(stage)


def reconcile(root, value, *, expected_commit, author, reason):
    def action(m,c,i):
        require(I.snapshot(m['projects'][value['canonical_project_id']]['directory'])==value['current_snapshot'],
                'EXPERIMENT_STALE','Рабочий проект изменился после проверки proof.')
        m['projects'][value['canonical_project_id']].update(source_revision=value['current_snapshot']['revision'],
            native_inventory_sha256=I.native_inventory(value['current_snapshot']),
            acquisition_inventory=I.acquisition_inventory(value['current_snapshot']))
        updated=I.install(i,m,value);i.clear();i.update(updated)
    return transaction(root,expected_commit,action,author=author,reason=reason)


def initialize(root, manager):
    from . import experiment_comparison as C
    comparison=dict(schema=C.REGISTRY,experiment_id=manager['experiment_id'],revision=0,
        design=C.design(),membership=sealed(dict(schema=C.MEMBERSHIP,projects={})),
        aliases={},bindings={},plans={},snapshots={},profiles={})
    return manager_view(_publish(root,manager,comparison,I.empty(),author='COMPASS',reason='Новый эксперимент'))


def replica_status(primary, replica):
    """Never chooses an authority by the larger revision number."""
    from . import experiment_manager as M
    a,b=M.read(primary),M.read(replica)
    require(a['experiment_id']==b['experiment_id'],'EXPERIMENT_FOREIGN_REPLICA','Реплика другого эксперимента.')
    if source_token(primary)==source_token(replica):return dict(state='SAME_COMMIT')
    if managed(primary) and managed(replica):
        left,right=read(primary),read(replica)
        # A staged/orphan commit may exist on disk without ever belonging to HEAD.
        seen=set();parent=left.get('parent_commit')
        while parent is not None:
            require(parent not in seen and len(seen)<100000,'EXPERIMENT_COMMIT','Повреждена история редакций.')
            seen.add(parent);ancestor=read(primary,parent)
            if ancestor['id']==right['id']:return dict(state='VERIFIED_ANCESTOR',ancestor=right['id'])
            parent=ancestor.get('parent_commit')
    return dict(state='RECONCILIATION_REQUIRED',primary_commit=source_token(primary),
                replica_commit=source_token(replica),automatic_merge=False)


def transfer_authority(root, reviewed):
    """Explicit adoption only; a copied UUID/root never grants another writer."""
    from .experiment_manager import writer
    verify_sealed(reviewed,'compass.experiment-authority-transfer/1')
    require(reviewed.get('registry_quiescent') is True and reviewed.get('job_closures_reviewed') is True
            and reviewed.get('pending_registry_effects')==[] and reviewed.get('owner_confirmed') is True
            and reviewed.get('author','').strip() and reviewed.get('reason','').strip(),
            'EXPERIMENT_AUTHORITY_HOLD','Подтвердите quiescence и отсутствие несверенных эффектов registry.')
    with writer(root):
        old=read(root)
        require(reviewed['expected_commit']==old['id'],'EXPERIMENT_STALE','Authority preview устарел.')
        receipt=Path(root)/'authority-release.json'
        if not receipt.is_file():receipt=Path(old['owner_root'])/'authority-release.json'
        require(receipt.is_file(),'EXPERIMENT_AUTHORITY_HOLD',
                'Нужна квитанция освобождения прежнего writer, привязанная к этой рабочей копии.')
        release=verify_sealed(read_json(receipt),'compass.experiment-authority-release/1')
        require(release['expected_commit']==old['id'] and release['authority_id']==old['authority_id']
                and release['authority_epoch']==old['authority_epoch']
                and release['destination_root']==str(Path(root).resolve()) and release['target_host']==host_identity(),
                'EXPERIMENT_AUTHORITY_HOLD','Квитанция authority относится к другому адресу, хосту или commit.')
        parent=deepcopy(old);parent.update(authority_epoch=old['authority_epoch']+1,
            owner_host=host_identity(),owner_root=str(Path(root).resolve()))
        m,c,i=deepcopy(old['manager']),deepcopy(old['comparison']),deepcopy(old['identities'])
        m['revision']+=1;c.update(revision=c['revision']+1,manager_revision=m['revision'])
        return _publish(root,m,sealed(c),i,parent=parent,author=reviewed['author'],reason=reviewed['reason'])


def release_authority(root,reviewed,*,destination_root,target_host):
    """Disable the old writer under its actual lock; bind a single destination."""
    from .experiment_manager import writer
    verify_sealed(reviewed,'compass.experiment-authority-transfer/1')
    require(reviewed.get('registry_quiescent') is True and reviewed.get('job_closures_reviewed') is True
            and reviewed.get('pending_registry_effects')==[] and reviewed.get('owner_confirmed') is True
            and reviewed.get('author','').strip() and reviewed.get('reason','').strip(),
            'EXPERIMENT_AUTHORITY_HOLD','Сначала сверить эффекты прежнего writer.')
    with writer(root):
        old=read(root)
        require(reviewed['expected_commit']==old['id'],'EXPERIMENT_STALE','Исходная редакция изменилась.')
        path=Path(root)/'authority-release.json'
        if path.is_file():
            prior=verify_sealed(read_json(path),'compass.experiment-authority-release/1')
            require(prior['expected_commit']==old['id'] and prior['destination_root']==str(Path(destination_root).resolve())
                    and prior['target_host']==target_host,'EXPERIMENT_AUTHORITY_HOLD','Право записи уже передано иначе.')
            return prior
        writable(old,root)
        value=sealed(dict(schema='compass.experiment-authority-release/1',expected_commit=old['id'],
            authority_id=old['authority_id'],authority_epoch=old['authority_epoch'],
            destination_root=str(Path(destination_root).resolve()),target_host=target_host,
            author=reviewed['author'],reason=reviewed['reason'],at=now()))
        durable_json(path,value);return value


def prepare_authority_transfer(root,reviewed):
    """Local source release only. Remote/offline sources need their own receipt."""
    old=read(root)
    if not (Path(root)/'authority-release.json').is_file() and old['owner_host']==host_identity():
        release_authority(old['owner_root'],reviewed,destination_root=root,target_host=host_identity())
    return transfer_authority(root,reviewed)
