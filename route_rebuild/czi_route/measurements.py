"""Versioned P10 observed measurements; deterministic per-unit atomic commits."""
from __future__ import annotations

import csv
import copy
import hashlib
import fcntl
import html
import io
import importlib.metadata
import sqlite3
import sys
import json
import os
import resource
from pathlib import Path
import time
import uuid

import numpy as np
from .core import RouteError, atomic_bytes, atomic_json, canonical, file_hash, identity
from .datasets import inside
from .project import now
from .application import read
from .application_outputs import verify_prediction
from .measurement_geometry import measure_geometry
from .measurement_raw import measure_raw, unavailable
from .measurement_contract import validate_ledger,verify_unit,read_report

SCHEMA='czi-route.observed-measurements/1'
PROFILE={'revision':2,'P10':'0.7','representation':'CALIBRATED_VOXEL_CUBOIDS',
         'components':26,'covariance_internal_voxel':True,'surface_level':.5,
         'mesh_background':'FULL_26_NEIGHBOUR_SAMPLING_STENCIL','mesh_artifact':'XYZ_UM_FLOAT64_FACES_INT32',
         'moment_coordinates':'RELATIVE_CENTRES_THEN_GLOBAL_TRANSLATION',
         'guard':'NO_COMPLETE_GUARD_REFERENCE','raw_transfer':'AXIS_ALIGNED_EXACT_XY_FOOTPRINTS_EXACT_SOURCE_Z',
         'background':'NOT_IMPLEMENTED_O09_UNQUALIFIED','QC488':'NOT_EVALUATED',
         'scope':'ENGINEERING_OBSERVED_MEASUREMENTS_NOT_PRODUCT_C_OR_SCIENTIFIC_QUALIFICATION'}


def code_pins():
    return {n:file_hash(Path(__file__).with_name(n)) for n in
            ['measurements.py','measurement_geometry.py','measurement_mesh.py','measurement_contract.py','measurement_raw.py','application_outputs.py','core.py']}


def runtime_pins():
    return {"python":list(sys.version_info[:3]),**{n:importlib.metadata.version(n) for n in ["numpy","scipy","scikit-image","tifffile"]}}


def source_pins():
    base=Path(__file__).parent
    manifest=read(base/'spec/SOURCE_MANIFEST.json')
    return {s['snapshot_path']:s['sha256'] for s in manifest['sources']}


def _source_check(pins):
    base=Path(__file__).parent
    if any(file_hash(base/n)!=h for n,h in pins.items()):
        raise RouteError('MEASUREMENT_SOURCE_CHANGED','Изменились документальные источники; старый результат доступен только для чтения.')


def _fixture_units(project):
    from .full_route_data import save_npz
    folder=project.directory/'measurement_inputs'/str(uuid.uuid4());folder.mkdir(parents=True)
    shape=(11,24,28);labels=np.zeros(shape,np.uint32)
    labels[3:8,8:13,10:15]=7;labels[4:7,0:3,22:27]=42;labels[0,19:21,3:5]=99
    grid={'axes':'ZYX','coordinate_convention':'VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF','context_source_z':list(range(10,21)),
          'core_source_z':list(range(12,19)),'shape_yx':list(shape[1:]),'spacing_zyx_um':[2.,1.5,.75],
          'origin_xyz_um':[3.,-5.,10.]}
    native={'role':'NATIVE_RAW','source_kind':'ANALYTIC_SYNTHETIC_NATIVE','axes':'ZYX',
            'coordinate_convention':grid['coordinate_convention'],'transform':'VERIFIED_AXIS_ALIGNED_PHYSICAL_FOOTPRINTS',
            'source_z':grid['context_source_z'],'spacing_zyx_um':[2.,.75,.5],'origin_xyz_um':grid['origin_xyz_um'],
            'unit':'SYNTHETIC_ADU','source_identity':'P10_ANALYTIC_CONSTANT_100_NOT_CZI_NOT_MODEL',
            'acquisition':{'kind':'INVENTED_ANALYTIC_TEST_NOT_BIOLOGICAL'}}
    units=[]
    for name,mask,intensity in [('ANALYTIC_CUBOID_AND_CENSORED',labels,100),('ANALYTIC_VALID_EMPTY',np.zeros(shape,np.uint32),0)]:
        path=folder/(name+'.npz')
        save_npz(path,{'labels':mask,'support':np.ones(shape,np.uint8),
                       'native_raw':np.full((11,48,42),intensity,np.uint16),'native_support':np.ones((11,48,42),np.uint8)})
        units.append({'name':name,'target':'488_soma','role':'ANALYTIC_ENGINEERING_NOT_GT',
                      'source_kind':'ANALYTIC_FIXTURE','artifact':str(path.relative_to(project.directory)),
                      'artifact_sha256':file_hash(path),'grid':grid,'native':dict(native),
                      'arm_id':'ANALYTIC_NO_MODEL','blockers':[]})
    units.append({'name':'EXPECTED_MISSING_MASK','target':'647_soma','role':'ANALYTIC_ENGINEERING_NOT_GT',
                  'source_kind':'ANALYTIC_FIXTURE','arm_id':'ANALYTIC_NO_MODEL','blockers':['PREDICTION_NOT_AVAILABLE']})
    return units


def create_measurement(project, application=None, *, analytic=False, previous=None):
    if sum(bool(v) for v in [application,analytic,previous])!=1:raise RouteError('MEASUREMENT_SOURCE_REQUIRED','Выберите применение, аналитический тест или прежнюю версию.')
    origin=None
    if previous:
        old_root=inside(project.directory,previous)
        if old_root.parent!=project.directory/'measurement_runs':raise RouteError('MEASUREMENT_SOURCE_SCOPE','Нужна прежняя версия этого проекта.')
        assert_measurement_idle(old_root);old=read(old_root/'plan.json');validate_measurement_plan(old,executing=False)
        units=copy.deepcopy(old['units']);origin=copy.deepcopy(old['source_application']);analytic=old['analytic']
        for u in units:
            if not u['blockers']:load_measurement_input(project.directory,u)
        application=(origin or {}).get('application')
    elif analytic:units=_fixture_units(project)
    else:
        app=inside(project.directory,application)
        if app.parent!=project.directory/'application_runs':raise RouteError('MEASUREMENT_SOURCE_SCOPE','Нужно применение этого проекта.')
        from .application_run import assert_idle
        assert_idle(app);p=read(app/'plan.json');ledger=read(app/'ledger.json')
        if identity({k:v for k,v in p.items() if k!='plan_id'})!=p['plan_id'] or ledger['plan_id']!=p['plan_id']:
            raise RouteError('MEASUREMENT_SOURCE_CHANGED','Нарушена identity замороженного P09 плана.')
        origin={'application':application,'plan_sha256':file_hash(app/'plan.json'),
                'ledger_sha256':file_hash(app/'ledger.json'),'original_project_id':p['project_id'],'run_id':p['run_id']}
        units=[]
        for u in p['units']:
            result=ledger['units'][u['key']];ready=result['state']=='DONE'
            entry={'name':u['source'].get('name',u['source']['id']),'target':u['target'],'role':u['role'],
                   'source_kind':'P09_PREDICTION','arm_id':u['binding']['arm'],'application_unit':u,
                   'blockers':[] if ready else list(result.get('reasons',[]))+['PREDICTION_NOT_AVAILABLE'],
                   'upstream_state':result['state'],'grid':u.get('grid')}
            if ready:
                f=inside(project.directory,result['result_path']);entry.update(prediction=str(f.relative_to(project.directory)),
                       inference_manifest_sha256=result['manifest_sha256'])
                if file_hash(f/'inference_manifest.json')!=result['manifest_sha256']:
                    raise RouteError('MEASUREMENT_SOURCE_CHANGED','Изменился committed inference manifest.')
            units.append(entry)
    for u in units:u['key']=identity({k:v for k,v in u.items() if k!='key'})
    root=project.directory/'measurement_runs'/str(uuid.uuid4());root.mkdir(parents=True)
    plan={'schema':SCHEMA,'run_id':root.name,'project_id':project.meta('id'),'created_at':now(),'units':units,
          'source_application':origin,'analytic':analytic,'supersedes':previous,'profile':PROFILE,'code':code_pins(),'runtime':runtime_pins(),'sources':source_pins(),
          'scientific_model_C':False,'human_GT_access':False,'biological_n':project.meta('biological_n')}
    plan['plan_id']=identity(plan);atomic_json(root/'plan.json',plan)
    states={u['key']:{'state':'BLOCKED' if u['blockers'] else 'PENDING','reasons':u['blockers']} for u in units}
    atomic_json(root/'ledger.json',{'plan_id':plan['plan_id'],'units':states})
    atomic_json(root/'run.json',{'state':'PENDING','run_id':root.name,'plan_id':plan['plan_id']})
    (root/'owner.lock').touch()
    project.put('measurement_run',root.name,{'id':root.name,'path':str(root.relative_to(project.directory)),
                 'state':'PENDING','created_at':plan['created_at'],'analytic':analytic,'application':application})
    return root


def validate_measurement_plan(plan, executing=True):
    if plan['schema']!=SCHEMA or identity({k:v for k,v in plan.items() if k!='plan_id'})!=plan['plan_id']:
        raise RouteError('MEASUREMENT_PLAN_CHANGED','Изменился immutable план измерений.')
    if len({u['key'] for u in plan['units']})!=len(plan['units']) or any(identity({k:v for k,v in u.items() if k!='key'})!=u['key'] for u in plan['units']):
        raise RouteError('MEASUREMENT_PLAN_CHANGED','Нарушен состав единиц измерений.')
    if executing:
        if plan['profile']!=PROFILE or plan['code']!=code_pins() or plan['runtime']!=runtime_pins():
            raise RouteError('MEASUREMENT_CODE_CHANGED','Программа или профиль изменились; создайте новую версию.')
        _source_check(plan['sources'])


def load_measurement_input(project, unit):
    if unit['source_kind']=='P09_PREDICTION':
        f=inside(project,unit['prediction'])
        if file_hash(f/'inference_manifest.json')!=unit['inference_manifest_sha256']:
            raise RouteError('MEASUREMENT_SOURCE_CHANGED','Изменился исходный manifest масок.')
        v=verify_prediction(f,unit['application_unit'],arrays=True)
        # P09 v1 accepted full acquired support only; never infer it for a different schema.
        return v[2],np.ones(v[2].shape,np.uint8),None,None,None
    path=inside(project,unit['artifact'])
    if file_hash(path)!=unit['artifact_sha256']:raise RouteError('MEASUREMENT_SOURCE_CHANGED','Изменился аналитический native fixture.')
    with np.load(path,allow_pickle=False) as a:
        return tuple(a[n] for n in ['labels','support','native_raw','native_support'])+(unit['native'],)


def verify_measurement_unit(folder,unit,plan_id,*,expected_commit=None):
    return verify_unit(folder,unit,plan_id,expected_commit=expected_commit)


def assert_measurement_idle(root):
    with (Path(root)/'owner.lock').open('a+b') as stream:
        try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:raise RouteError('MEASUREMENT_ALREADY_RUNNING','Эта версия принадлежит работающему процессу.') from error


def measurement_snapshot(root,plan):
    root=Path(root);state=read(root/'run.json');ledger=read(root/'ledger.json')
    if state['run_id']!=root.name or plan['run_id']!=root.name or state['plan_id']!=plan['plan_id']:
        raise RouteError('MEASUREMENT_PLAN_CHANGED','Не совпала identity сохранённой версии.')
    counts=validate_ledger(plan,ledger);actual=state['state']
    if actual=='RUNNING':
        try:assert_measurement_idle(root)
        except RouteError:pass
        else:actual='INTERRUPTED'
    if actual in ['COMPLETE','PARTIAL']:
        if state.get('counts')!=counts or (actual=='COMPLETE')!=(counts['expected']>0 and counts['DONE']==counts['expected']):
            raise RouteError('MEASUREMENT_LEDGER_CHANGED','Состояние не согласовано с полным составом результатов.')
    return actual,counts,ledger


def _commit_unit(root,plan,u):
    labels,support,raw,raw_support,native=load_measurement_input(root.parent.parent,u)
    parent=root/'units';parent.mkdir(exist_ok=True);temporary=parent/('.building-'+str(uuid.uuid4()));temporary.mkdir()
    def mesh_sink(object_id,vertices,faces,mask):
        from .full_route_data import save_npz
        relative=f'mesh/{object_id}.npz';path=temporary/relative;path.parent.mkdir(exist_ok=True)
        save_npz(path,{'vertices_xyz_um':vertices,'faces':faces})
        return {'path':relative,'sha256':file_hash(path),'axes':'XYZ','unit':'um','source_id':object_id,
                'grid_sha256':identity(u['grid']),'mask_sha256':hashlib.sha256(mask.astype(np.uint8).tobytes()).hexdigest(),
                'coordinate_convention':'VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF','source_z':u['grid']['context_source_z']}
    rows,g=measure_geometry(labels,support,u['grid'],mesh_sink=mesh_sink)
    transfer=unavailable('NATIVE_RAW_NOT_AVAILABLE')
    for row in rows:row['fluorescence']=unavailable('NATIVE_RAW_NOT_AVAILABLE')
    if raw is not None:
        try:transfer=measure_raw(labels,support,u['grid'],rows,raw,raw_support,native)
        except RouteError as error:
            transfer=unavailable(error.code)
            for row in rows:row['fluorescence']=unavailable(error.code)
    # Frozen bytes are rechecked after derivation, before any authoritative commit.
    load_measurement_input(root.parent.parent,u)
    summary={'unit_key':u['key'],'source_kind':u['source_kind'],'arm_id':u['arm_id'],
             'result_revision':2,'measurement_profile':plan['profile'],
             'geometry':g,'raw':transfer,'technical_QC':'PASS_GEOMETRY_RECONCILED',
             'scientific_qualification':'NOT_ESTABLISHED','guarded_primary_summary':None,
             'guarded_summary_reason':'NO_COMPLETE_GUARD_REFERENCE','no_mask_changes':True}
    atomic_json(temporary/'summary.json',summary)
    atomic_bytes(temporary/'objects.jsonl',b''.join(canonical(row)+b'\n' for row in rows))
    names=['summary.json','objects.jsonl']+[v['surface']['artifact']['path'] for v in rows if v['surface'].get('artifact')]
    atomic_json(temporary/'commit.json',{'schema':SCHEMA,'unit_key':u['key'],'plan_id':plan['plan_id'],
                 'result_revision':2,'profile_sha256':identity(plan['profile']),'input_unit_sha256':identity(u),
                 'files':{n:file_hash(temporary/n) for n in names}})
    verify_measurement_unit(temporary,u,plan['plan_id']);os.rename(temporary,parent/u['key'])
    fd=os.open(parent,os.O_RDONLY)
    try:os.fsync(fd)
    finally:os.close(fd)
    return summary


def report_measurements(root,plan,ledger,state):
    counts=validate_ledger(plan,ledger);units=[];objects=[]
    for u in plan['units']:
        status=ledger['units'][u['key']];entry={k:u[k] for k in ['key','name','target','role','source_kind','arm_id']}
        entry.update(status)
        if status['state']=='DONE':
            summary,rows=verify_measurement_unit(root/'units'/u['key'],u,plan['plan_id'],expected_commit=status['commit_sha256']);entry['summary']=summary
            for row in rows:objects.append(dict(row,unit_key=u['key'],target=u['target'],source=u['name'],arm_id=u['arm_id']))
        units.append(entry)
    report={'schema':SCHEMA,'report_revision':2,'ledger_sha256':identity(ledger),'run_id':root.name,'plan_id':plan['plan_id'],'state':state,'counts':counts,'units':units,
            'biological_n':plan['biological_n'],'technical_completion':counts['DONE']==counts['expected'] and counts['expected']>0,
            'scientific_qualification':'NOT_ESTABLISHED','scientific_model_C':False,
            'source_application':plan['source_application'],'profile':plan['profile'],
            'aggregation':'PER_UNIT_AND_TARGET_ONLY_NO_UNKNOWN_OVERLAP_POOLING','expected_inventory_preserved':True,
            'deferred':['O08_GUARD_REFERENCE','O09_LINEARITY_AND_BACKGROUND','O10_TISSUE_AND_OVERLAP',
                        'QC488_PROFILE','SPLIT_MERGE','COMMON_THREE_CHANNEL_DOMAIN','A_B_C','FULL_P11_P12'],
            'object_count':len(objects),'object_count_scope':'KNOWN_INTERSECT_IDS_IN_DONE_UNITS_ONLY',
            'expected_total_object_count':len(objects) if counts['DONE']==counts['expected'] and counts['expected']>0 else None,
            'units_with_unknown_object_count':counts['expected']-counts['DONE']}
    report['metric_coverage']={
        'geometry_units':{'numeric':counts['DONE'],'expected':counts['expected']},
        'whole_core_raw_units':{'numeric':sum(bool(v.get('summary',{}).get('raw',{}).get('whole_core')) for v in units),'expected':counts['expected']},
        'object_core_raw':{'numeric':sum(o['fluorescence'].get('core') is not None for o in objects),'expected_intersect_objects':len(objects)},
        'object_context_raw':{'numeric':sum(o['fluorescence'].get('context') is not None for o in objects),'expected_intersect_objects':len(objects)},
        'mesh_artifacts':{'numeric':sum(bool(o['surface'].get('artifact')) for o in objects),'expected_intersect_objects':len(objects)},
        'surface_objects':{'numeric':sum(o['surface']['area_um2'] is not None for o in objects),'expected_intersect_objects':len(objects)},
        'guarded_objects':{'numeric':0,'expected_intersect_objects':len(objects),'reason':'NO_COMPLETE_GUARD_REFERENCE'},
        'net_objects':{'numeric':0,'expected_intersect_objects':len(objects),'reason':'LOCAL_SHELL_NOT_IMPLEMENTED_AND_O09_UNQUALIFIED'}}
    payloads={'report.json':canonical(report)+b'\n'}
    stream=io.StringIO(newline='');fields=['unit_key','source','target','arm_id','id','observed_complete','V_core_um3','V_context_um3',
               'diameter_um','N_Z','components','raw_mean_core','J_raw_core','raw_reason','mesh_area_um2','mesh_volume_um3','mesh_path','mesh_sha256','mesh_reason','guard_reason']
    writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader()
    for o in objects:
        f=o['fluorescence'];raw=f.get('core') or {}
        writer.writerow({'unit_key':o['unit_key'],'source':o['source'],'target':o['target'],'arm_id':o['arm_id'],'id':o['id'],
                         'observed_complete':o['observed_complete'],'V_core_um3':o['core']['volume_um3'],
                         'V_context_um3':o['context']['volume_um3'],'diameter_um':o['context']['equivalent_diameter_um'],
                         'N_Z':len(o['context']['occupied_source_z']),'components':o['context']['components_26'],
                         'raw_mean_core':raw.get('mean'),'J_raw_core':raw.get('J_raw'),'raw_reason':f.get('reason'),
                         'mesh_area_um2':o['surface']['area_um2'],'mesh_volume_um3':o['surface']['enclosed_volume_um3'],
                         'mesh_path':(o['surface'].get('artifact') or {}).get('path'),'mesh_sha256':(o['surface'].get('artifact') or {}).get('sha256'),'mesh_reason':o['surface'].get('reason'),
                         'guard_reason':'NO_COMPLETE_GUARD_REFERENCE'})
    payloads['objects.csv']=stream.getvalue().encode('utf-8-sig')
    title=f"Измерения · {state} · {counts['DONE']}/{counts['expected']}"
    lines=['<!doctype html><meta charset="utf-8"><title>'+html.escape(title)+'</title>',
           '<h1>'+html.escape(title)+'</h1><p>Инженерные наблюдаемые измерения. n='+str(plan['biological_n'])+
           '. Guard/O08, background/O09, tissue/O10 и QC488 не квалифицированы.</p>',
           '<p>RAW: original native source only; W/V не используются для интенсивностей. Подробности: report.json и objects.csv.</p>',
           '<table border="1"><tr><th>Стек</th><th>Канал</th><th>Состояние</th><th>N intersect</th><th>V core, мкм³</th><th>RAW / причина</th></tr>']
    for v in units:
        s=v.get('summary',{});g=s.get('geometry',{});f=s.get('raw',{})
        values=[v['name'],v['target'],v['state'],g.get('N_intersect','—'),g.get('V_full_um3','—'),f.get('reason') or f.get('state') or ', '.join(v.get('reasons',[]))]
        lines.append('<tr>'+''.join('<td>'+html.escape(str(x))+'</td>' for x in values)+'</tr>')
    lines.append('</table>');payloads['report.html']='\n'.join(lines).encode()
    files={n:hashlib.sha256(data).hexdigest() for n,data in payloads.items()}
    commit={'schema':SCHEMA,'report_revision':2,'run_id':root.name,'plan_id':plan['plan_id'],'files':files,'ledger_sha256':identity(ledger)}
    release_id=identity(files);release=root/'reports'/release_id
    if not release.exists():
        release.parent.mkdir(exist_ok=True);temporary=release.parent/('.building-'+str(uuid.uuid4()));temporary.mkdir()
        for n,data in payloads.items():atomic_bytes(temporary/n,data)
        atomic_json(temporary/'commit.json',commit)
        os.rename(temporary,release)
    if any(file_hash(release/n)!=h for n,h in files.items()):raise RouteError('MEASUREMENT_REPORT_CHANGED','Изменился immutable отчёт.')
    if read(release/'commit.json')!=commit:raise RouteError('MEASUREMENT_REPORT_CHANGED','Изменился immutable commit отчёта.')
    atomic_json(root/'report_commit.json',dict(commit,immutable_release=str(release.relative_to(root))))
    for n,data in payloads.items():atomic_bytes(root/n,data)
    return report


def execute_measurements(request,progress=None):
    root=Path(request['run_directory']).resolve(strict=True);project=root.parent.parent
    if root.parent.name!='measurement_runs':raise RouteError('MEASUREMENT_SCOPE','Неверный namespace измерений.')
    with (root/'owner.lock').open('a+b') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:raise RouteError('MEASUREMENT_ALREADY_RUNNING','Расчёт уже выполняется.') from error
        plan=read(root/'plan.json');validate_measurement_plan(plan);ledger=read(root/'ledger.json')
        with sqlite3.connect((project/'project.sqlite3').as_uri()+'?mode=ro',uri=True) as db:
            actual=json.loads(db.execute("SELECT value FROM metadata WHERE key='id'").fetchone()[0])
        if actual!=plan['project_id']:raise RouteError('MEASUREMENT_PROJECT_CHANGED','Эта версия принадлежит другой копии проекта.')
        if root.name!=plan['run_id']:raise RouteError('MEASUREMENT_PLAN_CHANGED','Имя версии не совпадает с immutable планом.')
        validate_ledger(plan,ledger)
        origin=plan['source_application']
        if origin:
            app=inside(project,origin['application'])
            if file_hash(app/'plan.json')!=origin['plan_sha256'] or file_hash(app/'ledger.json')!=origin['ledger_sha256']:
                raise RouteError('MEASUREMENT_SOURCE_CHANGED','Исходное применение изменилось; нужна новая версия измерений.')
        attempt=root/'attempts'/str(uuid.uuid4());attempt.mkdir(parents=True)
        atomic_json(attempt/'start.json',{'plan_id':plan['plan_id'],'ledger_sha256':identity(ledger),'started_at':now(),'pid':os.getpid()})
        atomic_json(root/'run.json',{'run_id':root.name,'plan_id':plan['plan_id'],'state':'RUNNING','attempt':attempt.name})
        started=time.monotonic()
        for index,u in enumerate(plan['units']):
            if progress:progress(index,len(plan['units']),'Измерения: '+u['name']+' · '+u['target'])
            if u['blockers']:continue
            try:
                # Deterministic measurement only; a committed boundary is reopened after an interruption.
                f=root/'units'/u['key']
                if f.exists():
                    load_measurement_input(project,u)
                    saved=ledger['units'][u['key']]
                    summary,_=verify_measurement_unit(f,u,plan['plan_id'],expected_commit=saved.get('commit_sha256') if saved['state']=='DONE' else None)
                else:summary=_commit_unit(root,plan,u)
                ledger['units'][u['key']]={'state':'DONE','reasons':[], 'result_path':str(f.relative_to(project)),
                                           'commit_sha256':file_hash(f/'commit.json')}
            except Exception as error:
                ledger['units'][u['key']]={'state':'FAILED','reasons':[getattr(error,'code','MEASUREMENT_ERROR')], 'detail':str(error)}
            atomic_json(root/'ledger.json',ledger)
        states=[v['state'] for v in ledger['units'].values()]
        state='COMPLETE' if states and all(s=='DONE' for s in states) else 'PARTIAL'
        report=report_measurements(root,plan,ledger,state)
        result={'run_id':root.name,'state':state,'counts':report['counts'],'object_count':report['object_count'],
                'seconds':time.monotonic()-started,'peak_RSS_bytes':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024,'scientific_model_C':False,'scientific_qualification':'NOT_ESTABLISHED'}
        atomic_json(root/'run.json',dict(result,plan_id=plan['plan_id'],attempt=attempt.name))
        atomic_json(attempt/'terminal.json',dict(result,plan_id=plan['plan_id'],ledger_sha256=identity(ledger),finished_at=now()))
        if progress:progress(len(states),len(states),'Измерения сохранены: '+state)
        return result
