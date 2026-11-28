"""One-writer Analysis workspace; frozen roster, bounded units and crash recovery."""
from __future__ import annotations
import copy,fcntl,importlib.metadata,os,shutil,sys,time,uuid
from pathlib import Path
import numpy as np
import tifffile
from .analysis_contracts import *
from .analysis_sources import resolve_segmentation,load_unit
from .analysis_xy_qc_contracts import profile_for
from .project import now

class Held(Exception):
    def __init__(self,state,reason):self.state=state;self.reason=reason

_validated_units=set()

def process_resources():
    path=Path('/proc/self/status');v={}
    if path.is_file():v={line.split(':',1)[0]:int(line.split()[1])*1024 for line in path.read_text().splitlines() if line.startswith(('VmRSS:','VmSwap:'))}
    return dict(RSS_bytes=v.get('VmRSS'),swap_bytes=v.get('VmSwap'))

def code_pins():
    root=Path(__file__).parent
    names=list(root.glob('analysis*.py'))+[root/n for n in ('measurement_guard.py','measurement_guard_auto.py','experiment_p10.py','measurement_background.py','measurement_geometry.py','measurement_mesh.py','measurement_raw.py','czi.py','application_outputs.py','xy_volume_runtime.py','xy_volume_input.py','core.py')]
    return {p.name:file_hash(p) for p in sorted(names)}

def resources_preflight(units,resources,folder):
    r={**recipe()['budgets'],**(resources or {})}
    require(all(type(r[k]) in (float,int) and __import__('math').isfinite(r[k]) and r[k]>0 for k in ('RAM_MiB','disk_MiB','wall_seconds','cache_MiB','export_total_MiB','export_file_MiB')),'ANALYSIS_RESOURCE_PROFILE','Нужны положительные лимиты.')
    largest=max((len(u['grid']['context_source_z'])*int(np.prod(u['grid']['shape_yx'])) for u in units if u['state']=='READY'),default=0)
    required_RAM=max(512*1024**2,largest*48);free=shutil.disk_usage(folder).free;available=None
    if Path('/proc/meminfo').is_file():available=next((int(line.split()[1])*1024 for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemAvailable:')),None)
    required_disk=max(64*1024**2,int(r['cache_MiB']*1024**2)+len(units)*1024**2+sum(u.get('expected_object_count',0)*12288 for u in units));physical_RAM=available is None or required_RAM+64*1024**2<=available
    current=process_resources();reason='RAM_OR_DISK_BUDGET' if required_RAM>r['RAM_MiB']*1024**2 or required_disk>r['disk_MiB']*1024**2 or r['export_total_MiB']>r['disk_MiB'] else 'AVAILABLE_RAM' if not physical_RAM else 'DISK_FREE' if free<required_disk+64*1024**2 else 'CURRENT_PROCESS_RAM' if (current['RSS_bytes'] or 0)>r['RAM_MiB']*1024**2 else 'CURRENT_PROCESS_SWAP' if (current['swap_bytes'] or 0)>r.get('swap_MiB',0)*1024**2 else None
    return dict(resources=r,largest_unit_voxels=largest,estimated_peak_RAM_bytes=required_RAM,estimated_disk_bytes=required_disk,disk_free=free,available_RAM_bytes=available,current_process=current,ready=reason is None,reason=reason)

def create_analysis(project,source_refs,profile_refs=None,resources=None,*,supersedes=None,review_required=False,intake_id=None,guard_project=None,experiment=None,_guard_resolved=False):
    preparation_started=time.time()
    require(source_refs,'ANALYSIS_SOURCE','Выберите полученные результаты.')
    descriptors=[verify_sealed(s,'compass.analysis-descriptor/1') if isinstance(s,dict) else resolve_segmentation(s) for s in source_refs];ids={s['project_id'] for s in descriptors};require(len(ids)==1,'ANALYSIS_PROJECT_MISMATCH','Один анализ относится к одному biological n.')
    profiles=copy.deepcopy(profile_refs or {});units=[];generations={}
    for d in descriptors:
        from .analysis_sources import analysis_groups
        from .analysis_reuse import restored_generation
        generation=restored_generation(d);generations[d['id']]=generation
        groups=analysis_groups(dict(d,id=generation))
        for u in d['units']:
            u=copy.deepcopy(u);u['generation_id']=generation;u['analysis_group']=groups[u['key']];units.append(u)
    require(len({u['key'] for u in units})==len(units),'ANALYSIS_DUPLICATE','Одна единица добавлена дважды.')
    declared=[]
    if review_required:
        require(len(descriptors)==1 and units and all(u.get('role')=='PROJECT' for u in units)
                and len({(u['scene_id'],u['target']) for u in units})==len(units),
                'QC_PROJECT_GENERATION','Для проверки сцен выберите одно поколение PROJECT.')
        roster={(u['scene_id'],u['target']) for u in units}
        expected={(u['scene_id'],target) for u in units for target in application_scope(units)}
        gaps=[u for u in units if u['state']!='READY']
        upstream=descriptors[0]['upstream']
        if (expected==roster and upstream.get('allow_declared_gaps') is True and upstream.get('onboarding_source')
                and len(gaps)<len(units) and all(u['state']=='MISSING' and u.get('reason') for u in gaps)):
            declared=sorted(u['key'] for u in gaps)
        missing=[f'{scene} / {target}: EXPECTED_NOT_RECEIVED' for scene,target in sorted(expected-roster)]
        missing.extend(f"{u['scene_id']} / {u['target']}: {u.get('reason') or u['state']}" for u in gaps)
        require(not missing or declared,'QC_MASKS_PENDING',f"Ожидаются маски ({len(missing)}/{len(units)}). "+' · '.join(missing[:8]),missing=missing)
    preflight=resources_preflight(units,resources,project.directory);require(preflight['ready'],'ANALYSIS_RESOURCE_PROFILE','Увеличьте заявленный RAM/диск либо выберите меньший снимок.',preflight=preflight)
    from .measurement_guard_auto import check_reference, environment_kind, for_analysis
    if not _guard_resolved:
        profiles=for_analysis(descriptors,profiles,guard_project or project.directory,experiment=experiment)
    if profiles.get('guard'):
        environments={environment_kind(u.get('environment_kind')) for u in units}
        check_reference(profiles['guard'],ids,next(iter(environments)) if len(environments)==1 else None,scope=profiles.get('guard_scope'))
    for key,schema in [('counting_partition','compass.analysis-counting-partition/1'),('anatomical_registration','compass.analysis-registration/1'),('tissue','compass.analysis-tissue/1'),('extrapolation','compass.analysis-extrapolation-profile/1')]:
        if profiles.get(key):verify_sealed(profiles[key],schema)
    if profiles.get('tissue'):
        from .analysis_domains import validate_tissue
        validate_tissue(profiles['tissue'],units)
    from .analysis_xy_qc_contracts import validate_profile,XY_PROFILES
    if profiles.get('route_qc'):validate_profile(profiles['route_qc'])
    for target,profile in profiles.get('xy_qc_profiles',{}).items():
        validate_profile(profile)
        require(profile['schema'] in XY_PROFILES and target==profile['target']
            and profile['project_id'] in ids,'QC_PROFILE_INVALID','QC-профиль другого канала или проекта.')
    from .analysis_xy_qc_portable import diagnostic_inputs,close_plan
    qc_inputs,qc_bytes=diagnostic_inputs(units,profiles)
    needed=preflight['estimated_disk_bytes']+qc_bytes+min(qc_bytes,preflight['resources']['export_total_MiB']*2**20/4)
    require(needed<=preflight['resources']['disk_MiB']*1024**2 and shutil.disk_usage(project.directory).free>=needed+64*1024**2,
        'QC_DIAGNOSTICS_DISK_BUDGET','Для диагностик нужны место в Analysis и полный отчёт.',required_bytes=needed)
    root=project.directory/'analysis_runs'/str(uuid.uuid4());root.mkdir(parents=True,exist_ok=False)
    if qc_inputs:profiles['xy_qc_diagnostics']=close_plan(root,qc_inputs)
    from .analysis_fields import validate_partition
    partition=validate_partition(units,profiles)
    plan=sealed(dict(schema=SCHEMAS['plan'],run_id=root.name,workspace_uuid=project.meta('id'),project_id=next(iter(ids)),biological_n=1,created_at=now(),units=units,sources=[dict(id=generations[d['id']],descriptor_id=d['id'],source_path=d['source_path'],evidence=d['evidence']) for d in descriptors],upstream=[d['upstream'] for d in descriptors],profiles=profiles,partition_validation=partition,recipe=recipe(),source_pins=source_pins(),code=code_pins(),runtime=dict(Python=list(sys.version_info[:3]),**{n:importlib.metadata.version(n) for n in ('numpy','scipy','scikit-image','tifffile','aicspylibczi')}),resources=preflight['resources'],preflight=preflight,supersedes=supersedes,markers=recipe()['markers'],count_scope='FIELD_INSTANCE',scientific_qualification=False,server_contacted=False))
    if review_required:plan=sealed({**plan,'scene_review_required':True,'project_intake_id':intake_id})
    if declared:plan=sealed(dict(plan,declared_missing_units=declared))
    atomic_json(root/'plan.json',plan);atomic_json(root/'ledger.json',dict(plan_id=plan['id'],units={u['key']:dict(state='PENDING' if u['state']=='READY' else 'MISSING',reason=u.get('reason')) for u in units},stages={}))
    initial_state='WAIT_QC_REVIEW' if review_required else 'READY'
    atomic_json(root/'run.json',dict(state=initial_state,plan_id=plan['id'],run_id=root.name));atomic_json(root/'control.json',dict(intent='RUN'));atomic_json(root/'budget.json',dict(seconds=plan['resources']['wall_seconds'],deadline_utc=None));(root/'owner.lock').touch()
    if profiles.get('xy_qc_refresh'):atomic_json(root/'budget.json',dict(seconds=plan['resources']['wall_seconds'],deadline_utc=preparation_started+plan['resources']['wall_seconds'],preparation_included=True))
    from .analysis_cohorts import create_cohort
    cohort=create_cohort(root,kind='ALL_EXPECTED');atomic_json(root/'active-cohort.json',dict(cohort_id=cohort['id']))
    project.put('analysis_run',root.name,dict(id=root.name,path=str(root.relative_to(project.directory)),created_at=plan['created_at'],state=initial_state,source_project_uuid=plan['project_id'],cohort_id=cohort['id'],schema=plan['schema']))
    for name,value in profiles.items():
        if isinstance(value,dict) and value.get('id'):project.put('analysis_profile',value['id'],dict(id=value['id'],kind=name,run_id=root.name,profile=value))
    return root

def plan(root,*,executing=False):
    from .analysis_plan_cache import verified_plan
    root=Path(root);p=verified_plan(root/'plan.json');require(p['run_id']==root.name and p['biological_n']==1,'ANALYSIS_PLAN','Не совпала identity запуска.')
    require(len({u['key'] for u in p['units']})==len(p['units']) and all(u['project_id']==p['project_id'] for u in p['units']),'ANALYSIS_PLAN','Изменён roster проекта.')
    if executing:require(p['runtime']==dict(Python=list(sys.version_info[:3]),**{n:importlib.metadata.version(n) for n in ('numpy','scipy','scikit-image','tifffile','aicspylibczi')}) and p['code']==code_pins() and p['source_pins']==source_pins(),'ANALYSIS_RUNTIME_CHANGED','Для продолжения нужна исходная immutable-сборка; создайте новую версию анализа.')
    return p

def assert_idle(root):
    with (Path(root)/'owner.lock').open('a+b') as f:
        try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:raise RouteError('ANALYSIS_RUNNING','Эта версия уже рассчитывается.') from error

def control(root,intent,*,extend_seconds=None):
    from .analysis_plan_cache import verified_identity,verified_summary
    root=Path(root);verified_identity(root/'plan.json');require(intent in ('RUN','PAUSE','CANCEL'),'ANALYSIS_CONTROL','Неизвестное действие.')
    old=read(root/'control.json');require(old['intent']!='CANCEL' or intent=='CANCEL','ANALYSIS_CANCELLED','Отменённый запуск не возобновляется.')
    if extend_seconds is not None:
        require(intent=='RUN' and type(extend_seconds) is int and 0<extend_seconds<=604800,'ANALYSIS_BUDGET','Неверное продление.');b=read(root/'budget.json');b['deadline_utc']=max(time.time(),b['deadline_utc'] or time.time())+extend_seconds;b['seconds']+=extend_seconds;atomic_json(root/'budget.json',b)
    atomic_json(root/'control.json',dict(intent=intent))
    if intent=='CANCEL':
        # Operational cancellation remains available for an old runtime. A live
        # owner observes the durable intent at its next safe boundary.
        with (root/'owner.lock').open('a+b') as lock:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:return
            p=verified_summary(root/'plan.json');ledger=read(root/'ledger.json');atomic_json(root/'run.json',dict(state='CANCELLED',reason='OWNER_CANCEL',plan_id=p['id'],run_id=p['run_id'],completed=sum(v['state']=='DONE' for v in ledger['units'].values()),expected=len(p['units'])))

def _siblings(p,u):
    return [s for s in p['units'] if s['analysis_group']==u['analysis_group'] and s['scene_id']==u['scene_id'] and s['state']=='READY']

def _foreground_union(siblings,u,labels,support):
    if len(siblings)!=3 or {s['target'] for s in siblings}!=set(TARGETS) or any(s['grid']!=u['grid'] for s in siblings):
        return None
    union=labels>0
    for sibling in siblings:
        if sibling['key']==u['key']:continue
        try:other,observed=load_unit(sibling)
        except (OSError,RouteError):return None
        if not np.array_equal(observed,support):return None
        union|=other>0
        del other,observed
    return union

def _domains(p,u,labels,support,rows,guard,*,common_support_verified=False,all_masks=None):
    from . import analysis_domains as D,measurement_guard as G
    result={};runtime={};roi=D.core_domain(u['grid'],labels.shape);tissue,tissue_reason=D.tissue_array(p['profiles'].get('tissue'),u,labels.shape)
    def add(name,box,*,guarded=False,tissue_mask=None,count_supported=True,reason=None):
        s=D.domain_summary(labels,support,u['grid'],rows,box,tissue=tissue_mask,guarded=guarded)
        if all_masks is not None:
            dw=D.weights(u['grid'],labels.shape,box)*support
            if tissue_mask is not None:dw*=tissue_mask
            s['V_mask_union_all_um3']=float(dw[all_masks].sum()*np.prod(u['grid']['spacing_zyx_um']));s['V_shared_complement_um3']=s['volume_um3']-s['V_mask_union_all_um3']
        else:s['V_mask_union_all_um3']=None;s['V_shared_complement_um3']=None
        domain=sealed(dict(schema=SCHEMAS['domain'],name=name,unit_key=u['key'],grid_sha256=identity(u['grid']),frame=box,summary=s,count_supported=count_supported,reason=reason,tissue_profile_id=(p['profiles'].get('tissue') or {}).get('id') if tissue_mask is not None else None,guard_reference_id=(p['profiles'].get('guard') or {}).get('id'),counting='GUARDED_BBOX_ANCHOR' if guarded else 'OBSERVED_BBOX_ANCHOR'))
        result[name]=domain;runtime[name]=dict(frame=box,summary=s,tissue=tissue_mask)
    add('ROI',roi)
    if guard['frame']:
        add('GUARD',guard['frame'],guarded=True,count_supported=not guard['frame']['empty'],reason='EMPTY_GUARD_DOMAIN' if guard['frame']['empty'] else None)
        if tissue is not None:add('T_GUARD',guard['frame'],guarded=True,tissue_mask=tissue,count_supported=not guard['frame']['empty'],reason='EMPTY_GUARD_DOMAIN' if guard['frame']['empty'] else None)
    siblings=_siblings(p,u);frames=[];common_ready=common_support_verified and {s['target'] for s in siblings}==set(TARGETS) and len(siblings)==3 and all(s['grid']==u['grid'] for s in siblings)
    if common_ready:
        for s in siblings:
            native=s.get('native') or {};sg=G.evaluate([],support,s['grid'],s['target'],p['profiles'].get('guard'),native_pitch_zyx=native.get('spacing_zyx_um'),coordinate_error_xyz_um=native.get('coordinate_error_xyz_um'));frames.append(sg['frame'])
        if all(f is not None for f in frames):
            common=D.intersect(frames)
            add('COMMON_ROI',common,guarded=True,count_supported=not common['empty'],reason='EMPTY_COMMON_DOMAIN' if common['empty'] else None)
            if tissue is not None:add('T_COMMON',common,guarded=True,tissue_mask=tissue,count_supported=not common['empty'],reason='EMPTY_COMMON_DOMAIN' if common['empty'] else None)
    if tissue is not None:add('T_ROI',roi,tissue_mask=tissue,count_supported=False,reason='TISSUE_ANCHOR_COUNT_REQUIRES_GUARD')
    if p['profiles'].get('counting_partition'):
        from .analysis_fields import partition_frame
        proof=p.get('partition_validation',{});valid=proof.get('state')=='OBSERVED';box=None;why=proof.get('reason')
        if valid:box,why=partition_frame(u,p['profiles']['counting_partition'])
        if box and guard.get('frame'):
            cut=D.intersect([box,guard['frame']]);add('PARTITION_GUARD',cut,guarded=True,count_supported=valid and not cut['empty'],reason=None if valid and not cut['empty'] else proof.get('reason') or 'EMPTY_PARTITION_GUARD')
            if 'COMMON_ROI' in result:
                cut=D.intersect([box,result['COMMON_ROI']['frame']]);add('PARTITION_COMMON',cut,guarded=True,count_supported=valid and not cut['empty'],reason=None if valid and not cut['empty'] else proof.get('reason') or 'EMPTY_PARTITION_COMMON')
                if tissue is not None:add('T_PARTITION_COMMON',cut,guarded=True,tissue_mask=tissue,count_supported=valid and not cut['empty'],reason=None if valid and not cut['empty'] else proof.get('reason') or 'EMPTY_PARTITION_COMMON')
    return result,runtime,dict(common='OBSERVED' if 'COMMON_ROI' in result else 'MISSING_REGISTERED_GUARD_OR_CHANNEL',tissue='OBSERVED' if tissue is not None else tissue_reason)

def _compute_unit(root,p,u,temporary,boundary):
    from .analysis_geometry import measure
    from .measurement_guard import evaluate
    from .analysis_native import measure_stream,measure_domain_signals
    from .analysis_qc import evaluate as evaluate_QC
    from .analysis_cross_channel import spatial
    from .analysis_metrics import unit_metrics
    labels,support=load_unit(u)
    from .analysis_reuse import geometry_from_previous
    reused_geometry=geometry_from_previous(root,p,u,boundary)
    if reused_geometry:rows,g,geometry_receipt=reused_geometry
    else:rows,g=measure(labels,support,u['grid'],max_voxels=int(p['resources']['RAM_MiB']*1024**2/48));geometry_receipt=None
    for row in rows:
        row.update(schema=SCHEMAS['object'],object_key=identity(dict(source_project=u['project_id'],generation=u['generation_id'],scene=u['scene_id'],target=u['target'],variant=u['variant'],source_unit=u['key'],global_id=row['id'])),analysis_object_key=identity(dict(run=p['run_id'],unit=u['key'],global_id=row['id'])),scene_id=u['scene_id'],target=u['target'],variant=u['variant'],analysis_group=u['analysis_group'],source_file_id=u['source_file_id'],environment_kind=u.get('environment_kind','UNKNOWN'),source_unit_key=u['key'],role=u['role'],acquisition_family=(u.get('native') or {}).get('acquisition_family') or p['profiles'].get('acquisition_family'))
    native=u.get('native') or {};guard=evaluate(rows,support,u['grid'],u['target'],p['profiles'].get('guard'),native_pitch_zyx=native.get('spacing_zyx_um'),coordinate_error_xyz_um=native.get('coordinate_error_xyz_um'))
    union=_foreground_union(_siblings(p,u),u,labels,support)
    native_for_signal=u.get('native');raw_error=None
    try:raw=measure_stream(labels,support,u['grid'],rows,native_for_signal,all_masks=union,boundary=boundary)
    except (OSError,RouteError) as error:
        raw_error=getattr(error,'code',type(error).__name__);raw=measure_stream(labels,support,u['grid'],rows,None);raw.update(state='MISSING',reason=raw_error);native_for_signal=None
        for row in rows:row['fluorescence']['reason']=raw_error
    qc=evaluate_QC(rows,labels,{**u,**({'qc_diagnostics':p['profiles']['xy_qc_diagnostics'][u['key']]} if u['key'] in p['profiles'].get('xy_qc_diagnostics',{}) else {})},profile_for(p['profiles'],u));domains,runtime,readiness=_domains(p,u,labels,support,rows,guard,common_support_verified=union is not None,all_masks=union)
    signals=measure_domain_signals(labels,support,u['grid'],rows,native_for_signal,runtime,boundary=boundary)
    if raw_error:
        for item in signals.values():item['reason']=raw_error
    from .analysis_raw_retention import measure as raw_retention
    try:retained=raw_retention(u,support,raw.get('whole_core'),boundary=boundary)
    except (OSError,RouteError) as error:retained=dict(state='MISSING',fraction=None,reason=getattr(error,'code',type(error).__name__))
    g.update(V_guard_um3=guard['V_guard_um3'],N_guard=guard['N_guard'],V_guard_removed_um3=g['V_full_um3']-guard['V_guard_um3'] if guard['V_guard_um3'] is not None else None,guard_partition=guard['counts'],guard_unknown=guard['unknown_guard'])
    result=dict(schema='compass.analysis-unit/1',plan_id=p['id'],unit_key=u['key'],source_unit=u,geometry=g,guard=guard,domains=domains,domain_signals=signals,raw=raw,raw_retention=retained,QC=qc,readiness=readiness,scientific_qualification=False,no_mask_changes=True,technical_state='VALID_EMPTY' if not rows else 'OBSERVED')
    from .analysis_registration import map_point
    result['spatial']=spatial(rows,u['grid'],support=support)
    for r in result['spatial']:
        try:r['registered']=map_point(r['anchor_xyz_um'],u,p['profiles'].get('anatomical_registration'))
        except RouteError as error:r['registered']=dict(XYZ_um=None,anatomy=None,side=None,reason=error.code)
        r['anatomy']=r['registered'].get('anatomy');r['anatomy_reason']=r['registered'].get('reason');r['side']=r['registered'].get('side')
    from .analysis_domains import weights
    result['depth_profile']=[]
    for name,item in runtime.items():
        w=weights(u['grid'],labels.shape,item['frame'])*support
        if item['tissue'] is not None:w*=item['tissue']
        eligible=set(item['summary']['object_ids']);pitch=u['grid']['spacing_zyx_um'];origin=u['grid']['origin_xyz_um'];rawdepth={d['source_z']:d for d in signals.get(name,{}).get('depth',[])}
        for i,z in enumerate(u['grid']['context_source_z']):
            V=float(w[i].sum()*np.prod(pitch));vm=float(w[i][labels[i]>0].sum()*np.prod(pitch));N=sum(r['id'] in eligible and int(np.floor((r['context']['anchor_xyz_um'][2]-origin[2])/pitch[0]))==z for r in rows) if domains[name].get('count_supported') else None
            result['depth_profile'].append(dict(source_z=z,z_center_um=origin[2]+(z+.5)*pitch[0],domain=name,domain_id=domains[name]['id'],N_anchor=N,V_um3=V,V_mask_um3=vm,rho_per_mm3=1e9*N/V if N is not None and V else None,occupancy=vm/V if V else None,signal=rawdepth.get(z),anchor_counted_once=True))
    result['metrics']=unit_metrics(u,result,rows)
    from .analysis_assembly import measure as measure_assembly
    result['assembly']=measure_assembly(u,rows,temporary/'assembly',boundary=boundary)
    if u.get('assembly_diagnostics'):
        diag=read(check_binding(u['assembly_diagnostics']));result['assembly_diagnostics_summary']={k:diag.get(k) for k in ('foreground_added','foreground_removed','split_input_components','merged_input_components_within_XY','uncertainty')}
        result['assembly_diagnostics_summary']['ambiguous_links']=None if u.get('method')=='U0' else len(diag.get('solution',{}).get('uncertainties',[]))
        result['assembly_diagnostics_summary']['ambiguous_links_reason']='INDIRECT_RECONSTRUCTION_HAS_NO_LINK_CERTIFICATE' if u.get('method')=='U0' else None
    result['objects']=write_rows(temporary,'objects',rows,max_rows=p['resources']['shard_rows'],max_bytes=int(p['resources']['export_file_MiB']*1024**2))
    used=sum(f.stat().st_size for f in root.glob('units/*/cache/*') if f.is_file());cache_budget=p['resources']['cache_MiB']*1024**2
    if used+labels.nbytes+support.nbytes<=cache_budget:
        (temporary/'cache').mkdir();files={}
        for name,data in [('labels',labels),('support',support)]:
            f=temporary/'cache'/(name+'.ome.tif');tifffile.imwrite(f,data,metadata={'axes':'ZYX'},photometric='minisblack',compression='deflate');files[name]=dict(file=str(f.relative_to(temporary)),sha256=file_hash(f))
        result['view_cache']=files
    else:result['view_cache']=None
    if geometry_receipt:result['geometry_reused_from']=geometry_receipt
    atomic_json(temporary/'result.json',result)
    names=['result.json']+[s['file'] for s in result['objects']['shards']]+[v['file'] for v in (result['view_cache'] or {}).values()]+['assembly/'+s['file'] for table in result['assembly']['tables'].values() for s in table['shards']]
    load_unit(u) # Frozen mask bytes checked again immediately before publication.
    return commit(temporary,names,binding=dict(plan_id=p['id'],unit_key=u['key']),kind='UNIT')

def read_unit(root,unit,*,objects=False):
    from .analysis_plan_cache import verified_identity
    root=Path(root);plan_id=verified_identity(root/'plan.json');folder=root/'units'/unit['key'];v=verify_commit(folder,binding=dict(plan_id=plan_id,unit_key=unit['key']),kind='UNIT');r=read(folder/'result.json')
    require(r['unit_key']==unit['key'] and r['plan_id']==plan_id and r['source_unit']==unit and r['no_mask_changes'] is True and r['scientific_qualification'] is False,'ANALYSIS_UNIT_CHANGED','Изменён источник или scope единицы.')
    if not objects and v['id'] in _validated_units:return r
    rows=list(iter_rows(folder,r['objects']));g=r['geometry'];require(len(rows)==g['N_intersect'] and len({o['object_key'] for o in rows})==len(rows) and len({o['id'] for o in rows})==len(rows) and all(type(o['id']) is int and 0<o['id']<2**32 for o in rows),'ANALYSIS_UNIT_CHANGED','Нарушены ID или объектный знаменатель.')
    require(np.isclose(g['V_full_um3'],g['V_mask_core_um3']+g['V_complement_core_um3'],rtol=1e-10,atol=1e-8) and np.isclose(g['V_mask_core_um3'],sum(o['core']['volume_um3'] for o in rows),rtol=1e-10,atol=1e-8) and sum(r['guard']['counts'].values())==len(rows),'ANALYSIS_UNIT_CHANGED','Не согласованы физические объёмы и guard classes.')
    for d in r['domains'].values():verify_sealed(d,SCHEMAS['domain']);s=d['summary'];require(0<=s['mask_volume_um3']<=s['volume_um3']+1e-7 and s['count']==len(s['object_ids']),'ANALYSIS_DOMAIN_CHANGED','Нарушен denominator domain.')
    if len(_validated_units)>8192:_validated_units.clear()
    _validated_units.add(v['id']);return (r,rows) if objects else r

def read_run(root):
    root=Path(root);p=plan(root);return _read_run_status(root,p)

def read_run_summary(root):
    from .analysis_plan_cache import verified_summary,verified_identity
    root=Path(root);verified_identity(root/'plan.json');return _read_run_status(root,verified_summary(root/'plan.json'))

def _read_run_status(root,p):
    ledger=read(root/'ledger.json');state=read(root/'run.json');require(ledger['plan_id']==p['id'] and set(ledger['units'])=={u['key'] for u in p['units']} and state['plan_id']==p['id'],'ANALYSIS_LEDGER','Изменён roster или ledger.')
    if state['state']=='RUNNING':
        try:assert_idle(root)
        except RouteError:pass
        else:state={**state,'state':'INTERRUPTED','reason':'PROCESS_ENDED_BEFORE_TERMINAL'}
    if state['state']=='WAIT_QC_REVIEW':
        from .analysis_scene_review import read_review_state
        review=read_review_state(root,p['id'])
        if review and review['state']=='QC_REVIEW_CONFIRMED':
            state={**state,'state':'QC_REVIEW_CONFIRMED'}
    return p,ledger,state


def declared_gaps(p,ledger):
    """Only expected, addressable gaps declared before confirmation can publish."""
    keys=p.get('declared_missing_units',())
    if not keys:
        return {}
    reasons={u['key']:u['reason'] for u in p['units'] if u['state']=='MISSING' and u.get('reason')}
    require(set(keys)==set(reasons) and len(keys)==len(reasons)
            and all(ledger['units'][k]==dict(state='MISSING',reason=v) for k,v in reasons.items()),
            'ANALYSIS_GAP_CHANGED','Изменилась опись отсутствующих масок. Подготовьте новую редакцию QC.')
    return reasons


def execute_analysis(run_ref,control=None,progress=lambda **kw:None):
    root=Path(run_ref).expanduser().resolve();p=plan(root,executing=True)
    with (root/'owner.lock').open('a+b') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:raise RouteError('ANALYSIS_RUNNING','Уже исполняется собственным worker.') from error
        from .analysis_scene_review import require_review
        cohort=require_review(root,p)
        if cohort:atomic_json(root/'active-cohort.json',dict(cohort_id=cohort['id']))
        ledger=read(root/'ledger.json');budget=read(root/'budget.json')
        if budget['deadline_utc'] is None:budget['deadline_utc']=time.time()+budget['seconds'];atomic_json(root/'budget.json',budget)
        resource_usage={}
        def state(value,reason=None):atomic_json(root/'run.json',dict(state=value,reason=reason,plan_id=p['id'],run_id=root.name,completed=sum(v['state']=='DONE' for v in ledger['units'].values()),expected=len(p['units']),remaining_seconds=max(0,int(budget['deadline_utc']-time.time())),resource_usage=dict(resource_usage)))
        last_resource=[0.]
        def boundary():
            if control:control()
            if time.monotonic()-last_resource[0]>1:
                last_resource[0]=time.monotonic();used=sum(f.stat().st_size for f in root.rglob('*') if f.is_file())
                resource_usage.update(process_resources(),disk_bytes=used,observed_at=time.time())
                if used>p['resources']['disk_MiB']*1024**2:raise Held('PAUSED','DISK_BUDGET')
                status=Path('/proc/self/status')
                if status.exists():
                    fields={line.split(':',1)[0]:int(line.split()[1])*1024 for line in status.read_text().splitlines() if line.startswith(('VmRSS:','VmSwap:'))}
                    if fields.get('VmRSS',0)>p['resources']['RAM_MiB']*1024**2:raise Held('PAUSED','RAM_BUDGET')
                    if fields.get('VmSwap',0)>p['resources'].get('swap_MiB',0)*1024**2:raise Held('PAUSED','SWAP_BUDGET')
            intent=read(root/'control.json')['intent']
            if intent!='RUN':raise Held('PAUSED' if intent=='PAUSE' else 'CANCELLED','OWNER_'+intent)
            if time.time()>=budget['deadline_utc']:raise Held('PAUSED','WALL_TIME_LIMIT')
            if shutil.disk_usage(root).free<64*1024**2:raise Held('PAUSED','DISK_RESERVE')
        try:
            gaps=declared_gaps(p,ledger)
            boundary();state('RUNNING')
            for i,u in enumerate(p['units']):
                boundary();folder=root/'units'/u['key'];binding=dict(plan_id=p['id'],unit_key=u['key'])
                if u['key'] in gaps:
                    require(not (folder/'commit.json').exists(),'ANALYSIS_GAP_CHANGED',
                            'Для новой маски подготовьте новую редакцию QC.')
                    continue
                if (folder/'commit.json').exists():
                    v=verify_commit(folder,binding=binding,kind='UNIT');read_unit(root,u);ledger['units'][u['key']]=dict(state='DONE',reason=None,commit_id=v['id']);atomic_json(root/'ledger.json',ledger);continue
                if u['state']!='READY':continue
                staging=root/'units'/('.building-'+u['key']);staging.parent.mkdir(exist_ok=True)
                if staging.exists():
                    if (staging/'commit.json').exists():
                        v=verify_commit(staging,binding=binding,kind='UNIT');staging.rename(folder);ledger['units'][u['key']]=dict(state='DONE',reason=None,commit_id=v['id']);atomic_json(root/'ledger.json',ledger);continue
                    shutil.rmtree(staging)
                staging.mkdir();progress(stage='MEASURE',completed=i,total=len(p['units']),scene=u['scene_id'],target=u['target'])
                try:
                    from .analysis_reuse import reuse_unit
                    v=reuse_unit(root,p,u,staging,boundary) or _compute_unit(root,p,u,staging,boundary);boundary();staging.rename(folder);ledger['units'][u['key']]=dict(state='DONE',reason=None,commit_id=v['id'])
                except Held:raise
                except (RouteError,OSError,ValueError,KeyError) as error:
                    detail=dict(state='ERROR',reason=getattr(error,'code',type(error).__name__),message=str(error));ledger['units'][u['key']]=detail;atomic_json(root/'errors'/u['key']/(str(uuid.uuid4())+'.json'),detail)
                atomic_json(root/'ledger.json',ledger)
            complete=all(v['state']=='DONE' for v in ledger['units'].values())
            measured=all(v['state']=='DONE' or k in gaps for k,v in ledger['units'].items())
            boundary()
            if measured or not p.get('scene_review_required'):_stages(root,p,ledger,boundary,progress)
            atomic_json(root/'ledger.json',ledger)
            state('COMPLETE' if complete else 'PARTIAL','DECLARED_SOURCE_GAPS' if gaps and measured else None)
            return read_run(root)[2]
        except Held as hold:atomic_json(root/'ledger.json',ledger);state(hold.state,hold.reason);return read_run(root)[2]
        except BaseException as error:state('FAILED',getattr(error,'code',type(error).__name__));raise


def _stages(root,p,ledger,boundary,progress):
    progress(stage='SUMMARIES')
    from .analysis_cohorts import read_cohort
    from .analysis_metrics import summarize
    from .analysis_contrasts import upstream_summary
    from .analysis_extrapolation import extrapolate
    from .analysis_qc import project_accounting
    from .analysis_features import feature_rows
    from .analysis_clusters import fit_clusters,apply_clusters,DEFAULT_PYTHON
    from .analysis_cross_channel import compatible,associate,TH_in_NeuN
    results={};qc=[]
    for u in p['units']:
        if ledger['units'][u['key']]['state']=='DONE':r=read_unit(root,u);results[u['key']]=r
        if u['target']=='488_soma':qc.append(dict(scene_id=u['scene_id'],analysis_group=u['analysis_group'],**results[u['key']]['QC']) if u['key'] in results else dict(scene_id=u['scene_id'],analysis_group=u['analysis_group'],state='NOT_EVALUATED',reason=ledger['units'][u['key']]['reason']))
    cohort=read_cohort(root,read(root/'active-cohort.json')['cohort_id']);summary=summarize(p,results,cohort,root=root,boundary=boundary);atomic_json(root/'summaries'/cohort['id']/'summary.json',sealed(summary));atomic_json(root/'upstream.json',sealed(upstream_summary(p,results,cohort)))
    # QC accounting stays arm/generation-separated; one scene is not three n.
    accounting={g:project_accounting([r for r in qc if r['analysis_group']==g]) for g in sorted({r['analysis_group'] for r in qc})};atomic_json(root/'QC.json',sealed(dict(rows=qc,accounting=accounting)))
    from .analysis_cluster_stage import execute as cluster_stage
    cluster_result=cluster_stage(root,p,results,cohort,boundary,progress);clusters=cluster_result['rows'];atomic_json(root/'clusters.json',cluster_result)
    from .analysis_cross_stage import execute as cross_stage
    progress(stage='CROSS_CHANNEL')
    cross_result=cross_stage(root,p,ledger,results,boundary);crosses=cross_result['rows'];atomic_json(root/'cross-channel.json',cross_result)
    from .analysis_extrapolation import project_rows
    extrapolations=project_rows(p,results,cohort)
    atomic_json(root/'extrapolation.json',sealed(dict(rows=extrapolations)))
    guarded=sum(r['guard'].get('N_guard') is not None for r in results.values());raw_numeric=sum(r['raw']['state']=='OBSERVED' for r in results.values());estimated=sum(r['state']=='EXTRAPOLATED' for r in extrapolations)
    def readiness(n,expected,reason):return dict(state='OBSERVED' if n==expected and expected>0 else 'PARTIAL' if n else 'UNSUPPORTED',numeric=n,expected=expected,reason=None if n==expected and expected>0 else reason)
    ledger['stages']=dict(GEOMETRY=readiness(len(results),len(p['units']),'EXPECTED_MASKS_NOT_MEASURED'),GUARD=readiness(guarded,len(p['units']),'NO_SUPPORTED_GUARD_DOMAIN'),NATIVE=readiness(raw_numeric,len(p['units']),'NATIVE_RAW_NOT_MEASURED'),METRICS=dict(state='COMPLETE',cohort_id=cohort['id']),CLUSTERS=dict(rows=clusters),QC=dict(state='COMPLETE',accounting=accounting),CROSS_CHANNEL=readiness(sum(r['state']=='OBSERVED' for r in crosses),len(crosses),'REGISTERED_CROSS_CHANNEL_SUPPORT_REQUIRED'),EXTRAPOLATION=dict(**readiness(estimated,len(extrapolations),'UNSUPPORTED_REPRESENTATIVENESS_OR_ENDPOINT'),rows=[dict(scene_id=r['scene_id'],target=r['target'],state=r['state'],reason=r.get('reason'),endpoint_reasons=r.get('endpoint_reasons')) for r in extrapolations]))
    atomic_json(root/'ledger.json',ledger)
    from .analysis_report import create_analysis_report
    progress(stage='REPORT')
    boundary();report=create_analysis_report(root,cohort['id'],boundary=boundary,_locked=True);atomic_json(root/'latest-report.json',dict(path=str(report.relative_to(root)),sha256=file_hash(report),cohort_id=cohort['id']))
