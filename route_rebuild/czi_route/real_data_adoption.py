"""Single-writer adoption of already verified immutable owner data."""
from __future__ import annotations
import copy,html,json,zlib
from pathlib import Path
import numpy as np
from .core import RouteError,TARGETS,MODEL_SHA256,identity,atomic_json,atomic_bytes,file_hash
from .annotation import Annotation,encode_array
from .project import now
from .real_data import read,bundle,masks,TRAIN,CHECK,training_compatibility


def lineage_for(task):
 pm=task['prepared']['manifest'];artifact=task['prepared']['artifact'];core=[pm['source_z'].index(z) for z in task['source_z']]
 sy,sx=pm['geometry']['target_spacing_yx_um']
 return dict(working_sha256=identity(dict(artifact=artifact['sha256'],array='W_'+task['target'],core=core)),
  display_sha256=identity(dict(artifact=artifact['sha256'],array='V_'+task['target'],core=core)),
  source_sha256=task['source_sha256'],source_z=task['source_z'],target=task['target'],spacing_zyx_um=[pm['spacing_z_um'],sy,sx],
  geometry_hash=identity(pm['geometry']),geometry=pm['geometry'],role=task['role'],sample_id=task['sample_id'],data_kind='REAL_OBSERVATIONS',
  scene_key=task['scene_key'],preparation_manifest_hash=identity(pm),source_annotation_scope='OWNER_CORRECTED_IMPORTED_SOURCE_REVIEW',
  owner_snapshot_sha256=task['owner_snapshot']['snapshot']['sha256'],owner_Mac_GT_releases=[r['manifest']['sha256'] for r in task['owner_snapshot'].get('releases',[])],owner_current_sha256=task['owner_snapshot']['current']['sha256'],
  review_origin='PRESERVED_MAC_SOURCE_FLAGS_NO_NEW_REVIEW_ACTION',
  initial_prelabels=dict(model_sha256=MODEL_SHA256,sha256=task['owner_snapshot']['task']['initial_labels_sha256'],state='MODEL_ASSISTED_CORRECTED_BY_OWNER'))


def open_owner_annotation(project,task):
 """Load edits if present; initialize once without per-plane ID remapping."""
 lineage=lineage_for(task)
 exists=project.db.execute('SELECT 1 FROM annotation_states WHERE id=?',(task['id'],)).fetchone()
 if exists:return Annotation(project,task['id'],(9,512,512),lineage)
 folder=(project.directory/task['owner_input_path']).resolve()
 if not folder.is_relative_to(project.directory):raise RouteError('OWNER_DATA_PATH','Неверный путь исправленного набора.')
 source=dict(targets={task['target']:task['owner_snapshot']})
 labels,support,review,current=masks(folder,source,task['target'])
 editor=Annotation(project,task['id'],labels.shape,lineage)
 editor.labels=labels.copy();editor.support=support.copy();editor.review=review.astype(np.uint8)
 editor.next_id=current['source_ID_highwater']+1
 editor.validate_state()
 editor.save(dict(id='OWNER_IMPORT_'+task['id'],at=now(),task_id=task['id'],tool='IMPORT_CORRECTED_OWNER_SNAPSHOT',
  actor='DATA_IMPORT_NOT_NEW_HUMAN_REVIEW',snapshot_sha256=task['owner_snapshot']['snapshot']['sha256'],
  original_sequence=current['sequence'],original_reviewed=review.tolist(),labels_remapped=False))
 return editor


def accept(project,result):
 """Only this function mutates project metadata, on its sole writer thread."""
 existing=project.get('owner_data_bundle',result['id'])
 if existing:
  folder=project.directory/existing['path'];bundle(folder/'bundle.json')
  if 'imported_annotation_signatures' not in existing:
   signatures={}
   for tid in existing['annotation_task_ids']:
    task=project.get('annotation_task',tid);source=dict(targets={task['target']:task['owner_snapshot']})
    labels,support,review,_=masks(folder,source,task['target'])
    signatures[tid]=identity(dict(labels=encode_array(labels),support=encode_array(support),review=encode_array(review.astype(np.uint8)),lineage_hash=identity(lineage_for(task))))
   atomic_json(folder/'adoption_before_signature_extension.json',existing)
   existing=dict(existing,imported_annotation_signatures=signatures)
   project.put('owner_data_bundle',result['id'],existing)
  project.set_setting('owner_data_bundle_id',result['id']);return existing
 folder=project.directory/result['path'];v=bundle(folder/'bundle.json');prepared={p['scene_key']:p for p in result['prepared']}
 selected=[]
 for s in v['sources']:
  task=s['targets'][TARGETS[0]]['task'];pm=prepared[s['scene_key']]['manifest']
  selected.append(dict(scene_key=s['scene_key'],name=s['scene_name'],role=s['role'],source_sha256=pm['source_sha256'],core_source_z=task['source_Z']))
 current=project.get('sample','current')
 if current:
  compare=lambda rows:sorted((r['scene_key'],r['role'],r['source_sha256'],r['core_source_z']) for r in rows)
  if not current.get('frozen') or current.get('stale') or compare(current['selected'])!=compare(selected):
   raise RouteError('OWNER_IMPORT_SELECTION_CONFLICT','У проекта другой состав. Откройте проект принятой выборки или отдельный новый проект.')
  sample_id=current['freeze_id']
 else:sample_id=identity(dict(accepted_selection_sha256=v['selection_sha256'],selected=selected))
 for key,p in prepared.items():
  old=project.get('prepared',key)
  if old and old['artifact']['sha256']!=p['artifact']['sha256']:
   raise RouteError('OWNER_IMPORT_PREPARATION_CONFLICT','В проекте другая подготовка. Импортируйте исправленный набор в отдельный проект, сохранив предыдущие данные.')
 records=[]
 if not current:
  sample=dict(frozen=True,freeze_id=sample_id,selected=selected,imported_owner_selection=True,source_selection_sha256=v['selection_sha256'],scientific_qualification=False)
  records.extend([('sample','current',sample),('sample_version',sample_id,sample)])
 tasks=[]
 for s in v['sources']:
  key=s['scene_key'];pm=prepared[key]['manifest'];first=s['targets'][TARGETS[0]]['task']
  if project.get('scene',key) is None:
   records.append(('scene',key,dict(id=key,name=s['scene_name'],file_name=first['file'],file_id=key.split('_S')[0],source_sha256=pm['source_sha256'],
    shape_yx=pm['geometry']['source_shape_yx'],source_z=pm['observed_source_z'],selectors=dict(S=int(key.split('_S')[1])),
    spacing_xyz_um=[pm['geometry']['source_spacing_yx_um'][1],pm['geometry']['source_spacing_yx_um'][0],pm['spacing_z_um']],
    channel_map=pm['native_channel_map'],state='OWNER_CORRECTED_ANNOTATION_INPUT',errors=[dict(code='NATIVE_SOURCE_NOT_IMPORTED')],biological_n_increment=0)))
  records.append(('prepared',key,prepared[key]))
  for target in TARGETS:
   source=s['targets'][target];tid=identity(dict(owner_bundle=result['id'],task=source['task']['id']))
   task=dict(id=tid,scene_key=key,name=s['scene_name']+' · '+target+' · '+('TRAIN' if s['role'] in TRAIN else 'CHECK')+' · Mac исправлено',
    target=target,role=s['role'],source_z=source['task']['source_Z'],sample_id=sample_id,source_sha256=pm['source_sha256'],prepared=prepared[key],
    data_kind='REAL_OBSERVATIONS',annotation_scope='OWNER_ACCEPTED_PRELIMINARY_DEVELOPMENT',owner_snapshot=source,owner_input_path=result['path'])
   records.append(('annotation_task',tid,task));tasks.append(task)
 project.put_many(records)
 references=[];signatures={}
 for task in tasks:
  editor=open_owner_annotation(project,task)
  if task['role'] in CHECK and editor.review.all():references.append(editor.export_reference()['id'])
  signatures[task['id']]=annotation_signature(project,task['id'])
 record=dict(id=result['id'],path=result['path'],at=now(),analysis=result['analysis'],annotation_task_ids=[t['id'] for t in tasks],CHECK_reference_ids=references,
  TRAIN_review_not_invented=True,imported_annotation_signatures=signatures,scientific_qualification=False)
 project.put('owner_data_bundle',record['id'],record);project.set_setting('owner_data_bundle_id',record['id'])
 if not project.setting('real_train_input_manifest',''):project.set_setting('real_train_input_manifest',str(folder/'train_input.json'))
 write_report(project,record)
 return record


def annotation_signature(project,task_id):
 row=project.db.execute('SELECT state FROM annotation_states WHERE id=?',(task_id,)).fetchone()
 if row is None:return None
 value=json.loads(zlib.decompress(row[0]))
 return identity({k:value[k] for k in ('labels','support','review','lineage_hash')})


def readiness(project,record):
 folder=project.directory/record['path'];v=bundle(folder/'bundle.json',verify=False)
 from .freshness import reference_is_current
 current_refs=[key for key in record['CHECK_reference_ids'] if project.get('reference',key) and reference_is_current(project,project.get('reference',key))]
 draft_changes=[key for key,sig in record.get('imported_annotation_signatures',{}).items() if annotation_signature(project,key)!=sig]
 rows=[]
 for path in sorted((project.directory/'training/real_fixed_runs').glob('*/plan.json')):
  try:
   state=read(path.parent/'run.json');compat=training_compatibility(path.parent,v);models=[]
   for target in TARGETS:
    mf=path.parent/target/'model_manifest.json'
    if mf.exists():
     model=read(mf);models.append(dict(target=target,ready=model.get('updates')==2500 and model.get('target')==target,
                                     sha256=model.get('sha256')))
   complete=state['state']=='COMPLETE' and len(models)==3 and all(m['ready'] for m in models)
   rows.append(dict(run_id=path.parent.name,path=str(path.parent.relative_to(project.directory)),state=state['state'],compatible_TRAIN=compat,
    targets=state.get('targets',{}),final_models= models,complete=complete))
  except (OSError,ValueError,KeyError,RouteError) as error:
   rows.append(dict(run_id=path.parent.name,state='UNAVAILABLE',reason=str(error),complete=False))
 compatible=[r for r in rows if r.get('compatible_TRAIN',{}).get('compatible')]
 final=any(r['complete'] for r in compatible)
 model_sets=[]
 # Metadata-only discovery here; the background input barrier verifies all bytes.
 for path in sorted((project.directory/'training/adaptive_runs').glob('*/status.json')):
  try:
   state=read(path);plan=read(path.parent/'launch-plan.json');models_path=state.get('model_set');manifest=Path(project.setting('real_train_input_manifest',''))
   same=plan.get('environment_kind')=='REAL' and manifest.is_file() and plan.get('input_sha256')==file_hash(manifest)
   complete=state.get('state')=='COMPLETE' and bool(models_path) and Path(models_path).is_file() and same
   rows.append(dict(run_id=path.parent.name,path=str(path.parent.relative_to(project.directory)),state=state['state'],training_mode='ADAPTIVE',compatible_TRAIN=dict(compatible=same),complete=complete))
   if complete:model_sets.append(dict(path=models_path,origin='LOCAL_ADAPTIVE',state='AWAITING_BYTE_VERIFICATION'))
  except (OSError,ValueError,KeyError,RouteError):pass
 from .model_return import library
 manifest=folder/'train_input.json';manifest_sha=file_hash(manifest) if manifest.is_file() else None
 for r in library(Path.home()/'.cache/compass-czi63x/remote',project.meta('id')):
  if r['environment_kind']=='REAL' and r['state']=='READY_FOR_APPLICATION' and r.get('training_input',{}).get('input_manifest_sha256')==manifest_sha:
   model_sets.append(dict(path=r['model_set'],origin='VERIFIED_REMOTE_RETURN',state='READY_FOR_INPUT_BARRIER'))
 final=final or bool(model_sets)
 # GT is connected now. Scientific inference/metric execution remains gated
 # by a complete final model and an independently pinned O15/P09 profile.
 check_state=('AWAITING_UPDATED_ANNOTATION_BUNDLE' if draft_changes else 'AWAITING_CURRENT_CHECK_REFERENCES' if len(current_refs)!=12 else
  'READY_FOR_COMPARISON_INPUT_BARRIER' if model_sets else
  'AWAITING_FROZEN_INFERENCE_PROFILE' if final else 'AWAITING_FINAL_TRAINING_MODEL')
 return dict(schema='czi-route.real-data-readiness/1',bundle_id=record['id'],TRAIN_stacks=2,CHECK_stacks=4,
  CHECK_references=len(current_refs),CHECK_frozen_history=len(record['CHECK_reference_ids']),draft_changes=draft_changes,expected_CHECK_references=12,runs=rows,
  CHECK_state=check_state,CHECK_metrics=None,model_sets=model_sets,reason='A/B/C: финальные модели fixed50 или adaptive, точный TRAIN-профиль, актуальные GT и квалифицированный 3D GPU-маршрут.',
  CHECK_tuning_allowed=False,scientific_qualification=False)


def write_report(project,record):
 status=readiness(project,record);folder=project.directory/record['path'];rows=record['analysis']['rows']
 atomic_json(folder/'workflow_report.json',dict(analysis=record['analysis'],readiness=status))
 esc=html.escape
 text='<!doctype html><meta charset="utf-8"><title>Реальные TRAIN/CHECK</title><style>body{font:16px sans-serif;max-width:1100px;margin:30px auto}td,th{padding:7px;border:1px solid #ccd}table{border-collapse:collapse}</style>'
 text+='<h1>Два TRAIN и четыре CHECK</h1><p>Исправленные current snapshots Mac. 3D ID, source-Z, unknown и фактические review flags сохранены. Biological n=1.</p>'
 labels={'AWAITING_UPDATED_ANNOTATION_BUNDLE':'есть новые правки аннотаций','READY_FOR_COMPARISON_INPUT_BARRIER':'модели обнаружены; можно подготовить A/B/C во вкладке сервера 5','AWAITING_CURRENT_CHECK_REFERENCES':'нужны актуальные CHECK-эталоны','AWAITING_FROZEN_INFERENCE_PROFILE':'ожидается закреплённый профиль полного 3D-применения','AWAITING_FINAL_TRAINING_MODEL':'ожидаются финальные модели fixed50 или adaptive'}
 text+='<p>CHECK: '+esc(labels.get(status['CHECK_state'],'состояние требует уточнения'))+'. Метрики: не рассчитаны. CHECK не выбирает обработку, дозу или веса.</p><table><tr><th>Стек</th><th>Роль</th><th>Канал</th><th>Число ID</th><th>Просмотрено</th><th>Неизв. пикс.</th><th>Разрывы Z / несвязность26</th></tr>'
 for row in rows:
  cells=[row['scene_name'],'TRAIN' if row['role'] in TRAIN else 'CHECK',{'488_soma':'AF488','647_soma':'AF647','DAPI_nucleus':'DAPI'}[row['target']],str(row['IDs']),str(row['reviewed_planes'])+'/9',str(row['unknown_voxels']),str(row['gapped_Z_IDs'])+' / '+str(row['disconnected_26_IDs'])]
  text+='<tr>'+''.join('<td>'+esc(x)+'</td>' for x in cells)+'</tr>'
 text+='</table><p>Флаги не исправляют и не исключают объекты. Model-assisted происхождение и scientific qualification NOT_ESTABLISHED сохранены.</p>'
 atomic_bytes(folder/'workflow_report.html',text.encode())
 return dict(status=status,json_path=str(folder/'workflow_report.json'),html_path=str(folder/'workflow_report.html'))


def sample_for_display(project,sample):
 """Enrich only a UI copy from the pinned parent; frozen membership stays byte stable."""
 if not sample or not sample.get('imported_owner_selection'):return sample
 key=project.setting('owner_data_bundle_id','');record=project.get('owner_data_bundle',key)
 if not record:return dict(sample,state='OWNER_IMPORTED_SELECTION')
 folder=project.directory/record['path'];v=bundle(folder/'bundle.json',verify=False)
 from .real_data import checked
 selection=read(checked(folder,v['files']['source/selection.json']))
 original={row['scene_key']:row for row in selection['selected']}
 selected=[dict(original[row['scene_key']],**row) for row in sample['selected']]
 return dict(sample,state='OWNER_IMPORTED_SELECTION',selected=selected,candidate_count=selection.get('candidate_count'))
