"""Read-only P11 adapter. Historical engineering observations never become C."""
from __future__ import annotations
import copy,hashlib,json,math,sqlite3
from pathlib import Path
from .core import RouteError,identity,file_hash
from .datasets import inside
from .measurements import validate_measurement_plan,measurement_snapshot,verify_measurement_unit,load_measurement_input
from .measurement_contract import read_report

SCHEMA='czi-route.project-report/1'
KINDS=('file','scene','rating','window','prepared','prepared_export','sample','reference','annotation_task',
       'section_dataset','training_flow_cache','training_context','normalization_pilot','training_plan',
       'training_run','synthetic_route','full_cellpose_route','project_application','measurement_run','preparation_run')
TARGETS=('488_soma','647_soma','DAPI_nucleus')
NAMES={'488_soma':'AF488 · сомы','647_soma':'AF647 · сомы','DAPI_nucleus':'DAPI · все ядра'}
BASE=Path(__file__).parent/'spec/documents/docs/design/sources/CZI63x_protocols_2026-10-21_v6/11_Project_report_v0.6'

def read(path):return json.loads(Path(path).read_text())

def source_state(project,*,collect=False):
    records={k:[] for k in KINDS};bindings={}
    with sqlite3.connect((Path(project)/'project.sqlite3').as_uri()+'?mode=ro',uri=True) as db:
        meta={k:json.loads(v) for k,v in db.execute('SELECT key,value FROM metadata') if k in ('id','title','specimen','specimen_reason','biological_n','validation_scope')}
        for kind,key,raw in db.execute('SELECT kind,id,value FROM records ORDER BY kind,id'):
            if kind not in KINDS:continue
            bindings[kind+'/'+key]=hashlib.sha256(raw.encode()).hexdigest()
            if collect:
                value=json.loads(raw)
                if kind=='file':value={k:v for k,v in value.items() if k in ('id','path','content_sha256','metadata_sha256','channels','channel_map','spacing_xyz_um','errors','pixel_type','reader')}
                records[kind].append(value)
        for key,state,history,cursor,settings in db.execute('SELECT id,state,history,cursor,settings FROM annotation_states ORDER BY id'):
            bindings['annotation_state/'+key]=identity({'state':hashlib.sha256(state).hexdigest(),'history':hashlib.sha256(history).hexdigest(),'cursor':cursor,'settings':settings})
    return identity({'meta':meta,'bindings':bindings}),meta,bindings,records

def catalogue():
    values=read(BASE/'chart_catalogue_v0_4.json');mapping=read(BASE/'metric_to_chart_map.json')
    if {v['chart_id'] for v in values}!={f'G{i:02}' for i in range(1,71)}:raise RouteError('REPORT_CATALOGUE','Нужны все70 исходных спецификаций.')
    return values,mapping

def panel_names():
    return {p['id']:p['title_ru'] for p in read(BASE/'report_protocol_v0_6.json')['panels']}

def primary_inventory(records):
    windows={v.get('scene_key'):v for v in records['window']};prepared={v.get('scene_key'):v for v in records['prepared']}
    ratings={(v['scene_key'],v['target']) for r in records['rating'] for v in r.get('rows',[]) if not v.get('stale')}
    files={v['id']:v for v in records['file']};units=[]
    for scene in records['scene']:
        sid=scene['id'];f=files.get(scene.get('file_id'),{});source=scene.get('source_sha256') or f.get('content_sha256')
        file_key=source or scene.get('file_id') or 'UNKNOWN:'+sid
        for target in TARGETS:
            states={'metadata':'RECORDED','rating':'RECORDED' if (sid,target) in ratings else 'PENDING',
                    'window':'RECORDED' if sid in windows and not windows[sid].get('stale') else 'PENDING',
                    'preparation':'RECORDED' if sid in prepared and not prepared[sid].get('stale') else 'PENDING',
                    'product_C':'BLOCKED','measurements_C':'BLOCKED'}
            units.append({'key':identity({'scene':sid,'target':target,'arm':'C_FT3ORI_PREPARED'}),'scene_id':sid,
                'file_key':file_key,'file':scene.get('file_name') or (Path(f['path']).name if f.get('path') else 'Неизвестный CZI'),
                'scene':scene.get('name',sid),'target':target,'source_sha256':source,'arm_id':'C_FT3ORI_PREPARED',
                'states':states,'primary_object_count':None,'scientific_model_C':False,
                'reasons':['PRIMARY_C_NOT_IMPLEMENTED_OR_QUALIFIED','BLOCKED_NORMALIZATION_PROFILE','O15_ROUTE_NOT_QUALIFIED']})
    return units

def chart_bindings(values,records,primary):
    available={'G01':'primary_stage_inventory','G02':'primary_file_stage_counts','G03':'recorded_geometry',
               'G06':'frozen_rating_planes','G07':'frozen_scene_rating','G12':'preparation_parameters','G56':'artifact_inventory'}
    result=[]
    for source in values:
        v={'id':source['chart_id'],'panel':source['panel_id'],'specification':source,'binding':available.get(source['chart_id']),
           'state':'PARTIAL' if source['chart_id'] in available else 'NOT_RUN',
           'numeric_n':None,'eligible_n':None,'total_n':len(records['scene']) if source['chart_id']=='G21' else len(primary),
           'qualification':'DESCRIPTIVE_REGISTERED_DATA_NOT_SCIENTIFIC_QUALIFICATION',
           'reason':'DESCRIPTIVE_BINDING_ONLY_FULL_P11_VIEW_NOT_COMPLETE' if source['chart_id'] in available else 'UPSTREAM_NOT_IMPLEMENTED_OR_QUALIFIED',
           'metric_slots':list(source['metric_ids'])}
        if source['chart_id']=='G09':v['reason']='SIZE_CALIBRATION_REFERENCE_UNAVAILABLE';v['source_note']='Каталог G09 — размерная калибровка; историческая карточка T47 упоминает split. Каталог сохранён.'
        if source['chart_id']=='G16':
            v['metric_slots']=sorted(set(v['metric_slots'])|{'training_delta_AP50','training_delta_AP75'})
            v['source_note']='AP75 slot явно добавлен к binding; исходный каталог/metric map не переписан.'
        if source['chart_id'] in ('G03','G06','G07','G12'):
            kind={'G03':'scene','G06':'rating','G07':'rating','G12':'prepared'}[source['chart_id']]
            if not records[kind]:v.update(state='NO_DATA',reason='NO_RECORDED_SOURCE')
        result.append(v)
    return result

def capture(project,measurement=None):
    project=Path(project).resolve();fingerprint,meta,bindings,records=source_state(project,collect=True)
    if meta.get('biological_n')!=1:raise RouteError('REPORT_BIOLOGICAL_UNIT','Этот маршрут поддерживает один биологический образец.')
    primary=primary_inventory(records);values,mapping=catalogue();objects=[];units=[];cache_inputs=[];measurement_binding=None
    if measurement:
        root=inside(project,measurement)
        if root.parent!=project/'measurement_runs':raise RouteError('REPORT_MEASUREMENT_SCOPE','Нужна версия измерений этого проекта.')
        plan=read(root/'plan.json');validate_measurement_plan(plan,executing=False)
        state,counts,ledger=measurement_snapshot(root,plan)
        if state in ('RUNNING','PENDING'):raise RouteError('REPORT_MEASUREMENT_BUSY','Сначала завершите попытку измерений.')
        report,release,_=read_report(root,plan,ledger)
        measurement_binding={'path':measurement,'run_id':plan['run_id'],'plan_sha256':file_hash(root/'plan.json'),
            'ledger_sha256':file_hash(root/'ledger.json'),'report_commit_sha256':file_hash(root/'report_commit.json'),
            'source_project_id':plan['project_id'],'analytic':plan['analytic'],'state':state,'counts':counts,
            'scope':'ANALYTIC_ENGINEERING' if plan['analytic'] else 'ENGINEERING_OBSERVATIONS_NOT_PRIMARY_C',
            'report_release':str(release.relative_to(project))}
        for source in plan['units']:
            entry=ledger['units'][source['key']];unit={k:source[k] for k in ('key','name','target','role','source_kind','arm_id')}
            unit.update(state=entry['state'],reasons=entry.get('reasons',[]),grid=source.get('grid'),object_keys=[],upstream_binding=copy.deepcopy(source.get('application_unit',{}).get('binding',{})),measurement_profile=plan['profile'])
            if entry['state']=='DONE':
                summary,rows=verify_measurement_unit(root/'units'/source['key'],source,plan['plan_id'],expected_commit=entry['commit_sha256'])
                unit['summary']=summary
                for row in rows:
                    key=f"{plan['run_id']}/{source['key']}/{source['target']}/{row['id']}"
                    objects.append(dict(key=key,unit_key=source['key'],target=source['target'],source=source['name'],
                                        arm_id=source['arm_id'],measurement_run=plan['run_id'],metrics=copy.deepcopy(row)))
                    unit['object_keys'].append(key)
                cache_inputs.append((source,root))
            units.append(unit)
    if len(primary)>10000 or len(objects)>20000:raise RouteError('REPORT_BUDGET','Превышен явный бюджет отчёта; данные не усечены.')
    roles={x['scene_key']:x['role'] for s in records['sample'] if s.get('frozen') for x in s.get('selected',[])}
    ranks=[]
    for saved in records['rating']:
        for row in saved.get('rows',[]):
            ranks.append({k:row.get(k) for k in ('scene_key','target','profile_id','H3','Q3','strict_H3','strict_Q3','core_source_z','source_sha256','stale')})
            ranks[-1].update(role=roles.get(row['scene_key'],'NOT_SELECTED'),planes=[{k:p.get(k) for k in ('source_z','conditional','strict','state')} for p in row.get('planes',[])])
    scenes=[{k:s.get(k) for k in ('id','file_id','file_name','name','source_sha256','spacing_xyz_um','shape_yx','source_z','channel_map','errors')} for s in records['scene']]
    models=[{'kind':k,'id':v['id'],'state':v.get('state'),'scope':v.get('scope'),'scientific_model_C':False} for k in ('full_cellpose_route','synthetic_route','training_run') for v in records[k]]
    payload={'schema':SCHEMA,'profile':'P11_ENGINEERING_REPORT_V1','project':meta,'source_fingerprint':fingerprint,
        'source_bindings':bindings,'primary':{'arm_id':'C_FT3ORI_PREPARED','expected':len(primary),'completed':0,'object_count':None,
                'scene_count':len(scenes),'scientific_model_C':False,'units':primary},'scenes':scenes,'ratings':ranks,
        'preparations':[{'scene_key':v['scene_key'],'manifest':v['manifest'],'artifact_sha256':v['artifact']['sha256']} for v in records['prepared']],
        'models':models,'references':[{'id':v['id'],'class':v.get('reference_class'),'scope':v.get('validation_scope'),'task_id':v.get('task_id')} for v in records['reference']],
        'measurement':measurement_binding,'units':units,'objects':objects,'charts':chart_bindings(values,records,primary),
        'metric_map':mapping,'scientific_model_C':False,'scientific_qualification':'NOT_ESTABLISHED','human_GT_created':False,
        'no_new_inference_or_measurement_jobs':True,'biological_n':1,'upstream_stages':'RECORDED_METADATA_NOT_REEXECUTED',
        'limits':['O06/O15: нет квалифицированного C','Нет CHECK accuracy и A/B/C сравнения','Guard/shell/net/tissue/QC488 не завершены',
                  'Инженерные измерения показаны отдельно от первичного биологического продукта','Полный P11 и P12 не квалифицированы']}
    return payload,cache_inputs

def assert_unchanged(project,payload):
    if source_state(project)[0]!=payload['source_fingerprint']:raise RouteError('REPORT_SOURCE_CHANGED','Проект изменился во время создания снимка; нужна новая версия.')
    m=payload['measurement']
    if m:
        root=inside(project,m['path'])
        if any(file_hash(root/n)!=m[key] for n,key in [('plan.json','plan_sha256'),('ledger.json','ledger_sha256'),('report_commit.json','report_commit_sha256')]):
            raise RouteError('REPORT_SOURCE_CHANGED','Изменилась версия исходных измерений.')
        plan=read(root/'plan.json');_,_,ledger=measurement_snapshot(root,plan);read_report(root,plan,ledger)

def validate_payload(data):
    try:
        p=data['primary'];rows=p['units']
        if (data['schema']!=SCHEMA or data['profile']!='P11_ENGINEERING_REPORT_V1' or data['scientific_model_C'] is not False
            or data['scientific_qualification']!='NOT_ESTABLISHED' or data['human_GT_created'] is not False or data['biological_n']!=1
            or p['scientific_model_C'] is not False or p['completed']!=0 or p['object_count'] is not None
            or p['expected']!=len(rows) or len(rows)!=3*p['scene_count'] or len({r['key'] for r in rows})!=len(rows)
            or any(r['scientific_model_C'] is not False or r['primary_object_count'] is not None or r['states']['product_C']!='BLOCKED' for r in rows)):
            raise ValueError('primary/scope')
        if {c['id'] for c in data['charts']}!={f'G{i:02}' for i in range(1,71)} or len(data['charts'])!=70:raise ValueError('catalogue')
        objects=data['objects'];keys={r['key'] for r in objects}
        if len(keys)!=len(objects):raise ValueError('object namespace')
        expected={k for u in data['units'] for k in u['object_keys']}
        if keys!=expected:raise ValueError('unit/object inventory')
        for o in objects:
            m=o['metrics'];unit=next(u for u in data['units'] if u['key']==o['unit_key'])
            if (o['key']!=f"{o['measurement_run']}/{unit['key']}/{unit['target']}/{m['id']}" or unit['state']!='DONE'
                or o['target']!=unit['target'] or o['source']!=unit['name'] or o['arm_id']!=unit['arm_id']
                or o['measurement_run']!=(data['measurement'] or {}).get('run_id')
                or type(m['id']) is not int or m['id']<=0 or not 0<m['core']['volume_um3']<=m['context']['volume_um3']):raise ValueError('object')
        if data['measurement']:
            counts=data['measurement']['counts']
            states=('DONE','FAILED','BLOCKED','PENDING')
            if (counts['expected']!=len(data['units']) or any(type(counts[k]) is not int or counts[k]<0 for k in (*states,'expected'))
                or sum(counts[k] for k in states)!=counts['expected'] or any(u['state'] not in states for u in data['units'])
                or any(counts[k]!=sum(u['state']==k for u in data['units']) for k in states)
                or (data['measurement']['state']=='COMPLETE' and (not counts['expected'] or counts['DONE']!=counts['expected']))):raise ValueError('denominator')
        elif data['units'] or objects:raise ValueError('measurement binding missing')
        values,_=catalogue()
        if [c['specification'] for c in data['charts']]!=values:raise ValueError('chart specification pins')
        allowed={'G01','G02','G03','G06','G07','G12','G56'}
        if any(c['state'] not in ('NOT_RUN','NO_DATA') for c in data['charts'] if c['id'] not in allowed):raise ValueError('unsupported chart')
        if any(c['state'] not in ('PARTIAL','NO_DATA') for c in data['charts'] if c['id'] in allowed):raise ValueError('partial chart is not full P11')
        if any(c['total_n']!=(p['scene_count'] if c['id']=='G21' else p['expected']) for c in data['charts']):raise ValueError('chart denominator')
        if identity({'meta':data['project'],'bindings':data['source_bindings']})!=data['source_fingerprint']:raise ValueError('source fingerprint')
        if len(data['scenes'])!=p['scene_count'] or any(r['target'] not in TARGETS or r['states']['measurements_C']!='BLOCKED' for r in rows):raise ValueError('primary inventory')
        scenes={s['id'] for s in data['scenes']}
        if len(scenes)!=len(data['scenes']) or {(r['scene_id'],r['target']) for r in rows}!={(s,t) for s in scenes for t in TARGETS}:raise ValueError('scene/target universe')
        if any(r['arm_id']!='C_FT3ORI_PREPARED' or r['key']!=identity({'scene':r['scene_id'],'target':r['target'],'arm':'C_FT3ORI_PREPARED'}) for r in rows):raise ValueError('primary identity')
        if len({u['key'] for u in data['units']})!=len(data['units']):raise ValueError('unit namespace')
        for u in data['units']:
            if set(u['object_keys'])!={o['key'] for o in objects if o['unit_key']==u['key']}:raise ValueError('per-unit object namespace')
            if u['state']!='DONE':
                if u['object_keys'] or 'summary' in u or 'view_cache' in u:raise ValueError('unknown is not empty')
                continue
            observed=[o['metrics'] for o in objects if o['unit_key']==u['key']];summary=u['summary']['geometry']
            if (len(u['object_keys'])!=len(set(u['object_keys'])) or len(observed)!=summary['N_intersect']
                or not math.isclose(sum(o['core']['volume_um3'] for o in observed),summary['V_mask_core_um3'],rel_tol=1e-10,abs_tol=1e-9)):raise ValueError('object/summary reconciliation')
            g=u['grid'];zs=g['context_source_z'];core=g['core_source_z'];pitch=g['spacing_zyx_um']
            if (not zs or zs!=list(range(zs[0],zs[-1]+1)) or not core or not set(core)<=set(zs)
                or len(pitch)!=3 or any(not math.isfinite(v) or v<=0 for v in pitch)
                or len(g['origin_xyz_um'])!=3 or len(g['shape_yx'])!=2 or any(type(n) is not int or n<=0 for n in g['shape_yx'])
                or len(zs)*math.prod(g['shape_yx'])>4194304 or g['axes']!='ZYX'):raise ValueError('physical grid')
        json.dumps(data,allow_nan=False)
    except (KeyError,ValueError,TypeError,StopIteration) as e:raise RouteError('REPORT_PAYLOAD_CHANGED','Нарушены scope, знаменатели или привязки отчёта.',detail=str(e)) from e
