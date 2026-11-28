"""Immutable ABC input barrier. Original CZI, imported W and GT stay read-only."""
import copy,json,shutil,sqlite3,zlib
from pathlib import Path
import numpy as np
from .core import TARGETS,MODEL_SHA256,RouteError,atomic_json,file_hash,identity,check_cancel
from .remote_contracts import read_json,digest,require,relative
from .comparison_contracts import ARMS,BIAS,expand

def _drafts(context):
    dbpath=Path(context['directory'])/'project.sqlite3'
    if not dbpath.is_file():return
    records=context['snapshot']['records'];expected={k:v for r in records if r['kind']=='owner_data_bundle' for k,v in r['value'].get('imported_annotation_signatures',{}).items()}
    task_ids={k for r in records if r['kind']=='owner_data_bundle' for k in r['value'].get('annotation_task_ids',[])}
    require(task_ids<=set(expected),'ABC_DRAFT_UNKNOWN','Обновите подписи импорта аннотаций перед подготовкой A/B/C.')
    with sqlite3.connect(dbpath.resolve().as_uri()+'?mode=ro',uri=True) as db:
        sample=next((r['value'] for r in records if r['kind']=='sample' and r['id']=='current'),None);row=db.execute("SELECT value FROM records WHERE kind='sample' AND id='current'").fetchone()
        require(row is not None and json.loads(row[0])==sample,'ABC_SELECTION_CHANGED','Выборка изменилась во время подготовки A/B/C.')
        for key,sig in expected.items():
            row=db.execute('SELECT state FROM annotation_states WHERE id=?',(key,)).fetchone()
            v=json.loads(zlib.decompress(row[0])) if row else None
            require(v is not None and identity({k:v[k] for k in ('labels','support','review','lineage_hash')})==sig,'ABC_DRAFT_CHANGED','Аннотации изменены после импорта; выберите актуальную замороженную версию GT.',task=key)

def _raw(snapshot,scene,root,native_root,budget,source_z=None):
    from .czi import assert_source,import_czi,read_scene
    records={(r['kind'],r['id']):r['value'] for r in snapshot['records']};record=records.get(('file',scene['file_id']))
    actual=None
    if record:
        try:assert_source(record);actual=scene
        except (OSError,RouteError):
            if not native_root:raise
    if actual is None:
        require(native_root,'ABC_RAW_SOURCE_UNAVAILABLE','Укажите папку исходных CZI для варианта A и raw-измерений.')
        candidates=list(Path(native_root).rglob(scene['file_name']))
        require(len(candidates)==1,'ABC_RAW_SOURCE_UNAVAILABLE','Исходный CZI не найден однозначно.',file=scene['file_name'])
        imported=import_czi(candidates[0],cancel=budget);record=imported['file']
        choices=[s for s in imported['scenes'] if s['selectors']==scene['selectors']]
        require(len(choices)==1,'ABC_RAW_SOURCE_UNAVAILABLE','Не совпали scene selectors исходного CZI.');actual=choices[0]
        require(actual.get('channel_map')==scene.get('channel_map') and actual.get('shape_yx')==scene.get('shape_yx') and actual.get('spacing_xyz_um')==scene.get('spacing_xyz_um'),'ABC_RAW_SOURCE_MAPPING','Не совпали native каналы или геометрия исходного CZI.')
    require(record['content_sha256']==scene['source_sha256'],'ABC_RAW_SOURCE_CHANGED','CZI не совпадает с источником обработанного стека.')
    if source_z is not None:
        require(set(source_z)<=set(actual['source_z']),'ABC_RAW_GRID','Исходный CZI не содержит нужные acquired Z.')
        actual=dict(actual,source_z=source_z)
    arrays=read_scene(record,actual,cancel=budget,maximum_bytes=512*1024**2)
    return arrays,actual

def _owner_sources(context):
    records={(r['kind'],r['id']):r['value'] for r in context['snapshot']['records']};sources={}
    from .real_data import bundle
    for (kind,_),r in records.items():
        if kind!='owner_data_bundle':continue
        base=Path(context['directory'])/relative(r['path']);value=bundle(base/'bundle.json',verify=False)
        for s in value['sources']:sources[s['scene_key']]=(base,s)
    return sources

def _suitability(records,scene,target):
    """Carry frozen scalar evidence only; never recalculate or select a profile."""
    rating=records.get(('rating','current')) or {}
    rows=[r for r in rating.get('rows',[]) if r.get('scene_key')==scene and r.get('target')==target]
    values=[]
    for row in rows:
        value={key:copy.deepcopy(row.get(key)) for key in ('profile_id','Q3','H3','strict_H3','stale','admission')}
        value['coverage']={name:copy.deepcopy((row.get(name) or {}).get('distribution',{})) for name in ('full','window')}
        values.append(value)
    return dict(state='STALE_FROZEN_METADATA' if rating.get('stale') or any(r.get('stale') for r in rows) else 'FROZEN_METADATA' if rows else 'UNAVAILABLE',
                reason=None if rows else 'NO_FROZEN_SUITABILITY_FOR_SOURCE_TARGET',rows=values,
                rating_sha256=digest(rating) if rating else None,recomputed=False,used_for_CHECK_selection=False)

def build(context,models_path,base_checkpoint,destination,*,scope='CHECK',native_root=None,wall_seconds=7200,progress=None,cancel=None):
    from .application_bundle import model_set,Budget,_prepare
    from .comparison_profiles import resolve
    from .geometry import area_resample
    from .full_route_data import save_npz
    from .prepared import validate_binding
    snapshot=context['snapshot'];project_id=snapshot['project_id'];root=Path(destination).resolve();directory=Path(context['directory']).resolve()
    require(scope in ('CHECK','PROJECT') and not root.is_relative_to(directory) and not directory.is_relative_to(root),'ABC_OUTPUT_SCOPE','Пакет сохраняется отдельно от исходного проекта.')
    _drafts(context)
    models=model_set(models_path,project_id);profiles,training_profile=resolve(models_path,context)
    require(file_hash(Path(base_checkpoint))==MODEL_SHA256,'ABC_BASE_MODEL','Нужны точные исходные веса cpsam_v2.')
    train=context.get('training_manifest')
    expected_train=models[next(iter(models))]['card'].get('input_manifest_sha256')
    if expected_train:require(train and file_hash(Path(train))==expected_train,'ABC_TRAIN_CHANGED','Модели относятся к другой версии TRAIN либо отсутствует исходный TRAIN manifest.')
    _drafts(context);budget=Budget(wall_seconds,cancel);records={(r['kind'],r['id']):r['value'] for r in snapshot['records']}
    sample=records.get(('sample','current'),{});require(sample.get('frozen') and not sample.get('stale'),'ABC_SELECTION','Нужна frozen выборка проекта.')
    automation=training_profile.get('automation')
    if automation:
        selected={(s['scene_key'],s['role']) for s in sample['selected'] if s['role'] in ('TRAIN','TRAIN_DEVELOPMENT')};bound=automation['project_binding']
        require(sample.get('freeze_id')==bound['sample_id'] and selected=={(s['scene_key'],s['role']) for s in bound['TRAIN']},'ABC_TRAIN_CHANGED','Выборка отличается от исходного адаптивного обучения.')
    roles={s['scene_key']:s['role'] for s in sample['selected']};owner=_owner_sources(context)
    scenes=sorted([r['value'] for r in snapshot['records'] if r['kind']=='scene' and (scope=='PROJECT' or roles.get(r['id']) in ('CHECK','CHECK_DEVELOPMENT'))],key=lambda r:r['id'])
    require(scenes and (scope!='CHECK' or len(scenes)==4),'ABC_CHECK_ROSTER','Нужны четыре CHECK или полный состав проекта.')
    root.mkdir(parents=True,exist_ok=True);files={}
    def add(path,name,*,generated=False):
        path=Path(path);h=file_hash(path,budget);p=root/'objects'/h;p.parent.mkdir(exist_ok=True)
        if not p.exists():
            temp=p.with_suffix('.copy')
            if generated:path.replace(temp)
            else:shutil.copyfile(path,temp)
            require(file_hash(temp,budget)==h,'ABC_INPUT_CHANGED','Вход изменился при копировании.');temp.replace(p)
        require(file_hash(p,budget)==h,'ABC_INPUT_CHANGED','Повреждён immutable объект.')
        if generated:path.unlink(missing_ok=True)
        files[name]=dict(file=str(p.relative_to(root)),sha256=h,size_bytes=p.stat().st_size);return dict(file=name,sha256=h)
    def array(name,**arrays):
        p=root/'staging'/name;p.parent.mkdir(exist_ok=True);save_npz(p,arrays);return add(p,name,generated=True)
    base_weight=add(base_checkpoint,'models/base.pt');base_cards={};c_models={}
    for target,m in models.items():
        p=root/'staging'/(target+'-base.json');atomic_json(p,dict(schema='compass.base-model/1',model_kind='BASE_PRETRAINED',target=target,sha256=MODEL_SHA256));base_cards[target]=add(p,'models/'+target+'-base.json')
        c_models[target]=dict(checkpoint=add(m['checkpoint'],'models/'+target+'.pt'),card=add(m['manifest'],'models/'+target+'.json'))
        if m.get('evidence'):
            p=root/'staging'/(target+'-evidence.json');atomic_json(p,m['evidence']);c_models[target]['evidence']=add(p,'models/'+target+'-evidence.json')
    plan=dict(schema='compass.comparison-plan/1',project_id=project_id,scope=scope,scene_ids=[s['id'] for s in scenes],roles=roles,profile_set_sha256=digest(profiles),
        model_hashes={t:m['card']['sha256'] for t,m in models.items()},base_checkpoint_sha256=MODEL_SHA256,GT_bias=BIAS,CHECK_tuning=False,biological_n=snapshot['biological_n'])
    from .remote_inputs import input_snapshot_hash
    plan['input_snapshot_sha256']=input_snapshot_hash(snapshot)
    plan['validation_profile_sha256']=digest(training_profile);plan['source_roster_scope']='ALL_REGISTERED_PROJECT_SCENES' if scope=='PROJECT' else 'FOUR_FROZEN_CHECK_SCENES'
    units=[];references={};suitability={}
    for index,scene in enumerate(scenes):
        check_cancel(budget);sid=scene['id'];raw=actual=None;raw_error=None
        processed={};grid=None;prep_identity=None;reason=[];source=None;source_root=None
        try:
            if sid in owner:
                import tifffile
                from .real_data import checked
                source_root,source=owner[sid];external=read_json(checked(source_root,source['preparation_manifest']));item=external['source_item'];observed=item['observed_source_z_0based']
                core=source['targets'][TARGETS[0]]['task']['source_Z'];context_z=[z for z in observed if core[0]-2<=z<=core[-1]+2]
                stacks=tifffile.imread(checked(source_root,source['context_W']))
                require(stacks.dtype==np.float32 and stacks.shape==(3,len(observed),512,512),'ABC_W_LAYOUT','Неверный observed W.')
                processed={t:stacks[ci,[observed.index(z) for z in context_z]] for ci,t in enumerate(TARGETS)}
                pitch=source['targets'][TARGETS[0]]['task']['spacing_zyx_um'];prep_identity=dict(kind='OWNER_IMPORTED_WORKING',external_identity=external['identity'],source_manifest_sha256=source['preparation_manifest']['sha256'],source_file_sha256=scene['source_sha256'])
            else:
                window=records.get(('window',sid));prepared=records.get(('prepared',sid));require(window and not window.get('stale'),'ABC_WINDOW','Нет общего frozen Z-окна.')
                if prepared and not prepared.get('stale'):
                    path=directory/prepared['artifact']['path'];require(file_hash(path)==prepared['artifact']['sha256'],'ABC_W_CHANGED','Изменился W.');manifest=prepared['manifest']
                else:
                    require(context.get('author_backends'),'ABC_W_UNAVAILABLE','Нет готового W или настроенной P05-подготовки для этой сцены.')
                    path,manifest=_prepare(snapshot,directory,scene,window,root/'upstream'/sid,context.get('author_backends'),512*1024**2,budget,progress)
                observed,core=validate_binding(manifest,scene,strict=True);context_z=[z for z in observed if core[0]-2<=z<=core[-1]+2]
                with np.load(path,allow_pickle=False) as f:processed={t:f['W_'+t][[observed.index(z) for z in context_z]] for t in TARGETS}
                pitch=[manifest['spacing_z_um'],*manifest['geometry']['target_spacing_yx_um']];prep_identity=dict(kind=manifest.get('method'),source_manifest_sha256=digest(manifest),source_file_sha256=scene['source_sha256'])
            grid=dict(axes='ZYX',context_source_z=context_z,core_source_z=core,master_source_z=scene['source_z'],spacing_zyx_um=pitch,shape_yx=[512,512],origin_xyz_um=scene.get('origin_xyz_um',[0.,0.,0.]),coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',coordinate_frame='SCENE_LOCAL')
        except Exception as e:check_cancel(budget);reason.append(getattr(e,'code',type(e).__name__))
        if grid is not None:
            try:raw,actual=_raw(snapshot,scene,root,native_root,budget,grid['context_source_z'])
            except Exception as e:check_cancel(budget);raw_error=getattr(e,'code',type(e).__name__)
        for target in TARGETS:
            suitability[sid+':'+target]=_suitability(records,sid,target)
            gt=None
            if roles.get(sid) in ('CHECK','CHECK_DEVELOPMENT'):
                try:
                    from .real_data import masks,verify_releases
                    require(source is not None,'ABC_GT_UNAVAILABLE','Нет imported CHECK release.')
                    labels,support,review,current=masks(source_root,source,target);releases=verify_releases(source_root,source,target,labels,support,review,current)
                    require(len(review)==len(core) and review.all() and np.all(support==1) and releases,'ABC_GT_NOT_FROZEN','Нужна полная current CHECK GT release без unknown.')
                    gt=dict(array(sid+'-'+target+'-GT.npz',truth=labels,support=support),reference_releases=releases,snapshot_sha256=source['targets'][target]['snapshot']['sha256'],bias=BIAS)
                except Exception as e:
                    check_cancel(budget);gt=dict(unavailable=getattr(e,'code',type(e).__name__))
                references[sid+':'+target]=gt
            raw_d=None;native=None;wa=None
            if raw is not None and grid is not None:
                indices=[actual['source_z'].index(z) for z in grid['context_source_z']];original=raw[target][indices];sx,sy,dz=actual['spacing_xyz_um']
                native=dict(source_z=grid['context_source_z'],spacing_zyx_um=[dz,sy,sx],origin_xyz_um=grid['origin_xyz_um'],unit='ADU',source_sha256=scene['source_sha256'],role='NATIVE_RAW',source_kind='ORIGINAL_CZI',axes='ZYX',coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',transform='VERIFIED_AXIS_ALIGNED_PHYSICAL_FOOTPRINTS',source_identity=scene['source_sha256'])
                if np.allclose([dz,sy*original.shape[1]/512,sx*original.shape[2]/512],grid['spacing_zyx_um'],rtol=1e-9,atol=1e-12):
                    raw_d=dict(array(sid+'-'+target+'-native.npz',raw=original,support=np.ones(original.shape,np.uint8)),native=native)
                    wa=array(sid+'-'+target+'-A.npz',W=area_resample(original).astype(np.float32),support=np.ones(processed[target].shape,np.uint8))
                else:raw_error='ABC_RAW_GRID'
            wb=array(sid+'-'+target+'-W.npz',W=processed[target],support=np.ones(processed[target].shape,np.uint8)) if target in processed and not reason else None
            for arm in ARMS:
                blockers=list(reason);image=wa if arm==ARMS[0] else wb
                if scope=='CHECK' and not (gt or {}).get('file'):blockers.append((gt or {}).get('unavailable','ABC_GT_NOT_FROZEN'))
                if image is None:blockers.append(raw_error or 'ABC_IMAGE_UNAVAILABLE' if arm==ARMS[0] else 'ABC_W_UNAVAILABLE')
                c=c_models[target] if arm==ARMS[2] else dict(checkpoint=base_weight,card=base_cards[target]);profile=profiles['targets'][target]
                a=dict(scene_id=sid,target=target,role=roles.get(sid,'OTHER_PROJECT_SCENE'),blockers=sorted(set(blockers)),checkpoint_file=c['checkpoint']['file'],checkpoint_sha256=c['checkpoint']['sha256'],model_manifest_file=c['card']['file'],model_manifest_sha256=c['card']['sha256'],profile=profile,profile_sha256=digest(profile))
                if grid is not None and image:
                    p=root/'staging'/(sid+'-'+target+'-'+arm+'-prep.json');atomic_json(p,dict(schema='compass.comparison-preparation/1',scene_id=sid,target=target,image_sha256=image['sha256'],source_sha256=scene['source_sha256'],source_selectors=scene.get('selectors',{}),channel_map=scene.get('channel_map'),arm_id=arm,working_lineage=prep_identity if arm!=ARMS[0] else dict(kind='NO_ADDITIONAL_SIGNAL_OPERATORS_ONE_AREA_XY512'),grid=grid))
                    pd=add(p,'preparation/'+p.name);a.update(W_file=image['file'],W_sha256=image['sha256'],grid=grid,preparation_manifest_file=pd['file'],preparation_sha256=pd['sha256'])
                if c.get('evidence'):a.update(model_evidence_file=c['evidence']['file'],model_evidence_sha256=c['evidence']['sha256'])
                units.append(dict(application=a,comparison=dict(schema='compass.comparison-unit/1',plan_sha256='',project_id=project_id,scope=scope,arm_id=arm,model_role='FINETUNED' if arm==ARMS[2] else 'BASE_PRETRAINED',source_sha256=scene['source_sha256'],raw=raw_d,GT=gt,profile_set_sha256=digest(profiles),suitability=suitability[sid+':'+target])))
        if progress:progress(index+1,len(scenes),'Подготовка A/B/C · '+sid)
    _drafts(context);plan['references']=references;plan['suitability']=suitability;plan_hash=digest(plan)
    for u in units:u['comparison']['plan_sha256']=plan_hash
    value=dict(schema='compass.comparison-inputs/1',project_id=project_id,plan=plan,plan_sha256=plan_hash,units=units,files=files)
    path=root/'comparison-inputs.json'
    if path.exists():require(read_json(path)==value,'ABC_IMMUTABLE','Для другого плана нужна новая папка.')
    else:atomic_json(path,value)
    expand(dict(plan=plan,plan_sha256=plan_hash,units=units),{n:d['sha256'] for n,d in files.items()})
    return dict(manifest=str(path),expected_units=len(units),ready_units=sum(not u['application']['blockers'] for u in units))

def inputs(path,project_id):
    path=Path(path).resolve();v=read_json(path);require(v.get('schema')=='compass.comparison-inputs/1' and v['project_id']==project_id,'ABC_PROJECT','Пакет другого проекта.')
    files={}
    for name,d in v['files'].items():
        p=(path.parent/relative(d['file'])).resolve();require(p.is_relative_to(path.parent) and not p.is_symlink() and file_hash(p)==d['sha256'] and p.stat().st_size==d['size_bytes'],'ABC_INPUT_CHANGED','Изменился подготовленный объект.');files[name]=p
    request={k:v[k] for k in ('plan','plan_sha256','units')};expand(request,{n:d['sha256'] for n,d in v['files'].items()});return files,request
