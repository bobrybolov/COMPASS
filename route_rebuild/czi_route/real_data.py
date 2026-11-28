"""Versioned corrected Mac data. This adapter never imports a Mac program.

TRAIN/CHECK membership is checked against the pinned accepted task document
before any image/mask is opened. Current snapshots preserve acquired 3D IDs.
"""
from __future__ import annotations
import hashlib,json,shutil,uuid
from pathlib import Path
import numpy as np
import tifffile
from scipy import ndimage as ndi
from .core import RouteError,TARGETS,atomic_json,file_hash,identity,check_cancel
from .data_import import ACCEPTED_TASKS,ACCEPTED_FREEZE
from .geometry import physical_grid

SCHEMA='czi-route.corrected-mac-roster/1'
TRAIN=('TRAIN','TRAIN_DEVELOPMENT')
CHECK=('CHECK','CHECK_DEVELOPMENT')

def read(p):return json.loads(Path(p).read_text())

def checked(root,row):
 root=Path(root).resolve();p=(root/row['file']).resolve()
 if not p.is_relative_to(root) or not p.is_file() or file_hash(p)!=row['sha256'] or p.stat().st_size!=row['bytes']:
  raise RouteError('OWNER_DATA_CHANGED','Файл исправленного набора отсутствует, изменён или выходит за его папку.')
 return p

def protocol_identity():
 root=Path(__file__).with_name('spec');manifest=read(root/'REAL_GT_SOURCE_MANIFEST.json')
 for row in manifest['sources']:
  p=(root/row['path']).resolve()
  if not p.is_relative_to(root.resolve()) or file_hash(p)!=row['sha256']:
   raise RouteError('OWNER_GT_PROTOCOL_CHANGED','Изменён закреплённый контракт исправленных GT.')
 return identity(manifest)

def bundle(path,verify=True):
 protocol_identity();path=Path(path).resolve();v=read(path)
 if v.get('schema')!=SCHEMA or v.get('biological_n')!=1 or v.get('tasks_sha256')!=ACCEPTED_TASKS or v.get('selection_sha256')!=ACCEPTED_FREEZE:
  raise RouteError('OWNER_DATA_SCHEMA','Нужен исправленный набор принятого состава: два TRAIN и четыре CHECK.')
 files=v['files'];tasks_path=checked(path.parent,files['source/tasks.json']);selection_path=checked(path.parent,files['source/selection.json'])
 if file_hash(tasks_path)!=ACCEPTED_TASKS or file_hash(selection_path)!=ACCEPTED_FREEZE:
  raise RouteError('OWNER_DATA_ROSTER','Изменён исходный принятый состав.')
 expected={t['id']:t for t in read(tasks_path)['tasks']};seen=[];sources=v['sources']
 if len(sources)!=6 or len({s['scene_key'] for s in sources})!=6:
  raise RouteError('OWNER_DATA_ROSTER','Ожидаются шесть разных исходных сцен.')
 for s in sources:
  if set(s['targets'])!=set(TARGETS):raise RouteError('OWNER_DATA_TARGETS','В каждой сцене нужны три канала.')
  for t,row in s['targets'].items():
   task=row['task'];seen.append(task['id'])
   if (task!=expected.get(task['id']) or task['role']!=s['role'] or task['scene_key']!=s['scene_key']
       or task['scene_name']!=s['scene_name'] or task['target']!=t or task['channel_index']!=TARGETS.index(t)):
    raise RouteError('OWNER_DATA_MEMBERSHIP','Нельзя менять роль, сцену, канал или геометрию принятого задания.')
   for descriptor in (row['current'],row['snapshot'],row['id_counter'],s['W'],s['V'],s['context_W'],s['preparation_manifest']):
    if files.get(descriptor['file'])!=descriptor:raise RouteError('OWNER_DATA_DESCRIPTOR','Ссылка отсутствует в полном реестре файлов.')
   if s['role'] in CHECK and not row.get('releases'):
    raise RouteError('OWNER_CHECK_RELEASE_REQUIRED','Для CHECK нужен сохранённый GT release, совпадающий с current snapshot.')
   for release in row.get('releases',[]):
    for descriptor in [release['manifest'],*release['files'].values()]:
     if files.get(descriptor['file'])!=descriptor:raise RouteError('OWNER_DATA_DESCRIPTOR','GT release отсутствует в реестре файлов.')
   if s['W']['sha256']!=task['working_sha256'] or s['V']['sha256']!=task['view_sha256']:
    raise RouteError('OWNER_DATA_IMAGE_BINDING','Изображения не соответствуют принятому заданию.')
   context=next(x for x in task['context_artifacts'] if x['role']=='W')
   if s['context_W']['sha256']!=context['sha256']:
    raise RouteError('OWNER_DATA_CONTEXT_BINDING','Не совпал observed W-контекст.')
 if len(seen)!=18 or set(seen)!=set(expected):raise RouteError('OWNER_DATA_ROSTER','Пропущены или повторены задания.')
 if sum(s['role'] in TRAIN for s in sources)!=2 or sum(s['role'] in CHECK for s in sources)!=4:
  raise RouteError('OWNER_DATA_SPLIT','Два TRAIN и четыре CHECK должны остаться раздельными.')
 if verify:
  for row in files.values():checked(path.parent,row)
 return v

def masks(root,source,target):
 row=source['targets'][target];task=row['task'];cur=read(checked(root,row['current']))
 binding={k:task[k] for k in ('id','working_sha256','view_sha256','initial_labels_sha256','source_Z','spacing_zyx_um')}
 expected=hashlib.sha256((json.dumps(binding,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()).hexdigest()
 if cur['binding']!=expected or cur['snapshot']['sha256']!=row['snapshot']['sha256']:
  raise RouteError('OWNER_SNAPSHOT_BINDING','Current snapshot относится к другому заданию или W.')
 with np.load(checked(root,row['snapshot']),allow_pickle=False) as f:labels,unknown,review=[f[k] for k in ('labels','unknown','reviewed')]
 if (labels.shape!=(9,512,512) or labels.dtype!=np.uint32 or unknown.shape!=labels.shape or unknown.dtype!=bool
     or review.shape!=(9,) or review.dtype!=bool or review.tolist()!=cur['reviewed']):
  raise RouteError('OWNER_MASK_GRID','Нужны исходные uint32 ZYX labels и отдельные bool unknown/reviewed.')
 counter=read(checked(root,row['id_counter']))['highwater']
 if type(counter) is not int or counter<int(labels.max()) or counter>2**32-1:
  raise RouteError('OWNER_ID_COUNTER','Некорректен исходный highwater устойчивых ID.')
 return labels,(~unknown).astype(np.uint8),review,dict(cur,source_ID_highwater=counter)

def verify_releases(root,source,target,labels,support,review,current):
 row=source['targets'][target];verified=[]
 for release in row.get('releases',[]):
  manifest=read(checked(root,release['manifest']))
  if (manifest.get('schema')!='czi63x-local-human-reference/1' or manifest.get('class_')!='HUMAN_CORRECTED_MODEL_ASSISTED_REFERENCE'
      or manifest['task']!=row['task'] or manifest['snapshot']['sha256']!=row['snapshot']['sha256'] or manifest['binding']!=current['binding']):
   raise RouteError('OWNER_RELEASE_BINDING','GT release не соответствует текущей задаче и маске.')
  for name,digest in manifest['files'].items():
   if release['files'].get(name,{}).get('sha256')!=digest:raise RouteError('OWNER_RELEASE_FILES','Нарушены хэши GT release.')
  for name,expected in [('labels.ome.tif',labels),('valid_support.ome.tif',support)]:
   with tifffile.TiffFile(checked(root,release['files'][name])) as f:
    if f.series[0].axes!='ZYX':raise RouteError('OWNER_RELEASE_AXES','GT release должен иметь оси ZYX.')
    array=f.asarray()
   if array.dtype!=expected.dtype or not np.array_equal(array,expected):
    raise RouteError('OWNER_RELEASE_ARRAY_CHANGED','GT release и current snapshot содержат разные массивы.')
  rv=read(checked(root,release['files']['review.json']))
  if rv['reviewed']!=review.tolist() or rv['unknown_pixels_per_plane']!=[int((plane==0).sum()) for plane in support]:
   raise RouteError('OWNER_RELEASE_REVIEW','GT release имеет другой review/support.')
  verified.append(release['manifest']['sha256'])
 return verified


def images(root,source):
 arrays=[]
 for name in ('W','V','context_W'):
  with tifffile.TiffFile(checked(root,source[name])) as f:
   if f.series[0].axes!='CZYX':raise RouteError('OWNER_IMAGE_AXES','Вход должен явно иметь оси CZYX.')
   arrays.append(f.asarray())
 w,v,context=arrays;prep=read(checked(root,source['preparation_manifest']));item=prep['source_item']
 task=source['targets'][TARGETS[0]]['task'];observed=item['observed_source_z_0based'];z=task['source_Z']
 if (item['scene_key']!=source['scene_key'] or item['output_spacing_zyx_um']!=task['spacing_zyx_um']
     or w.shape!=(3,9,512,512) or v.shape!=w.shape or context.shape!=(3,len(observed),512,512)
     or not all(np.isfinite(x).all() for x in arrays) or v.min()<0 or v.max()>1
     or not set(z)<=set(observed)):
  raise RouteError('OWNER_IMAGE_GRID','Изображения и физическая геометрия не соответствуют принятому core.')
 idx=[observed.index(k) for k in z]
 if not np.array_equal(w,context[:,idx]):raise RouteError('OWNER_CONTEXT_CORE','W core должен точно совпадать с observed-контекстом.')
 return w,v,prep

def summarize(labels,support,review):
 ids=np.unique(labels);ids=ids[ids!=0];gaps=0;disconnected=0
 for ident in ids:
  loc=np.argwhere(labels==ident);lo=loc.min(0);hi=loc.max(0)+1;zs=np.unique(loc[:,0])
  gaps+=int(bool(len(zs)>1 and np.any(np.diff(zs)>1)))
  crop=labels[tuple(slice(int(a),int(b)) for a,b in zip(lo,hi))]==ident
  disconnected+=int(ndi.label(crop,np.ones((3,3,3),bool))[1]>1)
 return dict(IDs=len(ids),YX_profiles=sum(len(np.unique(p[p>0])) for p in labels),foreground_voxels=int(np.count_nonzero(labels)),
  unknown_voxels=int(np.count_nonzero(support==0)),foreground_under_unknown=int(np.count_nonzero((labels>0)&(support==0))),
  reviewed_planes=int(np.count_nonzero(review)),expected_planes=len(review),gapped_Z_IDs=gaps,disconnected_26_IDs=disconnected,
  labels_array_sha256=hashlib.sha256(np.ascontiguousarray(labels).tobytes()).hexdigest())

def training_projection(v):
 """Metadata-only allowlist projection: no CHECK descriptor crosses this boundary."""
 sources=[s for s in v['sources'] if s['role'] in TRAIN];prefixes=[]
 for s in sources:
  prefixes.extend(['images/'+s['scene_key']+'/', 'contexts/'+s['scene_key']+'/'])
  prefixes.extend('annotations/'+r['task']['id']+'/' for r in s['targets'].values())
 files={n:d for n,d in v['files'].items() if any(n.startswith(prefix) for prefix in prefixes)}
 return dict(schema='czi-route.corrected-mac-train-input/1',input_class='OWNER_SUPPLIED_CORRECTED_TRAIN',owner_completion='USER_STATED',
  owner_training_authorization='DIRECT_REQUEST_2026_11_02_FIXED_50_EPOCH',biological_n=1,CHECK_arrays_read=0,
  Mac_program_executed=False,sources=sources,files=files,review_flags_policy='PRESERVE_ACTUAL_FLAGS_NO_AUTOMATIC_HUMAN_REVIEW_ACCEPTANCE')

def training_compatibility(directory,v):
 plan=read(Path(directory)/'plan.json');old=read(plan['input_manifest']);new=training_projection(v);rows=[]
 for s in old['sources']:
  match=next((q for q in new['sources'] if q['scene_key']==s['scene_key']),None)
  for target in TARGETS:
   same=bool(match and all(s[k]['sha256']==match[k]['sha256'] for k in ('W','context_W','preparation_manifest'))
    and s['targets'][target]['snapshot']['sha256']==match['targets'][target]['snapshot']['sha256']
    and s['targets'][target]['task']==match['targets'][target]['task'])
   rows.append(dict(source=s['scene_key'],target=target,unchanged=same))
 return dict(compatible=all(r['unchanged'] for r in rows),rows=rows,existing_run_inputs_modified=False,CHECK_training_arrays=0)

def stage(project,input_path,cancel=None,progress=None):
 """Immutable file work only; SQLite changes are accepted on the GUI thread."""
 input_path=Path(input_path).resolve();v=bundle(input_path);digest=file_hash(input_path)
 folder=project.directory/'owner_inputs'/digest
 if not folder.exists():
  temporary=folder.with_name('.copy-'+digest+'-'+str(uuid.uuid4()));temporary.mkdir(parents=True,exist_ok=False)
  for i,row in enumerate(v['files'].values()):
   check_cancel(cancel);src=checked(input_path.parent,row);dst=temporary/row['file'];dst.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(src,dst)
   if file_hash(dst)!=row['sha256']:raise RouteError('OWNER_COPY_FAILED','Копия данных не прошла проверку.')
  shutil.copyfile(input_path,temporary/'bundle.json');temporary.replace(folder)
 v=bundle(folder/'bundle.json');rows=[];prepared=[];selection=read(folder/'source/selection.json')
 for i,s in enumerate(v['sources']):
  check_cancel(cancel);w,display,prep=images(folder,s);item=prep['source_item'];task=s['targets'][TARGETS[0]]['task']
  selected=next(r for r in selection['selected'] if r['scene_key']==s['scene_key'])
  if prep['source_file_sha256']!=selected['source_unit']:
   raise RouteError('OWNER_RAW_SOURCE_BINDING','Подготовка относится к другому исходному CZI.')
  geometry=physical_grid(tuple(item['native_shape_zyx'][1:]),tuple(item['native_spacing_zyx_um'][1:]))
  manifest=dict(schema='czi-route.prepared/1',scene_key=s['scene_key'],source_sha256=prep['source_file_sha256'],source_z=task['source_Z'],core_source_z=task['source_Z'],
   spacing_z_um=task['spacing_zyx_um'][0],geometry=geometry,scientific_qualification=False,scope='OWNER_ACCEPTED_PRELIMINARY_DEVELOPMENT',
   current_use='OWNER_CORRECTED_MAC_DATA',owner_bundle_sha256=digest,external_preparation_identity=prep['identity'],initial_prediction_model_sha256=None,
   data_kind='REAL_OBSERVATIONS',native_channel_map={r['semantic_target']:r['native_channel_index'] for r in item['channels']},observed_source_z=item['observed_source_z_0based'],imported_W_sha256=s['W']['sha256'],imported_V_sha256=s['V']['sha256'])
  data={prefix+'_'+t:array[ci] for ci,t in enumerate(TARGETS) for prefix,array in [('W',w),('V',display)]}
  artifact=project.save_arrays(data,manifest);prepared.append(dict(scene_key=s['scene_key'],manifest=manifest,artifact=artifact))
  for target in TARGETS:
   labels,support,review,current=masks(folder,s,target);stats=summarize(labels,support,review)
   verified_releases=verify_releases(folder,s,target,labels,support,review,current)
   rows.append(dict(scene_key=s['scene_key'],scene_name=s['scene_name'],target=target,role=s['role'],source_z=task['source_Z'],spacing_zyx_um=task['spacing_zyx_um'],
    snapshot_sha256=s['targets'][target]['snapshot']['sha256'],source_ID_highwater=current['source_ID_highwater'],verified_Mac_GT_releases=verified_releases,sequence=current['sequence'],owner_completion='USER_STATED',
    reference_class='OWNER_REVIEWED_MODEL_ASSISTED_CHECK' if s['role'] in CHECK and review.all() else ('OWNER_SUPPLIED_CORRECTED_TRAIN' if s['role'] in TRAIN else 'OWNER_SUPPLIED_CORRECTED_CHECK'),
    scientific_qualification=False,**stats))
  if progress:progress(i+1,6,'Проверены исправленные маски и W/V: '+s['scene_name'])
 analysis=dict(schema='czi-route.owner-data-audit/1',bundle_sha256=digest,biological_n=1,rows=rows,
  TRAIN_stacks=2,CHECK_stacks=4,TRAIN_masks=6,CHECK_masks=12,quality_metrics=None,
  CHECK_use='POST_TRAINING_EVALUATION_ONLY',scientific_qualification=False)
 atomic_json(folder/'analysis.json',analysis);atomic_json(folder/'train_input.json',training_projection(v))
 return dict(id=digest,path=str(folder.relative_to(project.directory)),prepared=prepared,analysis=analysis,selection=selection)
