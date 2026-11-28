"""Strict persisted P10 boundaries shared by executor and read-only GUI."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re

import numpy as np
from .core import RouteError,file_hash,identity
from .datasets import inside
from .measurement_geometry import measure_geometry
from .measurement_mesh import mesh_metrics
from .measurement_raw import measure_raw,unavailable

SCHEMA='czi-route.observed-measurements/1'
REPORT_FILES={'report.json','report.html','objects.csv'}


def read_json(path):
    def invalid(value):raise ValueError('nonfinite JSON '+value)
    return json.loads(Path(path).read_text(),parse_constant=invalid)


def compare(expected,actual):
    if isinstance(expected,np.generic):expected=expected.item()
    if isinstance(expected,dict):
        return isinstance(actual,dict) and set(expected)==set(actual) and all(compare(v,actual[k]) for k,v in expected.items())
    if isinstance(expected,list):return isinstance(actual,list) and len(expected)==len(actual) and all(compare(x,y) for x,y in zip(expected,actual))
    if type(expected) is float:return type(actual) in (float,int) and math.isfinite(actual) and math.isclose(expected,actual,rel_tol=1e-10,abs_tol=1e-9)
    return type(expected)==type(actual) and expected==actual


def validate_ledger(plan,ledger):
    try:
        if ledger['plan_id']!=plan['plan_id'] or set(ledger['units'])!={u['key'] for u in plan['units']}:raise ValueError('universe')
        counts={n:0 for n in ['DONE','BLOCKED','FAILED','PENDING']}
        for u in plan['units']:
            v=ledger['units'][u['key']];state=v['state'];counts[state]+=1
            if bool(u['blockers'])!=(state=='BLOCKED'):raise ValueError('blocked prerequisite')
            if state=='BLOCKED' and v['reasons']!=u['blockers']:raise ValueError('blocked reasons')
            if state=='DONE' and (v['reasons'] or not re.fullmatch('[a-f0-9]{64}',v['commit_sha256'])
                                  or v['result_path']!=f"measurement_runs/{plan['run_id']}/units/{u['key']}"):raise ValueError('commit binding')
        counts['expected']=len(plan['units'])
        if sum(counts[n] for n in ['DONE','BLOCKED','FAILED','PENDING'])!=counts['expected']:raise ValueError('partition')
        return counts
    except (KeyError,ValueError,TypeError) as error:
        raise RouteError('MEASUREMENT_LEDGER_CHANGED','Нарушены состав, состояния или привязка результата измерений.') from error


def verify_unit(folder,unit,plan_id,*,project=None,expected_commit=None):
    f=Path(folder)
    try:
        if expected_commit is not None and file_hash(f/'commit.json')!=expected_commit:raise ValueError('ledger commit SHA')
        commit=read_json(f/'commit.json');value=read_json(f/'summary.json')
        rows=[json.loads(s,parse_constant=lambda x:(_ for _ in ()).throw(ValueError(x))) for s in (f/'objects.jsonl').read_text().splitlines()]
        revision=value.get('result_revision',1)
        names={'summary.json','objects.jsonl'}
        for row in rows:
            artifact=row['surface'].get('artifact')
            if artifact:
                if not re.fullmatch(r'mesh/[0-9]+\.npz',artifact['path']) or artifact['path']!=f"mesh/{row['id']}.npz":raise ValueError('mesh path')
                names.add(artifact['path'])
        if (commit['schema']!=SCHEMA or commit['unit_key']!=unit['key'] or commit['plan_id']!=plan_id
                or set(commit['files'])!=names or any(file_hash(inside(f,n))!=h for n,h in commit['files'].items())):raise ValueError('commit identity/files')
        g=value['geometry']
        if (value['unit_key']!=unit['key'] or g['N_intersect']!=len(rows) or len({r['id'] for r in rows})!=len(rows)
                or any(type(r['id']) is not int or not 0<r['id']<2**32 for r in rows) or not g['observed_partition_reconciled']
                or g['N_intersect']!=g['N_censored']+g['complete_anchor_outside_core']+g['complete_anchor_inside_core_guard_unknown']
                or not np.isclose(g['V_full_um3'],g['V_mask_core_um3']+g['V_complement_core_um3'],atol=1e-8,rtol=1e-10)
                or not np.isclose(g['V_mask_core_um3'],sum(r['core']['volume_um3'] for r in rows),atol=1e-8,rtol=1e-10)
                or g['N_guard'] is not None or any(r['guard']['eligible'] is not None for r in rows)
                or value['scientific_qualification']!='NOT_ESTABLISHED' or value['no_mask_changes'] is not True):raise ValueError('semantics')
        if revision==2:
            if (value['source_kind']!=unit['source_kind'] or value['arm_id']!=unit['arm_id']
                    or commit['result_revision']!=2 or commit['input_unit_sha256']!=identity(unit)
                    or commit['profile_sha256']!=identity(value['measurement_profile'])):raise ValueError('result source/profile')
            from .measurements import load_measurement_input,PROFILE
            if value['measurement_profile']!=PROFILE:raise ValueError('unsupported result profile')
            if project is None:project=f.parents[3]
            labels,support,raw,raw_support,native=load_measurement_input(project,unit)
            expected,geometry=measure_geometry(labels,support,unit['grid'])
            transfer=unavailable('NATIVE_RAW_NOT_AVAILABLE')
            for o in expected:o['fluorescence']=unavailable('NATIVE_RAW_NOT_AVAILABLE')
            if raw is not None:
                try:transfer=measure_raw(labels,support,unit['grid'],expected,raw,raw_support,native)
                except RouteError as error:
                    transfer=unavailable(error.code)
                    for o in expected:o['fluorescence']=unavailable(error.code)
            if not compare(geometry,g) or not compare(transfer,value['raw']) or len(expected)!=len(rows):raise ValueError('source-derived values')
            for actual,wanted in zip(rows,expected):
                stripped=dict(actual,surface={k:v for k,v in actual['surface'].items() if k!='artifact'})
                if not compare(wanted,stripped):raise ValueError('source-derived object')
                artifact=actual['surface'].get('artifact')
                if (actual['surface']['area_um2'] is not None)!=bool(artifact):raise ValueError('missing mesh artifact')
                if not artifact:continue
                mask=labels==actual['id']
                if (artifact['axes']!='XYZ' or artifact['unit']!='um' or artifact['source_id']!=actual['id']
                        or artifact['grid_sha256']!=identity(unit['grid'])
                        or artifact['mask_sha256']!=hashlib.sha256(mask.astype(np.uint8).tobytes()).hexdigest()
                        or artifact['sha256']!=commit['files'][artifact['path']]):raise ValueError('mesh provenance')
                with np.load(inside(f,artifact['path']),allow_pickle=False) as mesh:
                    if set(mesh.files)!={'vertices_xyz_um','faces'}:raise ValueError('mesh layout')
                    vertices,faces=mesh['vertices_xyz_um'],mesh['faces'];metrics=mesh_metrics(vertices,faces)
                for k,v in metrics.items():
                    if not compare(float(v) if type(v) is float else v,actual['surface'][k]):raise ValueError('mesh physical metrics')
                bounds=np.array(actual['context']['bbox_xyz_edges_um'])
                if np.any(vertices<bounds[0]-1e-8) or np.any(vertices>bounds[1]+1e-8):raise ValueError('mesh world origin')
        elif revision!=1:raise ValueError('result revision')
        return value,rows
    except (OSError,ValueError,TypeError,KeyError,IndexError,StopIteration) as error:
        raise RouteError('MEASUREMENT_RESULT_CHANGED','Нарушены измерения, физические координаты, provenance или mesh.',path=str(f),detail=str(error)) from error


def read_report(root,plan,ledger):
    root=Path(root)
    try:
        commit=read_json(root/'report_commit.json')
        if commit['schema']!=SCHEMA or commit['run_id']!=root.name or commit['plan_id']!=plan['plan_id'] or set(commit['files'])!=REPORT_FILES:raise ValueError('report identity')
        if commit.get('report_revision')==2:
            path=commit['immutable_release']
            if not re.fullmatch('reports/[a-f0-9]{64}',path) or path.split('/')[-1]!=identity(commit['files']):raise ValueError('release path')
            folder=inside(root,path);saved=read_json(folder/'commit.json')
            if saved!={k:v for k,v in commit.items() if k!='immutable_release'}:raise ValueError('release commit')
            if commit['ledger_sha256']!=identity(ledger):raise RouteError('MEASUREMENT_REPORT_STALE','Состав результатов изменился после сохранения отчёта; требуется явное продолжение.')
        else:folder=root
        if any(file_hash(inside(folder,n))!=h for n,h in commit['files'].items()):raise ValueError('report file hashes')
        payload=read_json(folder/'report.json');counts=validate_ledger(plan,ledger)
        if payload['run_id']!=root.name or payload['plan_id']!=plan['plan_id'] or payload['counts']!=counts:raise ValueError('report denominator')
        if [u['key'] for u in payload['units']]!=[u['key'] for u in plan['units']]:raise ValueError('report units')
        objects=[]
        for u in payload['units']:
            current=ledger['units'][u['key']]
            if u['state']!=current['state']:raise ValueError('unit state')
            original=next(v for v in plan['units'] if v['key']==u['key'])
            expected={k:original[k] for k in ['key','name','target','role','source_kind','arm_id']};expected.update(current)
            if current['state']=='DONE':
                summary,rows=verify_unit(root/'units'/u['key'],original,plan['plan_id'],project=root.parent.parent,expected_commit=current['commit_sha256'])
                expected['summary']=summary;objects.extend(rows)
            if u!=expected:raise ValueError('report unit provenance/values')
        if commit.get('report_revision')==2:
            complete=counts['DONE']==counts['expected'] and counts['expected']>0
            facts={'schema':SCHEMA,'report_revision':2,'ledger_sha256':identity(ledger),'state':'COMPLETE' if complete else 'PARTIAL',
                   'biological_n':plan['biological_n'],'technical_completion':complete,'scientific_qualification':'NOT_ESTABLISHED','scientific_model_C':False,
                   'source_application':plan['source_application'],'profile':plan['profile'],'expected_inventory_preserved':True,
                   'aggregation':'PER_UNIT_AND_TARGET_ONLY_NO_UNKNOWN_OVERLAP_POOLING','object_count':len(objects),
                   'object_count_scope':'KNOWN_INTERSECT_IDS_IN_DONE_UNITS_ONLY','expected_total_object_count':len(objects) if complete else None,
                   'units_with_unknown_object_count':counts['expected']-counts['DONE']}
            if any(not compare(v,payload.get(k)) for k,v in facts.items()):raise ValueError('report scientific scope/known denominator')
            coverage=payload['metric_coverage'];n=len(objects)
            expected_coverage={'geometry_units':dict(numeric=counts['DONE'],expected=counts['expected']),
                'whole_core_raw_units':dict(numeric=sum(bool(u.get('summary',{}).get('raw',{}).get('whole_core')) for u in payload['units']),expected=counts['expected']),
                'guarded_objects':dict(numeric=0,expected_intersect_objects=n,reason='NO_COMPLETE_GUARD_REFERENCE'),
                'net_objects':dict(numeric=0,expected_intersect_objects=n,reason='LOCAL_SHELL_NOT_IMPLEMENTED_AND_O09_UNQUALIFIED')}
            for name,number in [('object_core_raw',sum(o['fluorescence'].get('core') is not None for o in objects)),
                                ('object_context_raw',sum(o['fluorescence'].get('context') is not None for o in objects)),
                                ('mesh_artifacts',sum(bool(o['surface'].get('artifact')) for o in objects)),
                                ('surface_objects',sum(o['surface']['area_um2'] is not None for o in objects))]:
                expected_coverage[name]=dict(numeric=number,expected_intersect_objects=n)
            if coverage!=expected_coverage:raise ValueError('report metric coverage')
        aliases=[n for n,h in commit['files'].items() if not(root/n).exists() or file_hash(root/n)!=h]
        return payload,folder,aliases
    except (OSError,ValueError,KeyError,TypeError,IndexError) as error:
        raise RouteError('MEASUREMENT_REPORT_CHANGED','Нарушены immutable отчёт, единицы или знаменатель.',detail=str(error)) from error
