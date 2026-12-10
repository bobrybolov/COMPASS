"""Reuse unchanged committed measurements for addressed postprocessing successors.

No copied source is executed and no prior run is resumed or written. Numerical
code, runtime, all measuring profiles and the exact unit descriptor must match.
"""
import copy,shutil
from pathlib import Path
from .analysis_contracts import *

POSTPROCESSING_PROFILES={'instrument','instruments','controls','controls_by_target','controls_by_metric','extrapolation','contrast','cluster_python','cluster_models','cluster_reference_group','cluster_fit_policy'}


def restore_inputs(root,*,boundary=lambda:None):
    """Recover admitted descriptors from sealed Analysis, not arbitrary real JSON.

    Commits and exact source bytes are checked; no old code executes and no
    old run is resumed. Unknown/missing roster rows remain in the new snapshot.
    """
    from .analysis import read_run,read_unit,assert_idle
    root=Path(root);assert_idle(root);p,ledger,state=read_run(root)
    require(state['state'] not in ('READY','RUNNING'),'ANALYSIS_RUNNING','Сначала завершите или приостановите исходную версию.')
    require(snapshot_freshness(p)['state']=='MATCHED','ANALYSIS_REUSE_CHANGED','Изменены или недоступны исходные файлы анализа.')
    for u in p['units']:
        boundary()
        if ledger['units'][u['key']]['state']=='DONE':read_unit(root,u)
    out=[]
    for index,source in enumerate(p['sources']):
        units=[]
        for u in p['units']:
            if u['generation_id']!=source['id']:continue
            row={k:copy.deepcopy(v) for k,v in u.items() if k not in ('generation_id','analysis_group')}
            require(identity({k:v for k,v in row.items() if k!='key'})==row['key'],'ANALYSIS_REUSE_CHANGED','Descriptor не восстанавливается из данной редакции плана.')
            units.append(row)
        require(units,'ANALYSIS_REUSE_CHANGED','Пустое основание сохранённого анализа.')
        upstream=copy.deepcopy(p['upstream'][index]);extra=[]
        if not upstream.get('method_selection'):
            from .analysis_received import find_index,Package,recovered_selection
            marker=find_index(source['source_path'])
            if marker:
                pack=Package(marker);report,_=pack.report('project')
                require(report['project_id']==p['project_id'],'ANALYSIS_REUSE_CHANGED','Пакет возврата другого проекта.')
                upstream.update(recovered_selection(pack,report,p['project_id']));extra=list(pack.bindings.values())
        out.append(sealed(dict(schema='compass.analysis-descriptor/1',project_id=p['project_id'],biological_n=1,
            source_path=source['source_path'],original_project_directory=None,local_native_files={},
            evidence=[*source['evidence'],file_binding(root/'plan.json'),*extra],units=units,upstream=upstream,
            restored_from=dict(plan_id=p['id'],run_id=p['run_id'],scope='EXACT_COMMITTED_SOURCE_DESCRIPTOR',source_generation_id=source['id'],source_plan=file_binding(root/'plan.json')),scientific_qualification=False)))
    profiles=copy.deepcopy(p['profiles'])
    from .analysis_native_repair import discover,PROFILE_KEY
    repair=discover(root)
    if repair:profiles[PROFILE_KEY]=repair
    return dict(descriptors=out,profiles=profiles,supersedes=str(root))


def restored_generation(descriptor):
    """Unchanged received masks retain their generation through metadata adoption."""
    value=descriptor.get('restored_from') or {};generation=value.get('source_generation_id')
    if not generation:return descriptor['id']
    require(value.get('scope')=='EXACT_COMMITTED_SOURCE_DESCRIPTOR' and value.get('source_plan'),'ANALYSIS_REUSE_CHANGED','Нет основания исходного поколения.')
    old=verify_sealed(read(check_binding(value['source_plan'])),SCHEMAS['plan'])
    require(old['id']==value['plan_id'] and old['project_id']==descriptor['project_id'] and any(s['id']==generation for s in old['sources']),'ANALYSIS_REUSE_CHANGED','Чужое исходное поколение.')
    rows=[{k:v for k,v in u.items() if k not in ('generation_id','analysis_group')} for u in old['units'] if u['generation_id']==generation]
    return generation if rows==descriptor['units'] else descriptor['id']


def geometry_from_previous(root,plan,unit,boundary):
    """Addressed geometry reuse across native/guard enrichment, never full-unit reuse.

    The new run still passes its entire code/runtime dispatch gate. Only the
    unchanged geometry component is adopted, with old commits and exact inputs.
    """
    from .analysis import read_unit,assert_idle
    root=Path(root);candidates=[]
    if plan.get('supersedes'):
        previous=plan['supersedes'];previous=previous.get('root') if isinstance(previous,dict) else previous
        if previous:candidates.append(Path(previous))
    candidates.extend(p for p in root.parent.iterdir() if p!=root and p.is_dir())
    kernels=('analysis_geometry.py','measurement_geometry.py','measurement_mesh.py')
    basic=('id','context','core','observed_complete','anchor_in_core','flags','surface','QC_components_6','largest_component_fraction_6')
    fields=('project_id','scene_id','target','grid','model_sha256','profile_sha256','mode','method','extent')
    def inputs(u):return {k:u.get(k) for k in ('labels','support','support_recovery','received_core_labels','received_core_support')}
    for previous in candidates:
        if previous==root or not (previous/'plan.json').is_file():continue
        boundary()
        try:
            p=verify_sealed(read(previous/'plan.json'),SCHEMAS['plan']);assert_idle(previous)
            if p['project_id']!=plan['project_id'] or p['runtime']!=plan['runtime'] or p['recipe']!=plan['recipe']:continue
            if any(p['code'].get(k)!=plan['code'].get(k) for k in kernels):continue
            old=next((u for u in p['units'] if all(u.get(k)==unit.get(k) for k in fields) and inputs(u)==inputs(unit)),None)
            if old is None:continue
            folder=previous/'units'/old['key'];proof=verify_commit(folder,kind='UNIT');result,objects=read_unit(previous,old,objects=True)
            require(verify_commit(folder,kind='UNIT')['id']==proof['id'],'ANALYSIS_REUSE_CHANGED','Геометрический источник изменился.')
            rows=[{k:copy.deepcopy(o[k]) for k in basic} for o in objects]
            return rows,copy.deepcopy(result['geometry']),dict(root=str(previous),plan_id=p['id'],commit_id=proof['id'],
                         scope='GEOMETRY_ONLY_EXACT_LABEL_SUPPORT_GRID_KERNEL_RUNTIME_RECIPE',kernel_pins={k:p['code'][k] for k in kernels})
        except (OSError,RouteError,KeyError):continue
    return None


def measurement_profiles(profiles):return {k:v for k,v in profiles.items() if k not in POSTPROCESSING_PROFILES}


def measurement_code(pins):
    """Presentation changes do not invalidate committed numerical units.

    Full dispatch still requires ALL current build pins in analysis.plan().
    This projection is only for adoption into a separately frozen new run.
    """
    presentation={'analysis_ui.py','analysis_profiles_ui.py','analysis_plots.py','analysis_selection.py',
        'analysis_file_dialogs.py',
        'analysis_selection_ui.py','analysis_compare.py','analysis_compare_ui.py','analysis_query.py',
        'analysis_viewer.py','analysis_plan_cache.py','analysis_gui_reads.py','analysis_selection_worker.py','analysis_reuse.py'}
    presentation.update({'analysis_cohorts.py','analysis_scene_review.py','analysis_scene_triage.py','analysis_cluster_stage.py','analysis_maria_package.py','analysis_selection_execute.py'})
    return {name:sha for name,sha in pins.items() if name not in presentation and not name.startswith(('analysis_report','analysis_dataset','analysis_anatomical_qc','analysis_anatomical_review','analysis_maria_transfer'))}


def reuse_unit(root,plan,unit,staging,boundary):
    if plan['profiles'].get('xy_qc_refresh'):
        from .analysis_xy_qc_jobs import reuse_qc
        return reuse_qc(root,plan,unit,staging,boundary)
    from .analysis import read_unit,assert_idle,plan as checked_plan
    from .analysis_sources import load_unit
    root=Path(root)
    for previous in sorted(root.parent.iterdir(),key=lambda p:p.name):
        if previous==root or not previous.is_dir() or previous.name.startswith('.') or not (previous/'plan.json').is_file():continue
        boundary()
        try:
            p=checked_plan(previous);assert_idle(previous)
            if p['project_id']!=plan['project_id'] or p['runtime']!=plan['runtime'] or measurement_code(p['code'])!=measurement_code(plan['code']) or p['source_pins']!=plan['source_pins'] or measurement_profiles(p['profiles'])!=measurement_profiles(plan['profiles']):continue
            old=next((u for u in p['units'] if u==unit),None)
            if old is None or not (previous/'units'/old['key']/'commit.json').is_file():continue
            r,objects=read_unit(previous,old,objects=True);source=previous/'units'/old['key'];proof=verify_commit(source,kind='UNIT');freshness=snapshot_freshness(dict(units=[unit],sources=[],profiles=measurement_profiles(plan['profiles'])))
            if freshness['state']!='MATCHED':continue
        except (OSError,RouteError,KeyError):continue
        # Validate current labels/support without rereading native fluorescence.
        labels,support=load_unit(unit);del labels,support
        result=copy.deepcopy(r);result['plan_id']=plan['id'];result['source_unit']=unit;result['reused_from']=dict(run_id=p['run_id'],root=str(previous),plan_id=p['id'],commit_id=proof['id'],scope='IDENTICAL_MEASUREMENT_CODE_RUNTIME_UNIT_AND_MEASURING_PROFILES')
        for row in objects:row['analysis_object_key']=identity(dict(run=plan['run_id'],unit=unit['key'],global_id=row['id']))
        def checked_rows():
            for i,row in enumerate(objects):
                if i%200==0:boundary()
                yield row
        result['objects']=write_rows(staging,'objects',checked_rows(),max_rows=plan['resources']['shard_rows'],max_bytes=int(plan['resources']['export_file_MiB']*1024**2));names=[s['file'] for s in result['objects']['shards']]
        for table in result.get('assembly',{}).get('tables',{}).values():
            for shard in table['shards']:
                boundary();name='assembly/'+shard['file'];dest=staging/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source/name,dest);names.append(name)
        cache=result.get('view_cache');used=sum(f.stat().st_size for f in root.glob('units/*/cache/*') if f.is_file())
        size=sum((source/v['file']).stat().st_size for v in (cache or {}).values())
        if cache and used+size<=plan['resources']['cache_MiB']*1024**2:
            for item in cache.values():
                boundary();name=item['file'];dest=staging/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source/name,dest);names.append(name)
        else:result['view_cache']=None
        boundary();require(verify_commit(source,kind='UNIT')['id']==proof['id'],'ANALYSIS_REUSE_CHANGED','Исходный commit изменился во время переноса.');atomic_json(staging/'result.json',result);names.append('result.json');return commit(staging,names,binding=dict(plan_id=plan['id'],unit_key=unit['key']),kind='UNIT')
    # A completed, exactly compatible unit already includes any earlier RAW
    # domain repair. Its historical repair recipe must not be replayed (or
    # require the old intermediate files) for a cohort-only successor.
    from .analysis_native_repair import reuse as repair_domains
    return repair_domains(root,plan,unit,staging,boundary)


def reuse_cross(root,plan,original,results,folder,binding,boundary):
    """Cross fluorescence also remains valid when only normalization/40um changed."""
    if not original or any(u['key'] not in results for u in original):return None
    references=[results[u['key']].get('reused_from') for u in original]
    if not all(references) or len({r['root'] for r in references})!=1:return None
    old_root=Path(references[0]['root']);root=Path(root);require(old_root.parent==root.parent,'ANALYSIS_REUSE_SCOPE','Другой workspace не является источником reuse.')
    repaired=all(r.get('repair_profile_id') for r in references)
    old_plan=verify_sealed(read(old_root/'plan.json'),SCHEMAS['plan'])
    old_groups={u['analysis_group'] for u in old_plan['units'] if u['key'] in {v['key'] for v in original}}
    if repaired:
        require(len(old_groups)==1,'ANALYSIS_REUSE_SCOPE','Неоднозначная исходная группа cross-stage.')
        old_folder=old_root/'cross-channel'/identity(dict(group=next(iter(old_groups)),scene=original[0]['scene_id']))
    else:old_folder=old_root/Path(folder).relative_to(root)
    if not (old_folder/'commit.json').is_file():return None
    try:
        old_plan=verify_sealed(read(old_root/'plan.json'),SCHEMAS['plan']);old_binding=dict(plan_id=old_plan['id'],unit_commits={u['key']:r['commit_id'] for u,r in zip(original,references)});proof=verify_commit(old_folder,binding=old_binding,kind='CROSS');summary=read(old_folder/'summary.json')
    except (OSError,RouteError):return None
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
    for name in proof['files']:
        boundary();dest=inside(folder,name);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(inside(old_folder,name),dest)
    if repaired:
        summary=sealed({**summary,'analysis_group':original[0]['analysis_group'],'folder':str(folder.relative_to(root)),
                        'reused_from':dict(root=str(old_root),commit_id=proof['id'],scope='UNCHANGED_CROSS_KERNELS_MASKS_NATIVE_CORE; SOURCE_OBJECT_IDENTITIES_PRESERVED')})
        atomic_json(folder/'summary.json',summary)
    require(verify_commit(old_folder,kind='CROSS')['id']==proof['id'],'ANALYSIS_REUSE_CHANGED','Исходный cross commit изменился.');commit(folder,proof['files'],binding=binding,kind='CROSS');return summary
