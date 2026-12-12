"""Explicit experiment authority around unchanged G0/G1/U0 numerical kernels."""
import copy
from pathlib import Path
import numpy as np
from .core import TARGETS,MODEL_SHA256,atomic_json,file_hash
from .remote_contracts import digest,read_json,require
from . import experiment_manager as E

SCHEMA='compass.experiment-assembly/1'
COMMON_SCHEMA='compass.experiment-assembly/2'

def is_authority(value):return value.get('schema') in (SCHEMA,COMMON_SCHEMA)

def common_extent(value,target):
    return value['application_extent'] if value and value.get('schema')==COMMON_SCHEMA and target in value['profiles'] else None

def validate_profile(profile):
    from . import learning_z as Z,learning_z_archive as H
    if profile.get('schema')==Z.PROFILE:return Z.validate_profile(profile)
    if profile.get('schema')==H.PROFILE:return H.profile(profile)
    from .xy_volume_profiles import validate
    return validate(profile)


def from_selected_set(experiment,path,project_ids,*,targets=None,allow_transfer=False,legacy_extent=None):
    from .xy_volume_selection import read_set
    from .xy_volume_profiles import validate
    path=Path(path);v=E.read(experiment);profiles={};calibration=[]
    from . import learning_z as Z, learning_z_archive as H, learning_observed as O
    schema=read_json(path).get('schema')
    if schema in (Z.SET,H.SET):
        selected=Z.read_set(path) if schema==Z.SET else H.read_set(path)
        require(selected['experiment_id']==v['experiment_id'] and project_ids
                and len(set(project_ids))==len(project_ids) and set(project_ids)<=set(v['projects']),
                'LEARNING_ASSEMBLY_SCOPE','Чужой эксперимент или проекты сборки.')
        picked=[t for t in TARGETS if t in (selected['targets'] if targets is None else targets)]
        require(picked and set(picked)==set(selected['targets'] if targets is None else targets)
                and set(picked)<=set(selected['profiles']),'LEARNING_ASSEMBLY_SCOPE','В комплекте отсутствует нужный канал.')
        profiles={t:copy.deepcopy(selected['profiles'][t]) for t in picked}
        if schema==Z.SET:
            extent=selected['application_extent'];members=selected['members']
            rosters={t:p['calibration']['report']['binding']['roster'] for t,p in profiles.items()}
            Z.fresh_rosters(experiment,rosters)
        else:
            require(legacy_extent in O.EXTENTS,'XZ_LEGACY_EXTENT',
                    'Исторический общий Z не закреплял область применения. Просмотрите архив или явно выберите новую опору.')
            extent=legacy_extent
            members=next(iter(profiles.values()))['calibration']['report']['binding']['roster']['members']
            environment=next(iter(profiles.values()))['environment_kind']
            shown=Z.preview(experiment,targets=picked,project_ids=list(members),environment=environment,extent=extent)
            require(shown['ready'],'LEARNING_ASSEMBLY_STALE','Не совпали архивные TRAIN и текущие источники.')
            rosters=shown['rosters']
            from .xy_protocol import PROFILE as XY_PROFILE
            for t,p in profiles.items():
                b=p['calibration']['report']['binding'];r=b['roster'];new=rosters[t]
                fields={f['source_id']:f for f in new['fields']}
                require(set(fields)=={f['source_id'] for f in r['fields']},
                        'LEARNING_ASSEMBLY_STALE','Изменились исторические TRAIN.')
                for row in b['inputs']:
                    f=fields[row['source_id']];pv=row['provenance']
                    require(row['GT_sha256']==f['GT_sha256'] and row['grid']==f['core_grid']
                            and pv['model_input_sha256']==f['core_W_sha256']
                            and pv['preparation_sha256']==f['preparation_sha256']
                            and pv['inference_profile_sha256']==digest(XY_PROFILE)
                            and pv['model_runtime'].get('state')==('KNOWN' if environment=='REAL' else 'SYNTHETIC_ANALYTICAL'),
                            'LEARNING_ASSEMBLY_STALE','Неполное provenance исторического TRAIN.')
                require(not any(x.get('error') in ('XV_PARTIAL_SCORE','XV_GRAPH_BUDGET')
                    for m in p['calibration']['report']['methods'].values() for a in m['results'] for x in a['observations']),
                    'XZ_ARCHIVE_INCOMPLETE','Исторический отчёт содержит незавершённые вычисления. Нужен новый выбор.')
        environment=next(iter(profiles.values()))['environment_kind']
        require(all(not v['projects'][pid]['archived'] and v['projects'][pid]['environment']==environment for pid in project_ids),
                'LEARNING_ASSEMBLY_ENVIRONMENT','Чужая среда или архивный проект.')
        outside=sorted(pid for pid in project_ids if E.canonical(v,pid) not in members)
        require(not outside or allow_transfer,'XZ_TRANSFER_REQUIRED',
                'Для новых n нужен явный перенос с независимым CHECK или новый общий TRAIN-подбор.')
        calibration=[dict(id=f['source_id'],native_identity=f['native_identity'],target=t)
                     for t,r in rosters.items() for f in r['fields']]
        value=dict(schema=COMMON_SCHEMA,experiment_id=v['experiment_id'],allowed_project_ids=sorted(project_ids),
            profiles=profiles,calibration_sources=calibration,calibration_rosters=rosters,
            base_root_sha256=MODEL_SHA256,selection_sha256=file_hash(path),selection_schema=schema,
            calibration_base_sha256={t:p['calibration']['report']['binding'].get('base_sha256') or p['calibration']['report']['binding']['inputs'][0]['provenance']['weights_sha256'] for t,p in profiles.items()},
            application_extent=extent,transferred_project_ids=outside,CHECK_selection=False,scientific_qualification=False)
        return validate_authority(value)
    selected=read_set(path)
    require(set(project_ids)<=set(v['projects']) and project_ids,'LEARNING_ASSEMBLY_SCOPE','Выберите проекты эксперимента.')
    targets=set(selected['selected']) if targets is None else set(targets)
    require(targets and targets<=set(selected['selected']),'LEARNING_ASSEMBLY_SCOPE','В комплекте отсутствует нужный канал.')
    for target,row in selected['selected'].items():
        if target not in targets:continue
        profile=validate(read_json(path.parent/row['profile_file']));profiles[target]=copy.deepcopy(profile)
        c=profile['calibration']
        if profile['environment_kind']=='REAL':
            require(c['project_id'] in v['projects'],'LEARNING_ASSEMBLY_CALIBRATION','Подключите проект исходной TRAIN-калибровки.')
            rows=[s for s in E.latest_sources(v) if s['project_id']==c['project_id'] and s['role']=='TRAIN' and s['target']==target and s['scene_id'] in c['sources']]
            require(len(rows)==2,'LEARNING_ASSEMBLY_CALIBRATION','Не найдены обе исходные TRAIN-редакции профиля.')
            from .learning_data import arrays,require_volume_reference
            from .xy_volume_input import grid,image_hash
            for source in rows:
                require_volume_reference(source);image,_,_=arrays(experiment,source)
                binding=next(b for b in c['source_bindings'] if b['scene_id']==source['scene_id'])
                require(binding['GT_snapshot_sha256']==source['provenance']['GT_sha256']
                        and binding['provenance']['preparation_sha256']==source['provenance']['preparation_sha256']
                        and binding['provenance']['model_input_sha256']==image_hash(image)
                        and binding['grid']==grid(list(image.shape),source['geometry']['source_z'],source['geometry']['spacing_zyx_um']),
                        'LEARNING_ASSEMBLY_STALE','Текущие W/GT/геометрия отличаются от TRAIN-подбора сборки.')
            calibration += [dict(id=s['id'],native_identity=s['native_identity'],target=target) for s in rows]
    value=dict(schema=SCHEMA,experiment_id=v['experiment_id'],allowed_project_ids=sorted(project_ids),profiles=profiles,
               calibration_sources=calibration,base_root_sha256=MODEL_SHA256,selection_sha256=file_hash(path),
               CHECK_selection=False,scientific_qualification=False)
    validate_authority(value)
    return value


def synthetic(experiment_id,project_ids,targets,spacing):
    from .xy_volume_profiles import profile
    return dict(schema=SCHEMA,experiment_id=experiment_id,allowed_project_ids=sorted(project_ids),
                profiles={t:profile('G0',spacing,environment='SYNTHETIC') for t in targets},calibration_sources=[],base_root_sha256=MODEL_SHA256,
                selection_sha256=None,CHECK_selection=False,scientific_qualification=False,scope='SYN_BASELINE_G0_NOT_TRAIN_OPTIMUM')


def validate_authority(value):
    from . import learning_z as Z, learning_z_archive as H, learning_observed as O
    require(is_authority(value) and value['experiment_id'] and value['allowed_project_ids']
            and len(set(value['allowed_project_ids']))==len(value['allowed_project_ids'])
            and value['profiles'] and value['base_root_sha256']==MODEL_SHA256
            and value['CHECK_selection'] is False and value['scientific_qualification'] is False,
            'LEARNING_ASSEMBLY_AUTHORITY','Неверный комплект сборки эксперимента.')
    for target,profile in value['profiles'].items():
        require(target in TARGETS,'LEARNING_ASSEMBLY_TARGET','Чужой канал сборки.');validate_profile(profile)
    if value['schema']==COMMON_SCHEMA:
        require(value['application_extent'] in O.EXTENTS and value['selection_schema'] in (Z.SET,H.SET)
                and set(value['profiles'])==set(value['calibration_rosters'])
                and set(value['transferred_project_ids'])<=set(value['allowed_project_ids']),
                'LEARNING_ASSEMBLY_AUTHORITY','Неверная область общего Z.')
        expected=[];common=None;actual_base={}
        for t,profile in value['profiles'].items():
            r=Z.validate_roster(value['calibration_rosters'][t])
            require(r['target']==t and r['experiment_id']==value['experiment_id']
                    and r['application_extent']==value['application_extent']
                    and profile['environment_kind']==r['environment']
                    and profile['calibration']['target']==t and profile['calibration']['spacing_zyx_um']==r['spacing_zyx_um'],
                    'LEARNING_ASSEMBLY_AUTHORITY','Чужой поканальный профиль.')
            if value['selection_schema']==Z.SET:
                require(profile['schema']==Z.PROFILE and profile['calibration']['report']['binding']['roster']==r,
                        'LEARNING_ASSEMBLY_AUTHORITY','Подменён общий TRAIN.')
            else:
                require(profile['schema']==H.PROFILE and
                        {f['source_id'] for f in profile['calibration']['report']['binding']['roster']['fields']}=={f['source_id'] for f in r['fields']},
                        'LEARNING_ASSEMBLY_AUTHORITY','Подменён архивный TRAIN.')
            scope=[r['members'],r['environment'],[(f['observation_id'],f['scene_id']) for f in r['fields']]]
            if common is None:common=scope
            require(scope==common,'LEARNING_ASSEMBLY_AUTHORITY','Разные области каналов.')
            b=profile['calibration']['report']['binding']
            sha=b.get('base_sha256') or b['inputs'][0]['provenance']['weights_sha256']
            actual_base[t]=sha
            expected.extend(dict(id=f['source_id'],native_identity=f['native_identity'],target=t) for f in r['fields'])
        require(value['calibration_base_sha256']==actual_base,'XZ_BASE','Чужие исходные веса калибровки.')
        from .remote_contracts import sha256
        sha256(value['selection_sha256'])
        require(value['calibration_sources']==expected,'LEARNING_ASSEMBLY_AUTHORITY','Подменены идентификаторы TRAIN.')
    return value


def freshness(experiment,value):
    validate_authority(value);v=E.read(experiment);require(v['experiment_id']==value['experiment_id'],'LEARNING_ASSEMBLY_SCOPE','Другой эксперимент.')
    if value['schema']==COMMON_SCHEMA:
        from .learning_z import fresh_rosters
        fresh_rosters(experiment,value['calibration_rosters'])
        r=next(iter(value['calibration_rosters'].values()));members=r['members']
        require(all(pid in v['projects'] and not v['projects'][pid]['archived']
                    and v['projects'][pid]['environment']==r['environment'] for pid in value['allowed_project_ids']),
                'LEARNING_ASSEMBLY_SCOPE','Комплект не разрешён для этого проекта/канала/маршрута.')
        require(sorted(pid for pid in value['allowed_project_ids'] if E.canonical(v,pid) not in members)==value['transferred_project_ids'],
                'XZ_TRANSFER_REQUIRED','Изменился состав переноса профиля.')
        return True
    latest={(s['native_identity'],s['target']):s['id'] for s in E.latest_sources(v) if s['role']=='TRAIN'}
    for row in value['calibration_sources']:
        require(latest.get((row['native_identity'],row['target']))==row['id'],'LEARNING_ASSEMBLY_STALE','Изменилась TRAIN-калибровка сборки. Требуется новый выбор.')
    return True


def assemble(labels,image,support,source,authority,folder,*,python=None,boundary=lambda:None,progress=lambda **kw:None):
    """No GT path. Uses exactly one frozen method; profile/1 donor is unchanged."""
    from .xy_volume_input import grid,image_hash
    from . import xy_volume_graph as G,xy_volume_runtime as R,learning_observed as O,learning_z_archive as H
    validate_authority(authority)
    require(source['project_id'] in authority['allowed_project_ids'] and source['target'] in authority['profiles']
            and source.get('route','XY')=='XY','LEARNING_ASSEMBLY_SCOPE','Комплект не разрешён для этого проекта/канала/маршрута.')
    profile=validate_profile(authority['profiles'][source['target']]);require(profile['environment_kind']==source['environment'],
                'LEARNING_ASSEMBLY_ENVIRONMENT','SYN и REAL сборка раздельны.')
    extent=common_extent(authority,source['target']);spacing=source['geometry']['spacing_zyx_um']
    require(extent is not None or profile.get('schema')!=H.PROFILE,'XZ_LEGACY_EXTENT','Нужна явная опора исторического общего Z.')
    if profile['environment_kind']=='REAL' or extent:
        require(profile['calibration']['target']==source['target'] and profile['calibration']['spacing_zyx_um']==spacing,
                'LEARNING_ASSEMBLY_GRID','Физическая геометрия отличается от замороженного профиля.')
    require(labels.dtype==np.uint32 and labels.shape==image.shape and support.shape==labels.shape and labels.size<=128*1024**2,
            'LEARNING_ASSEMBLY_GRID','Неверный acquired XY input или превышен бюджет.')
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    g=O.grid_for(source,extent) if extent else grid(list(labels.shape),source['geometry']['source_z'],spacing)
    facts=R.runtime(profile['method'],python);binding=dict(source_id=source['id'],authority_sha256=digest(authority),
              input_sha256=__import__('hashlib').sha256(labels.tobytes()).hexdigest(),runtime_sha256=digest(facts))
    if extent:
        require(list(labels.shape)==g['shape_zyx'] and image.dtype==np.float32 and np.isfinite(image).all()
                and support.dtype.kind in 'bu' and np.all(support==1),
                'LEARNING_ASSEMBLY_GRID','Не совпадает наблюдаемая опора нового общего Z.')
        binding.update(extent=extent,target=source['target'],grid=g,W_sha256=image_hash(image),support_sha256=image_hash(support),
            source_data_sha256=source['data']['sha256'],profile_sha256=digest(profile))
    if profile['environment_kind']=='REAL' or extent:require(facts==profile['calibration']['binding']['runtime'],
                'LEARNING_ASSEMBLY_RUNTIME','Среда отличается от замороженного TRAIN-подбора сборки.')
    if (folder/'binding.json').exists():require(read_json(folder/'binding.json')==binding,'LEARNING_ASSEMBLY_CHANGED','Изменился ввод/метод/runtime.')
    else:atomic_json(folder/'binding.json',binding)
    if extent and (folder/'assembly-commit.json').is_file():
        return read_common_assembly(folder,binding,authority,labels)
    boundary();nodes,index=G.components(labels,g)
    require(len(nodes)<=100000,'LEARNING_ASSEMBLY_BUDGET','Слишком много узлов для этого CPU профиля.')
    edges=G.candidates(nodes,index,profile['parameters'],boundary) if profile['method']!='U0' else []
    if profile['method']=='U0':
        from .xy_volume_useg import execute
        result,sidecar=execute(labels,profile,folder/'sidecar',python,boundary,progress)
        diagnostics=R.delta_map(nodes,index,result);diagnostics['execution']=sidecar;state='COMPLETE'
    else:
        def cache(i,value):
            path=folder/'pieces'/(str(i)+'.json');commit=path.with_suffix('.commit')
            if value is None:
                if not commit.exists():return None
                require(read_json(commit)==dict(binding=binding,sha256=file_hash(path)),'LEARNING_ASSEMBLY_CHANGED','Изменён сохранённый solver certificate.');return read_json(path)
            atomic_json(path,value);atomic_json(commit,dict(binding=binding,sha256=file_hash(path)))
        solution=G.global_links(nodes,edges,profile['parameters'],boundary,progress,cache) if profile['method']=='G1' else G.pairwise(nodes,edges,profile['parameters'],boundary)
        result,mapping=G.assign(nodes,index,edges,solution);state=solution['state']
        diagnostics=dict(solution=solution,local_global_map=mapping,foreground_removed=0,foreground_added=0)
    atomic_json(folder/'authority.json',authority);atomic_json(folder/'diagnostics.json',diagnostics);atomic_json(folder/'runtime.json',facts)
    objects=R.objects(result,g);atomic_json(folder/'objects.json',objects)
    receipt=dict(method=profile['method'],state=state,authority_sha256=digest(authority),runtime=facts,
        object_count_core=sum(not r['halo_only'] for r in objects),objects=objects,diagnostics=diagnostics,scientific_qualification=False)
    if extent:
        from .full_route_data import save_npz
        require(result.dtype==np.uint32 and result.shape==labels.shape
                and (np.array_equal(result>0,labels>0) if profile['method'] in ('G0','G1') else not np.any((result>0)&(labels==0))),
                'LEARNING_ASSEMBLY_GRID','Сборка изменила недопустимую часть foreground.')
        receipt.update(extent=extent,grid=g)
        save_npz(folder/'labels-context.npz',dict(labels=result))
        if state=='COMPLETE':
            from .analysis_contracts import sealed
            names=('binding.json','authority.json','runtime.json','diagnostics.json','objects.json','labels-context.npz')
            atomic_json(folder/'assembly-commit.json',sealed(dict(schema='compass.common-xy-assembly-unit/1',
                binding=binding,receipt=receipt,files={n:file_hash(folder/n) for n in names})))
            return read_common_assembly(folder,binding,authority,labels)
        return result[g['core_indices']],receipt
    return result,receipt


def read_common_assembly(folder,binding,authority,input_labels=None):
    from .analysis_contracts import verify_sealed
    from .xy_volume_runtime import checked,objects
    from .xy_volume_input import image_hash
    folder=Path(folder);v=verify_sealed(read_json(folder/'assembly-commit.json'),'compass.common-xy-assembly-unit/1')
    names={'binding.json','authority.json','runtime.json','diagnostics.json','objects.json','labels-context.npz'}
    require(set(v['files'])==names and v['binding']==binding and read_json(folder/'binding.json')==binding
            and read_json(folder/'authority.json')==authority and digest(authority)==binding['authority_sha256'],
            'LEARNING_ASSEMBLY_CHANGED','Чужой commit общей сборки.')
    for n,h in v['files'].items():checked(folder,n,h)
    r=v['receipt'];g=binding['grid'];profile=authority['profiles'][binding['target']]
    require(binding['profile_sha256']==digest(profile) and r['method']==profile['method']
            and r['runtime']==profile['calibration']['binding']['runtime'],
            'LEARNING_ASSEMBLY_CHANGED','Чужой профиль или runtime.')
    with np.load(folder/'labels-context.npz',allow_pickle=False) as a:
        full=a['labels']
    require(full.dtype==np.uint32 and list(full.shape)==g['shape_zyx'] and r['grid']==g
        and r['extent']==binding['extent'] and r['state']=='COMPLETE'
        and objects(full,g)==r['objects']==read_json(folder/'objects.json')
        and sum(not o['halo_only'] for o in r['objects'])==r['object_count_core']
        and r['runtime']==read_json(folder/'runtime.json') and digest(r['runtime'])==binding['runtime_sha256']
        and r['diagnostics']==read_json(folder/'diagnostics.json'),
        'LEARNING_ASSEMBLY_CHANGED','Не воспроизводится сохранённый общий объём.')
    if input_labels is not None:
        require(full.shape==input_labels.shape
                and __import__('hashlib').sha256(input_labels.tobytes()).hexdigest()==binding['input_sha256']
                and (np.array_equal(full>0,input_labels>0) if r['method'] in ('G0','G1') else not np.any((full>0)&(input_labels==0))),
                'LEARNING_ASSEMBLY_CHANGED','Изменён foreground.')
    return full[g['core_indices']],r


def restrict(value, project_ids, targets):
    """A narrowed use of an already authorized common set; never a transfer."""
    validate_authority(value)
    require(project_ids and targets and set(project_ids)<=set(value['allowed_project_ids'])
            and set(targets)<=set(value['profiles']),'LEARNING_ASSEMBLY_SCOPE',
            'Комплект не разрешён для этого проекта/канала/маршрута.')
    result=copy.deepcopy(value)
    result['allowed_project_ids']=sorted(set(project_ids))
    result['profiles']={t:value['profiles'][t] for t in TARGETS if t in targets}
    result['calibration_sources']=[x for x in value['calibration_sources'] if x['target'] in targets]
    if value['schema']==COMMON_SCHEMA:
        for key in ('calibration_rosters','calibration_base_sha256'):
            result[key]={t:value[key][t] for t in TARGETS if t in targets}
        result['transferred_project_ids']=sorted(set(project_ids)&set(value['transferred_project_ids']))
    return validate_authority(result)


def combine(parts):
    """Compose only channels of the very same common calibration generation."""
    require(parts and len({a['schema'] for a in parts})==1,'LEARNING_ASSEMBLY_SCOPE','Несовместимые редакции Z.')
    if parts[0]['schema']!=COMMON_SCHEMA:
        result=dict(copy.deepcopy(parts[0]),profiles={},calibration_sources=[],selection_sha256=None,scope='CATALOG_CHANNELS')
        for part in parts:
            result['profiles'].update(part['profiles']);result['calibration_sources'].extend(part['calibration_sources'])
        return validate_authority(result)
    for a in parts:validate_authority(a)
    fixed=('experiment_id','allowed_project_ids','selection_sha256','selection_schema','application_extent','transferred_project_ids')
    require(all(all(a[k]==parts[0][k] for k in fixed) for a in parts),'LEARNING_ASSEMBLY_SCOPE',
            'Поканальные выпуски не принадлежат одному общему Z.')
    result=copy.deepcopy(parts[0])
    for key in ('profiles','calibration_rosters','calibration_base_sha256'):
        values={t:r for a in parts for t,r in a[key].items()}
        require(sum(len(a[key]) for a in parts)==len(values),'LEARNING_ASSEMBLY_SCOPE','Повторный канал.')
        result[key]={t:values[t] for t in TARGETS if t in values}
    result['calibration_sources']=[r for t in TARGETS for a in parts for r in a['calibration_sources'] if r['target']==t]
    return validate_authority(result)
