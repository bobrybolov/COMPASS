"""Read-only adapters from actual local project records to T56 dependency nodes."""
from __future__ import annotations
import copy,hashlib,importlib.metadata,json,sqlite3,sys,zlib
from pathlib import Path
from .core import Cancelled,RouteError,identity,file_hash,check_cancel,TARGETS
from .datasets import inside,train_role
from .dependency_graph import node,finish,file_receipt
from .working_identity import array_receipts,working_manifest

KINDS={'file','scene','rating','window','prepared','sample','annotation_task','reference','section_dataset','training_context',
 'training_plan','training_run','synthetic_route','full_cellpose_route','project_application','measurement_run','project_report','dependency_binding','analysis_run','analysis_cohort','analysis_profile','analysis_report'}


def database_snapshot(directory):
    with sqlite3.connect((Path(directory)/'project.sqlite3').as_uri()+'?mode=ro',uri=True) as db:
        db.execute('BEGIN')
        meta={k:json.loads(v) for k,v in db.execute('SELECT key,value FROM metadata') if not k.startswith('setting:') or k=='setting:cellpose_python'}
        if meta.get('schema')!='czi-route.project/1':raise RouteError('DEPENDENCY_PROJECT_SCHEMA','Нужен поддерживаемый локальный проект.')
        records={k:{} for k in KINDS}
        selected=sorted(KINDS)
        for kind,key,value in db.execute('SELECT kind,id,value FROM records WHERE kind IN ('+','.join('?' for _ in selected)+') ORDER BY kind,id',selected):
            records[kind][key]=json.loads(value)
        states={}
        for key,state,history,cursor,settings in db.execute('SELECT id,state,history,cursor,settings FROM annotation_states ORDER BY id'):
            states[key]=dict(state=json.loads(zlib.decompress(state)),journal_sha256=hashlib.sha256(history).hexdigest(),cursor=cursor,
                view_settings_sha256=hashlib.sha256(settings.encode()).hexdigest())
        return meta,records,states


def capture(directory,*,max_bytes=2*1024**3,cancel=None,progress=None):
    if type(max_bytes)is not int or max_bytes<0:raise RouteError('DEPENDENCY_BYTE_BUDGET','Нужен явный неотрицательный бюджет проверки bytes.')
    directory=Path(directory).resolve();meta,records,states=database_snapshot(directory);revision=identity([meta,records,states]);budget=[max_bytes];nodes=[];known=set()
    specification=Path(__file__).parent/'spec'
    pins=json.loads((specification/'SOURCE_MANIFEST.json').read_text())['sources']+json.loads((specification/'T56_SOURCE_MANIFEST.json').read_text())['sources']
    if len({p['source_path'] for p in pins})!=len(pins):raise RouteError('DEPENDENCY_SOURCE_PIN_CONFLICT','Повторяется документ в привязках T56.')
    pinmap={p['source_path']:p['sha256'] for p in pins}
    def add(key,stage,inputs,parents=(),**kwargs):
        parents=list(dict.fromkeys(parents));value=node(key,stage,inputs,parents,**kwargs);nodes.append(value);known.add(key)
        if progress:progress(len(nodes),0,'Проверка зависимостей · '+value['label'])
        return key
    def relevant(*tokens):return {k:v for k,v in pinmap.items() if any(t in k for t in tokens)}
    registry=add('registry','METADATA',{k:meta.get(k) for k in ('id','specimen','specimen_reason','biological_n','validation_scope')},label='Биологическая единица и область',step=0)
    raw={};scenes={};working={};views={};tasks={};eligibility={};reference_uses={};train=[];check=[]
    for key,v in records['file'].items():
        check_cancel(cancel);receipt=file_receipt(v['path'],v.get('content_sha256'),budget=budget,cancel=cancel)
        if v.get('content_sha256') is None:receipt.update(state='UNVERIFIED',sha256=None,reason='RAW_REGISTERED_HASH_MISSING')
        raw[key]=add('raw/'+key,'RAW',dict(registered_sha256=v.get('content_sha256'),source_pins=relevant('01_Metadata')),payloads=[dict(receipt,role='RAW_NATIVE')],label='Исходный файл · '+Path(v['path']).name,step=0)
    for sid,v in records['scene'].items():
        parents=[raw[v['file_id']]] if v.get('file_id') in raw else []
        reasons=[] if parents else ['RAW_BYTES_NOT_REGISTERED']
        keys=('source_sha256','selectors','channel_map','spacing_xyz_um','source_z','shape_yx','focus_positions','acquisition_strata','source_z_centers_um')
        scenes[sid]=add('metadata/'+sid,'METADATA',{k:v.get(k) for k in keys},parents,reasons=reasons,label=v.get('name',sid)+' · геометрия и каналы',step=0)
        window=records['window'].get(sid)
        if window:
            inp={k:x for k,x in window.items() if k not in ('native_cache','metrics','stale','stale_reason')}
            add('window/'+sid,'WINDOW',dict(value=inp,source_pins=relevant('03_Z_window')),parents=[scenes[sid]],reasons=['RECORD_MARKED_STALE'] if window.get('stale') else [],label='Z-окно · '+v.get('name',sid),step=2)
        prepared=records['prepared'].get(sid)
        if prepared:
            pm=prepared['manifest'];parents=[scenes[sid]]+(['window/'+sid] if window else [])
            try:
                container,arrays=array_receipts(directory,prepared['artifact'],budget=budget,cancel=cancel);by={a['array']:a for a in arrays}
                for target in TARGETS:
                    win=working_manifest(pm,target)
                    working[sid,target]=add('W/'+sid+'/'+target,'WORKING',dict(manifest=win,source_pins=relevant('05_3D_image','04_XY512')),parents,
                        payloads=[by['W_'+target]],reasons=['RECORD_MARKED_STALE'] if prepared.get('stale') else [],label='W · '+v.get('name',sid)+' · '+target,step=3,scope=dict(scene=sid,target=target))
                    views[sid,target]=add('V/'+sid+'/'+target,'PRESENTATION',dict(normalization=pm['channels'][target].get('normalization_N'),mclahe=pm['channels'][target].get('mclahe')),
                        [working[sid,target]],payloads=[by['V_'+target]],label='Отображение V · '+target,step=3,scope=dict(scene=sid,target=target))
            except Cancelled:raise
            except (RouteError,KeyError,TypeError) as error:
                add('prepared-unknown/'+sid,'WORKING',dict(manifest=pm),parents,available=False,reasons=[getattr(error,'code','PREPARED_BINDING_INCOMPLETE')],label='Подготовка: независимость не подтверждена',step=3)
    for rating in records['rating'].values():
        for row in rating.get('rows',[]):
            sid,target=row.get('scene_key'),row.get('target');parents=[scenes[sid]] if sid in scenes else []
            window_fields=('window','core_source_z','H3','H_state','strict_H3','rank','percentile','numeric_pool','expected_pool','nondiscriminating','core_reaggregation','core_policy')
            value={k:v for k,v in row.items() if k not in (*window_fields,'package_input_hash','stale','stale_reason','domain','scientific_qualification')}
            key=add('ranking/'+str(sid)+'/'+str(target),'RANKING',dict(raw_planes=value,source_pins=relevant('02_Segmentation','rank3_revision')),parents,
                reasons=['RECORD_MARKED_STALE'] if row.get('stale') and row.get('stale_reason')!='RAW_CORE_CHANGED' else [],label='Рейтинг полного стека · '+str(target),step=1)
            if 'window/'+str(sid) in known:add('core-ranking/'+str(sid)+'/'+str(target),'RANKING',{k:row.get(k) for k in window_fields},[key,'window/'+sid],reasons=['RECORD_MARKED_STALE'] if row.get('stale') else [],label='Сводка рейтинга в Z-окне',step=1)
    for tid,task in records['annotation_task'].items():
        check_cancel(cancel)
        state=states.get(tid,{}).get('state');sid,target=task.get('scene_key'),task.get('target');parents=[working[sid,target]] if (sid,target) in working else []
        sample=records['sample'].get('current') or {};members=[m for m in sample.get('selected',[]) if m.get('scene_key')==sid]
        member_inputs=[{k:m.get(k) for k in ('scene_key','source_sha256','core_source_z','role')} for m in members]
        binding={k:task.get(k) for k in ('source_sha256','source_z','target','scene_key','role','sample_id','annotation_scope','data_kind')}
        eligibility_reasons=[]
        if not sample.get('frozen') or sample.get('stale'):eligibility_reasons.append('FROZEN_SAMPLE_REQUIRED')
        if len(members)!=1:eligibility_reasons.append('SAMPLE_MEMBERSHIP_MISMATCH')
        else:
            member=members[0]
            if (str(member.get('role')).removeprefix('DEMO_')!=str(task.get('role')).removeprefix('DEMO_')
                    or member.get('source_sha256')!=task.get('source_sha256') or member.get('core_source_z')!=task.get('source_z')):
                eligibility_reasons.append('SAMPLE_MEMBERSHIP_MISMATCH')
        if sample.get('freeze_id') not in [task.get('sample_id'),*task.get('equivalent_sample_ids',[])]:eligibility_reasons.append('SAMPLE_LINEAGE_CHANGED')
        if task.get('stale'):eligibility_reasons.append('RECORD_MARKED_STALE')
        eligibility[tid]=add('eligibility/'+tid,'METADATA',dict(task=binding,members=member_inputs,sample_id=sample.get('freeze_id'),frozen=sample.get('frozen')),
            [registry],reasons=eligibility_reasons,label='Допустимость TRAIN/CHECK · '+task.get('name',tid),step=4,scope=dict(role=task.get('role'),target=target,scene=sid))
        parents.append(eligibility[tid])
        inp={k:task.get(k) for k in ('source_sha256','source_z','target','scene_key','role','sample_id','annotation_scope','data_kind')}
        inp['draft']=None if state is None else {k:identity(state.get(k)) for k in ('labels','support','review','lineage_hash')}
        reasons=[] if state is not None and (sid,target) in working else ['ANNOTATION_BINDING_NOT_VERIFIED']
        if task.get('stale'):reasons.append('RECORD_MARKED_STALE')
        tasks[tid]=add('annotation/'+tid,'ANNOTATION',inp,parents,reasons=reasons,label='Черновик · '+task.get('name',tid),step=5,scope=dict(role=task.get('role'),target=target,scene=sid))
        # View history affects exported annotation evidence, never the mask/training content.
        if tid in states:add('annotation-view/'+tid,'REPORT_ASSETS',dict(journal_sha256=states[tid]['journal_sha256'],cursor=states[tid]['cursor'],view_settings_sha256=states[tid]['view_settings_sha256']),[tasks[tid]],label='История отображения и правок · '+tid,step=5)
    for rid,reference in records['reference'].items():
        check_cancel(cancel)
        role=reference.get('lineage',{}).get('role');target=reference.get('lineage',{}).get('target');stage='TRAIN_GT' if train_role(role) else 'CHECK_GT' if isinstance(role,str) and role.removeprefix('DEMO_') in ('CHECK','CHECK_DEVELOPMENT') else 'OPAQUE'
        receipts=[];reasons=[]
        root=inside(directory,reference['path'])
        if not {'labels.ome.tif','valid_support.ome.tif','review.json','objects.json'}<=set(reference.get('files',{})):reasons.append('GT_PAYLOAD_MISSING')
        for name,digest in sorted(reference.get('files',{}).items()):
            receipts.append(dict(file_receipt(inside(root,name),digest,budget=budget,cancel=cancel),role='GT_'+name))
        manifest_receipt=file_receipt(root/'GT_manifest.json',budget=budget,cancel=cancel)
        receipts.append(dict(manifest_receipt,role='GT_MANIFEST'))
        if manifest_receipt['state']=='VERIFIED':
            try:
                body=(root/'GT_manifest.json').read_bytes();manifest=json.loads(body)
                if hashlib.sha256(body).hexdigest()!=manifest_receipt['sha256'] or manifest!={k:v for k,v in reference.items() if k!='path'}:reasons.append('GT_MANIFEST_MISMATCH')
            except (OSError,ValueError):reasons.append('GT_MANIFEST_MISMATCH')
        if not receipts:reasons.append('GT_PAYLOAD_MISSING')
        if stage=='OPAQUE':reasons.append('GT_ROLE_UNSUPPORTED')
        tid=reference.get('task_id');task=records['annotation_task'].get(tid,{});sid,target=task.get('scene_key'),task.get('target')
        parents=([working[sid,target]] if (sid,target) in working else [])+([eligibility[tid]] if tid in eligibility else [])
        if not task or (sid,target) not in working:reasons.append('GT_TASK_BINDING_MISSING')
        lineage=reference.get('lineage',{})
        if any(lineage.get(k)!=task.get(k) for k in ('source_sha256','source_z','target','scene_key','role','sample_id')):reasons.append('GT_TASK_BINDING_MISMATCH')
        current_release=states.get(tid,{}).get('state',{}).get('last_frozen')
        key=add('GT/'+rid,stage,dict(id=rid,lineage=lineage,reference_class=reference.get('reference_class'),source_pins=relevant('07_YX_annotation')),
            parents,payloads=receipts,reasons=reasons,label=('TRAIN' if stage=='TRAIN_GT' else 'CHECK')+' GT · '+rid[:12],step=5,scope=dict(role=role,target=target))
        from .freshness import reference_matches_state
        use_reasons=[]
        try:matches=reference_matches_state(states.get(tid,{}).get('state'),reference)
        except (KeyError,TypeError,ValueError):matches=False;use_reasons.append('GT_DRAFT_STATE_UNVERIFIED')
        if not matches:use_reasons.append('REFERENCE_DRAFT_CHANGED')
        if current_release!=rid:use_reasons.append('GT_RELEASE_SUPERSEDED')
        reference_uses[rid]=add('GT-use/'+rid,'METADATA',dict(current_release=current_release,draft_matches_frozen=matches),[key],reasons=use_reasons,
            label='Допустимость текущей '+('TRAIN' if stage=='TRAIN_GT' else 'CHECK')+' GT · '+rid[:12],step=5,scope=dict(role=role,target=target))
        (train if stage=='TRAIN_GT' else check).append(key)
    for key,value in records['section_dataset'].items():
        parents=[reference_uses.get(rid,'GT/'+rid) for rid in value.get('reference_ids',[]) if 'GT/'+rid in known]
        if value.get('reference_id') and 'GT/'+value['reference_id'] in known:parents.append(reference_uses.get(value['reference_id'],'GT/'+value['reference_id']))
        receipts=[];reasons=[] if parents else ['SECTION_GT_BINDING_NOT_CONNECTED']
        if value.get('path'):
            root=inside(directory,value['path'])
            receipts=[dict(file_receipt(inside(root,n),h,budget=budget,cancel=cancel),role='TRAIN_SECTION_'+n) for n,h in value.get('files',{}).items()]
            receipts.append(dict(file_receipt(root/'dataset_manifest.json',budget=budget,cancel=cancel),role='SECTION_MANIFEST'))
        add('sections/'+key,'SECTIONS',value,parents,payloads=receipts,reasons=reasons,label='Сечения TRAIN · '+key[:12],step=6)
    # A whole report includes membership, names, selection and annotation views.
    # This aggregate context is not a dependency of W, GT, models or per-unit
    # numerical payloads. File locators and the project revision are excluded.
    report_context=None
    if records['project_report']:
        context={k:v for k,v in records.items() if k not in ('file','project_report','dependency_binding','analysis_run','analysis_cohort','analysis_profile','analysis_report')}
        context['file']={key:{k:v for k,v in value.items() if k not in ('path','identity')} for key,value in records['file'].items()}
        report_context=add('project-report-context','METADATA',dict(title=meta.get('title'),records=context,annotation={k:identity(v) for k,v in states.items()}),[registry],label='Состав проекта и контекст отчёта',step=10)
    # Existing run schemas are immutable payloads. Unknown fit lineage is never
    # guessed from a project or file name; synthetic generator runs have no human GT.
    stages={'training_plan':('MODEL',7),'training_run':('MODEL',7),'synthetic_route':('MODEL',7),'full_cellpose_route':('MODEL',7),
        'project_report':('PROJECT_REPORT',10)}
    for kind,(stage,step) in stages.items():
        for key,value in records[kind].items():
            reasons=[];receipts=[];details={};parents=[]
            if value.get('path'):
                root=inside(directory,value['path'])
                for name in ('plan.json','run.json','report.json','final_model.json','ledger.json','report_commit.json','snapshot.json','report_release.json'):
                    path=root/name
                    if path.is_file():
                        info=json.loads(path.read_text());details[name]=info;receipts.append(dict(file_receipt(path,budget=budget,cancel=cancel),role=name))
                if not receipts:reasons.append('RUN_PAYLOAD_NOT_PUBLISHED')
            else:reasons.append('RUN_PATH_NOT_REGISTERED')
            if stage=='PROJECT_REPORT':
                release=details.get('report_release.json',{})
                from .project_report import SCHEMA as report_schema
                required=release.get('required')
                if release.get('schema')!=report_schema or release.get('immutable') is not True or not isinstance(required,dict) or not required:
                    reasons.append('PROJECT_REPORT_RELEASE_UNVERIFIED')
                else:
                    for name,descriptor in sorted(required.items()):
                        if not isinstance(descriptor,dict) or not isinstance(descriptor.get('sha256'),str):
                            reasons.append('PROJECT_REPORT_RELEASE_UNVERIFIED');continue
                        receipt=file_receipt(inside(root,name),descriptor['sha256'],budget=budget,cancel=cancel)
                        if receipt['bytes'] is not None and receipt['bytes']!=descriptor.get('bytes'):reasons.append('PROJECT_REPORT_RELEASE_UNVERIFIED')
                        receipts.append(dict(receipt,role='PROJECT_REPORT_'+name))
            plan=details.get('plan.json',{})
            refs=list(plan.get('reference_ids',[]))+[s['reference_id'] for s in plan.get('inputs',{}).get('sources',[]) if s.get('reference_id')]
            for ref in refs:
                if 'GT/'+ref in known:parents.append(reference_uses.get(ref,'GT/'+ref))
                else:reasons.append('RUN_GT_BINDING_MISSING')
            if stage=='MODEL' and kind in ('training_plan','training_run') and not plan.get('engineering_only') and not parents:reasons.append('MODEL_FIT_LINEAGE_NOT_VERIFIED')
            model=details.get('final_model.json',{})
            if model.get('file') and model.get('sha256'):receipts.append(dict(file_receipt(inside(root,model['file']),model['sha256'],budget=budget,cancel=cancel),role='MODEL_WEIGHTS'))
            if stage=='MODEL' and not model.get('sha256'):reasons.append('FINAL_MODEL_NOT_PUBLISHED')
            if value.get('state') not in ('COMPLETE','READY'):reasons.append('GENERATION_NOT_COMPLETE')
            if stage=='PROJECT_REPORT':parents=[report_context] if report_context else [registry]
            add(kind+'/'+key,stage,dict(record=value,actual_manifests=details),parents,payloads=receipts,reasons=reasons,
                label=kind+' · '+key[:12],step=step)
    capture_units(directory,meta,records,add,known,working,raw,budget,cancel)
    if records['analysis_run'] or records['analysis_report']:
        from .analysis_dependencies import capture as capture_analysis
        capture_analysis(directory,records,add,registry,budget,cancel)
    for value in nodes:
        if value['stage']=='PROJECT_REPORT' and not value['key'].startswith('analysis-report/'):
            value['parents']=sorted(set(value['parents'])|{n['key'] for n in nodes if n['stage']!='PROJECT_REPORT' and not n['key'].startswith('analysis/')})
    for key,binding in records['dependency_binding'].items():
        if binding.get('schema')!='czi-route.dependency-binding/1':raise RouteError('DEPENDENCY_BINDING_SCHEMA','Не поддерживается версия связанного результата.')
        parents=binding['parents'];receipts=[]
        for p in binding['files']:receipts.append(dict(file_receipt(p['path'],p['sha256'],budget=budget,cancel=cancel),role=p['role']))
        add('registered/'+key,binding['stage'],binding['inputs'],parents,payloads=receipts,available=binding['available'],reasons=binding['reasons'],label=binding['label'],step=binding['step'],scope=binding['scope'])
    if revision!=identity(list(database_snapshot(directory))):raise RouteError('DEPENDENCY_PROJECT_CHANGED','Проект изменился во время проверки; снимок не опубликован.')
    return finish(nodes,project_id=meta['id'],title=meta.get('title',''),registry=dict(capture_profile='LOCAL_PROJECT_BINDINGS_271C',project_revision=meta.get('revision'),source_paths={k:v['path'] for k,v in records['file'].items()},
        verification_budget_bytes=max_bytes,verified_file_bytes=max_bytes-budget[0]),source_pins=pinmap)


def capture_units(directory,meta,records,add,known,working,raw,budget,cancel):
    """P09/P10 unit adapters. Read bytes and contracts, never execute models/measurements.

    Frozen outputs keep their own namespace. Current W is connected only by an
    explicit scene/target; missing lineage or runtime stays visibly unverified.
    """
    cache={}
    def receipt(path,expected=None,role='FILE'):
        path=Path(path);key=(str(path.resolve()),expected)
        if key not in cache:cache[key]=file_receipt(path,expected,budget=budget,cancel=cancel)
        elif cache[key].get('identity'):
            try:
                s=path.stat();actual=dict(device=s.st_dev,inode=s.st_ino,size_bytes=s.st_size,mtime_ns=s.st_mtime_ns,ctime_ns=s.st_ctime_ns)
            except OSError:actual=None
            if actual!=cache[key]['identity']:cache[key]=file_receipt(path,expected,budget=budget,cancel=cancel)
        return dict(cache[key],role=role)
    def load(path):
        try:return json.loads(Path(path).read_text())
        except (OSError,ValueError):return {}
    def code_observation(pins):
        return {n:(file_hash(Path(__file__).parent/n) if (Path(__file__).parent/n).is_file() else None) for n in pins if '/' not in n and '\\' not in n}
    def committed(folder,files,reasons,role):
        if not isinstance(files,dict) or not files:reasons.append('COMMITTED_FILES_MISSING');return []
        result=[]
        for n,h in sorted(files.items()):
            if isinstance(h,dict):h=h.get('sha256')
            if not isinstance(h,str):reasons.append('COMMITTED_HASH_MISSING');continue
            result.append(receipt(inside(folder,n),h,role+'_'+n))
        return result
    runtime_key=None;runtime_value=None;runtime_reasons=[]
    if records['project_application']:
        python=Path(meta.get('setting:cellpose_python') or Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python')
        sites=list((python.parent.parent/'lib').glob('python*/site-packages'))
        overlay=Path(__file__).resolve().parents[2]/'dependencies/cellpose-native'
        distributions={d.metadata['Name'].lower().replace('_','-'):d for d in importlib.metadata.distributions(path=[str(overlay),*(str(p) for p in sites)])}
        if not sites and str(python)==sys.executable:distributions={d.metadata['Name'].lower().replace('_','-'):d for d in importlib.metadata.distributions()}
        versions={n:distributions[n].version if n in distributions else None for n in ('cellpose','torch','numpy','scipy')}
        from .full_cellpose import LIBRARY_PINS
        package=distributions.get('cellpose');pins={n:file_hash(package.locate_file('cellpose/'+n)) if package and Path(package.locate_file('cellpose/'+n)).is_file() else None for n in LIBRARY_PINS}
        runtime_value=dict(versions=versions,source_pins=pins,python_config_sha256=file_hash(python.parent.parent/'pyvenv.cfg') if (python.parent.parent/'pyvenv.cfg').is_file() else None)
        if any(v is None for v in versions.values()) or any(v is None for v in pins.values()):runtime_reasons.append('RUNTIME_NOT_VERIFIED')
        runtime_key=add('runtime/cellpose','METADATA',runtime_value,reasons=runtime_reasons,label='Фактические версии и исходники Cellpose',step=8)
    predictions={}
    for run_id,record in records['project_application'].items():
        root=inside(directory,record['path']);plan=load(root/'plan.json');ledger=load(root/'ledger.json');children=[]
        # Check the actual local schema constant rather than accept a guessed alias.
        from .application import SCHEMA as app_schema
        valid=plan.get('schema')==app_schema and plan.get('plan_id')==identity({k:v for k,v in plan.items() if k!='plan_id'})
        if ledger.get('plan_id')!=plan.get('plan_id'):valid=False
        for u in plan.get('units',[]):
            check_cancel(cancel);reasons=[] if valid and u.get('key')==identity({k:v for k,v in u.items() if k!='key'}) else ['APPLICATION_PLAN_INVALID']
            state=ledger.get('units',{}).get(u['key'],{});reasons.extend(u.get('blockers',[]));parents=[runtime_key] if runtime_key else []
            source=u.get('source',{});target=u.get('target');scene=source.get('id');payloads=[];model=u.get('model')
            if (scene,target) in working:parents.append(working[scene,target])
            elif source.get('data_kind')!='SYNTHETIC_DEMONSTRATION':reasons.append('CURRENT_WORKING_BINDING_MISSING')
            artifact=source.get('artifact',{})
            if artifact.get('path') and artifact.get('sha256'):payloads.append(receipt(inside(directory,artifact['path']),artifact['sha256'],'FROZEN_W_SUPPORT'))
            else:reasons.append('WORKING_PAYLOAD_MISSING')
            if model:
                model_key='weights/'+str(model.get('id'))+'/'+str(target)
                if model_key not in known:
                    weights=[receipt(model['checkpoint'],model['checkpoint_sha256'],'MODEL_WEIGHTS'),receipt(Path(model['checkpoint']).parent/'report.json',model['training_manifest_sha256'],'MODEL_TRAINING_MANIFEST')]
                    model_parents=['full_cellpose_route/'+model['id']] if 'full_cellpose_route/'+model['id'] in known else []
                    add(model_key,'MODEL',{k:v for k,v in model.items() if k not in ('checkpoint',)},model_parents,payloads=weights,label='Веса · '+str(target),step=7,scope=dict(target=target,arm=u.get('binding',{}).get('arm')))
                parents.append(model_key)
            else:reasons.append('MODEL_NOT_AVAILABLE')
            observed={}
            if state.get('state')=='DONE' and state.get('result_path'):
                folder=inside(directory,state['result_path']);manifest=load(folder/'inference_manifest.json');commit=load(folder/'commit.json')
                from .application_outputs import FILES,SCHEMA as prediction_schema
                if (manifest.get('schema')!=prediction_schema or manifest.get('unit_key')!=u['key'] or manifest.get('binding')!=u.get('binding')
                        or manifest.get('grid')!=u.get('grid') or commit.get('unit_key')!=u['key'] or set(manifest.get('files',{}))!=FILES
                        or not manifest.get('coverage',{}).get('complete')):reasons.append('PREDICTION_CONTRACT_MISMATCH')
                payloads.extend([receipt(folder/'inference_manifest.json',state.get('manifest_sha256'),'PREDICTION_MANIFEST'),receipt(folder/'commit.json',role='PREDICTION_COMMIT')])
                payloads.extend(committed(folder,manifest.get('files'),reasons,'PREDICTION'))
                expected_runtime=manifest.get('execution',{}).get('runtime',{})
                observed=dict(runtime=expected_runtime,normalization=manifest.get('normalization'),coverage=manifest.get('coverage'))
                if not expected_runtime or any(expected_runtime.get(k)!=runtime_value.get(k) for k in ('versions','source_pins')):reasons.append('RUNTIME_CHANGED_OR_NOT_VERIFIED')
                if commit.get('manifest_sha256')!=state.get('manifest_sha256'):reasons.append('PREDICTION_COMMIT_MISMATCH')
            else:reasons.append('PREDICTION_'+str(state.get('state','NOT_RUN')))
            arm=u.get('binding',{}).get('arm');stage='PREDICTION_A' if arm=='A' else 'PREDICTION_B' if arm=='B' else 'PREDICTION_C'
            key=add('prediction/'+run_id+'/'+u['key'],stage,dict(frozen_unit=u,code_expected=plan.get('code'),code_actual=code_observation(plan.get('code',{})),result=observed),parents,payloads=payloads,
                available=state.get('state')=='DONE',reasons=reasons,label='Применение · '+u.get('name',u['key'])+' · '+str(target),step=8,scope=dict(target=target,arm=arm,source=scene))
            predictions[run_id,u['key']]=key;children.append(key)
        add('project_application/'+run_id,'REPORT_ASSETS',dict(plan_id=plan.get('plan_id'),expected=len(plan.get('units',[])),ledger=ledger),children,
            payloads=[receipt(root/'plan.json',role='APPLICATION_PLAN'),receipt(root/'ledger.json',role='APPLICATION_LEDGER')],reasons=[] if valid else ['APPLICATION_PLAN_INVALID'],label='Состав применения · '+run_id[:12],step=8)
    for run_id,record in records['measurement_run'].items():
        root=inside(directory,record['path']);plan=load(root/'plan.json');ledger=load(root/'ledger.json');children=[]
        valid=plan.get('schema')=='czi-route.observed-measurements/1' and plan.get('plan_id')==identity({k:v for k,v in plan.items() if k!='plan_id'}) and ledger.get('plan_id')==plan.get('plan_id')
        origin=plan.get('source_application') or {}
        for u in plan.get('units',[]):
            reasons=[] if valid and u.get('key')==identity({k:v for k,v in u.items() if k!='key'}) else ['MEASUREMENT_PLAN_INVALID']
            state=ledger.get('units',{}).get(u['key'],{});reasons.extend(u.get('blockers',[]));parents=[];payloads=[]
            app_unit=u.get('application_unit',{});parent=predictions.get((origin.get('run_id'),app_unit.get('key')))
            if parent:parents.append(parent)
            elif u.get('source_kind')!='ANALYTIC_FIXTURE':reasons.append('PREDICTION_BINDING_NOT_CONNECTED')
            if u.get('source_kind')=='ANALYTIC_FIXTURE' and u.get('artifact'):payloads.append(receipt(inside(directory,u['artifact']),u.get('artifact_sha256'),'ANALYTIC_NATIVE_LABELS_SUPPORT'))
            if state.get('state')=='DONE' and state.get('result_path'):
                folder=inside(directory,state['result_path']);commit=load(folder/'commit.json')
                if commit.get('unit_key')!=u['key'] or commit.get('plan_id')!=plan.get('plan_id') or commit.get('input_unit_sha256',identity(u))!=identity(u):reasons.append('MEASUREMENT_COMMIT_MISMATCH')
                payloads.append(receipt(folder/'commit.json',state.get('commit_sha256'),'MEASUREMENT_COMMIT'))
                payloads.extend(committed(folder,commit.get('files'),reasons,'MEASUREMENT'))
            else:reasons.append('MEASUREMENT_'+str(state.get('state','NOT_RUN')))
            current_runtime={n:importlib.metadata.version(n) for n in ('numpy','scipy','scikit-image','tifffile')}
            current_runtime['python']=list(sys.version_info[:3])
            if plan.get('runtime')!=current_runtime:reasons.append('RUNTIME_CHANGED_OR_NOT_VERIFIED')
            key=add('measurement/'+run_id+'/'+u['key'],'MEASUREMENT',dict(frozen_unit=u,profile=plan.get('profile'),runtime_expected=plan.get('runtime'),runtime_actual=current_runtime,code_expected=plan.get('code'),code_actual=code_observation(plan.get('code',{}))),parents,
                payloads=payloads,available=state.get('state')=='DONE',reasons=reasons,label='Измерения · '+u.get('name',u['key']),step=9,scope=dict(target=u.get('target'),arm=u.get('arm_id')));children.append(key)
        add('measurement_run/'+run_id,'REPORT_ASSETS',dict(plan_id=plan.get('plan_id'),expected=len(plan.get('units',[])),ledger=ledger),children,
            payloads=[receipt(root/'plan.json',role='MEASUREMENT_PLAN'),receipt(root/'ledger.json',role='MEASUREMENT_LEDGER')],reasons=[] if valid else ['MEASUREMENT_PLAN_INVALID'],label='Состав измерений · '+run_id[:12],step=9)


def bind_report(path):
    """Explicit owner selection only; store handles, never copy raw or model data."""
    from . import research_report,transfer_evaluation,research_queue_artifacts,project_report
    path=Path(path).resolve();root=path.parent;value=json.loads(path.read_text());schema=value.get('schema');files={};inputs={};stage='RESEARCH';step=12
    if schema==research_report.SCHEMA:
        data=research_report.validate_report(root);files=value['files'];inputs=dict(id=data['id'],bindings=data['bindings'],coverage=data['coverage'],view_profile=data.get('view_profile'));label='T55 · '+data['title']
    elif schema==transfer_evaluation.RELEASE:
        data=transfer_evaluation.validate_result(root);files=value['files'];inputs=dict(manifest_id=value['id'],data=data);label='T54 · оценка переноса';stage='EVALUATION'
    elif schema==research_queue_artifacts.SCHEMA:
        data=research_queue_artifacts.validate_freeze(root);files=value['files'];inputs=dict(study_id=data['study_id'],barrier=data['barrier']);label='T53 · frozen очередь';stage='MODEL'
    elif schema==project_report.SCHEMA and path.name=='report_release.json':
        data,_=project_report.validate_release(root);files=value['required'];inputs=dict(snapshot=data['id'],source_fingerprint=data['source_fingerprint']);label='P11 · отчёт проекта';stage='PROJECT_REPORT';step=10
    else:raise RouteError('DEPENDENCY_REPORT_UNSUPPORTED','Выберите сохранённый T53/T54/T55 manifest.json или report_release.json проекта.')
    return dict(schema='czi-route.dependency-binding/1',stage=stage,inputs=inputs,parents=[],files=[dict(path=str(inside(root,n)),sha256=d['sha256'],role='IMMUTABLE_RESULT') for n,d in sorted(files.items())],
        available=True,reasons=[],label=label,step=step,scope=dict(kind='REGISTERED_IMMUTABLE_RESULT',scientific_qualified=False))


def register_binding(project,binding):
    """Add the selected immutable context without replacing earlier selections."""
    if binding.get('schema')!='czi-route.dependency-binding/1':raise RouteError('DEPENDENCY_BINDING_SCHEMA','Не поддерживается версия связанного результата.')
    key=identity(binding)
    if project.get('dependency_binding',key)!=binding:project.put('dependency_binding',key,binding)
    return key
