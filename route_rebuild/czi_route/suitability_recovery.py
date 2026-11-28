"""Resumable C-only replay of an immutable, completed remote FULL8 batch.

The parent workspace is read-only. Each new unit has a hash-checked commit;
resuming reuses committed units and never overwrites the parent experiment.
"""
from pathlib import Path
import argparse,copy,hashlib,json,os,sqlite3,time,sys,importlib.metadata,traceback
from concurrent.futures import ProcessPoolExecutor,as_completed
import numpy as np
from scipy import ndimage

from .core import TARGETS,MODEL_SHA256,RouteError,atomic_json,file_hash,identity
from .remote_contracts import read_json,require
from .compact_nominations import profile,nominate_plane
from .contrast_recovery import contrast_from_label
from .geometry import map_labels
from .czi import read_scene,source_identity
from .rating import calculate_component_package
from .scoring_requirements import numeric_completeness


def recovery_identity():
    base=Path(__file__).parent
    names=['suitability_recovery.py','compact_nominations.py','contrast_recovery.py','geometry.py','windowing.py','rating.py','czi.py','core.py']
    return dict(code={name:file_hash(base/name) for name in names},python=sys.version.split()[0],
                packages={name:importlib.metadata.version(name) for name in ['numpy','scipy','scikit-image','aicspylibczi']})


def database(root):
    d=sqlite3.connect((Path(root)/'workspace.sqlite3').resolve().as_uri()+'?mode=ro',uri=True)
    d.row_factory=sqlite3.Row
    return d


def prepare(parent,batch,directory):
    parent=Path(parent).resolve();directory=Path(directory).resolve()
    require(not directory.is_relative_to(parent),'RECOVERY_ISOLATION','Новый расчёт должен храниться вне исходного workspace.')
    directory.mkdir(parents=True,exist_ok=True)
    require(not (directory/'plan.json').exists(),'RECOVERY_PLAN_EXISTS','План уже закреплён; используйте run для продолжения.')
    workspace=parent/'workspace'
    with database(workspace) as d:
        row=d.execute('SELECT * FROM batches WHERE id=?',(batch,)).fetchone()
        require(row is not None and row['state']=='SUCCEEDED','RECOVERY_PARENT','Нужен завершённый parent FULL8 batch.')
        require(not d.execute("SELECT 1 FROM jobs WHERE state IN ('RUNNING','LAUNCHING','QUEUED','PAUSING','CANCELLING','OUTCOME_UNKNOWN') LIMIT 1").fetchone(),'RECOVERY_WRITER_ACTIVE','Есть незавершённая серверная работа.')
        spec,result=json.loads(row['spec']),json.loads(row['result'])
        require(spec['operation']=='SUITABILITY_RANK3' and spec['environment_kind']=='REAL')
        rows=d.execute('SELECT * FROM batch_units WHERE batch=? ORDER BY ordinal',(batch,)).fetchall()
    require(len(rows)==result['expected_units'] and all(r['state']=='DONE' for r in rows))
    caches={}
    for p in (workspace/'jobs').glob('*/units/*/scoring/0'):caches.setdefault(p.parent.parent.name,[]).append(p)
    sources={};units=[]
    for row in rows:
        definition,done=json.loads(row['definition']),json.loads(row['result']);key=row['key']
        require(len(definition['request']['cases'])==1)
        case=definition['request']['cases'][0];scene=case['scene']
        require(all(s['scene_key']==scene['id'] and s['source_sha256']==scene['source_sha256'] and s['model_sha256']==MODEL_SHA256 for s in done['component_package']['scenes']))
        objects=[a for a in done['artifacts'] if Path(a['name']).name=='components.json'];require(len(objects)==1)
        sha=objects[0]['sha256'];components=workspace/'objects'/sha
        require(file_hash(components)==sha and read_json(components)==done['component_package'],'RECOVERY_COMPONENT_PARENT','Не совпали исходные компоненты.')
        first=done['component_package']['scenes'][0];name=first['target']+'-'+str(scene['source_z'][0])+'.json'
        candidates=[]
        for p in caches.get(key,[]):
            if (p/name).is_file() and read_json(p/name).get('plane')==first['planes'][0] and all((p/(t+'-'+str(z)+'.json')).is_file() for t in TARGETS for z in scene['source_z']):candidates.append(p)
        require(candidates,'RECOVERY_FULL8_CACHE','Нет целого оригинального cache для сцены.',scene_id=scene['id'])
        cache=sorted(candidates)[0];source=definition['files'][case['file_path']]
        require(source==case['file']['content_sha256']==scene['source_sha256'])
        if source not in sources:
            raw=workspace/'objects'/source;require(file_hash(raw)==source,'SOURCE_HASH_CHANGED','Изменился raw CZI.')
            sources[source]=dict(path=str(raw),identity=source_identity(raw))
        units.append(dict(key=key,ordinal=row['ordinal'],case=case,components=str(components),components_sha256=sha,
                          cache=str(cache),cache_identity=read_json(cache/name)['identity']))
    frozen=dict(schema='czi-route.suitability-recovery-plan/1',parent=str(parent),directory=str(directory),
        parent_batch_id=batch,parent_project_id=spec['project_id'],parent_source_hash=spec['source_hash'],
        parent_result_sha256=identity(result),server_identity=read_json(workspace/'identity.json'),
        parent_report=[a for a in result['artifacts'] if a['name']=='batch-report.json'],
        profile=profile(),profile_sha256=identity(profile()),sources=sources,units=units,expected_units=len(units),
        raw_window=dict(weight=2/3,band=.02,omitted_scale=None,object_evidence=None,sensitivity=True),execution_identity=recovery_identity(),
        scientific_qualification=False,CHECK_arrays_read=0,GT_arrays_read=0)
    atomic_json(directory/'plan.json',frozen);return frozen


def checked_commit(folder,plan_sha):
    path=folder/'commit.json'
    if not path.is_file():return None
    value=read_json(path);require(value['plan_sha256']==plan_sha,'RECOVERY_GENERATION_CHANGED','Commit другой ревизии.')
    for name,item in value['files'].items():
        p=folder/name
        require(p.is_file() and p.stat().st_size==item['size_bytes'] and file_hash(p)==item['sha256'],'RECOVERY_COMMIT_CHANGED','Изменился готовый результат.',file=str(p))
    return value


def recover_unit(plan,unit):
    started=time.time();plan_sha=identity(plan);folder=Path(plan['directory'])/'units'/unit['key']
    if checked_commit(folder,plan_sha):return dict(key=unit['key'],reused=True,seconds=0.)
    folder.mkdir(parents=True,exist_ok=True)
    def progress(**values):atomic_json(folder/'progress.json',dict(at=time.time(),plan_sha256=plan_sha,**values))
    case=unit['case'];scene=case['scene'];source=plan['sources'][scene['source_sha256']]
    require(source_identity(Path(source['path']))==source['identity'],'SOURCE_LOCATOR_CHANGED','Raw изменился после preflight.')
    file=dict(case['file'],path=source['path'],identity=source['identity'])
    require(file_hash(Path(unit['components']))==unit['components_sha256'])
    original=read_json(unit['components']);package=copy.deepcopy(original)
    progress(stage='READ_NATIVE_RAW');arrays=read_scene(file,scene,maximum_bytes=1024**3)
    sx,sy,dz=scene['spacing_xyz_um'];cache=Path(unit['cache']);nominations={};diagnostics={}
    for target in TARGETS:
        masks=[];planes=[]
        bounds=np.percentile(arrays[target].astype(np.float64),[1,99.8],method='linear')
        working=case['profile']['targets'][target]['working_spacing_um']
        for zi,image in enumerate(arrays[target]):
            progress(stage='INDEPENDENT_LOG_NOMINATIONS',target=target,source_z=scene['source_z'][zi])
            mask,info=nominate_plane(image,(sy,sx),plan['profile'],target=target,working_spacing_um=working,normalization_bounds=bounds);masks.append(mask.astype(np.uint8));planes.append(info)
        nominations[target]=np.stack(masks)
        p=folder/('nominations_'+target+'.npz');temp=p.with_suffix('.writing.npz')
        regions=np.asarray([[z,*region] for z,plane in zip(scene['source_z'],planes) for region in plane['regions_yxryrx']],dtype=np.float64).reshape(-1,5)
        np.savez_compressed(temp,masks=nominations[target],regions_z_yxryrx=regions,source_z=np.asarray(scene['source_z']),scene_id=np.asarray(scene['id']),source_sha256=np.asarray(scene['source_sha256']),target=np.asarray(target),profile_sha256=np.asarray(plan['profile_sha256']))
        with temp.open('rb') as stream:os.fsync(stream.fileno())
        temp.replace(p)
        diagnostics[target]=dict(path=p.name,sha256=file_hash(p),planes=planes)
    from .windowing import measure_stacks,select_window
    progress(stage='RAW_Z_WINDOW');metrics=measure_stacks(arrays,(sy,sx),scene['source_z'],scene['focus_positions'],dz)
    window=select_window(metrics,**plan['raw_window'])
    window.update(scene_key=scene['id'],source_sha256=scene['source_sha256'],metrics=metrics,
                  selection_inputs='RAW_ONLY_NO_OBJECT_SCORES_NO_GT_NO_CHECK',scientific_qualification=False)
    for old,new in zip(original['scenes'],package['scenes']):
        target=old['target'];baselines=[]
        require([p['source_z'] for p in old['planes']]==scene['source_z'])
        for zi,(old_plane,new_plane) in enumerate(zip(old['planes'],new['planes'])):
            progress(stage='NATIVE_C_ONLY',target=target,source_z=old_plane['source_z'])
            name=target+'-'+str(old_plane['source_z']);meta=read_json(cache/(name+'.json'));path=cache/(name+'.npz')
            require(meta['identity']==unit['cache_identity'] and meta['plane']==old_plane and file_hash(path)==meta['sha256'],'RECOVERY_CACHE_CHANGED','FULL8 cache не совпал с parent результатом.')
            with np.load(path,allow_pickle=False) as a:baseline=a['baseline']
            require(baseline.dtype==np.uint32 and baseline.ndim==2,'RECOVERY_CACHE_LABELS','Некорректные baseline labels.')
            baselines.append(baseline)
            native,_=map_labels(baseline,tuple(scene['shape_yx']));boxes=ndimage.find_objects(native)
            for old_object,new_object in zip(old_plane['objects'],new_plane['objects']):
                id_=old_object['id'];box=boxes[id_-1] if id_<=len(boxes) else None
                c=contrast_from_label(arrays[target][zi],native,id_,diagnostics[target]['planes'][zi],(sy,sx),box)
                new_object['C']=c['C'];new_object.setdefault('reasons',{}).pop('C',None);new_object['reasons'].update(c['reasons'])
                raw=new_object.setdefault('raw_measurements',{});raw.update({k:v for k,v in c.items() if k!='reasons'})
                raw.setdefault('reasons',{}).pop('C',None);raw['reasons'].update(c['reasons'])
                raw['compact_nomination_sha256']=diagnostics[target]['sha256']
                require(all(old_object.get(k)==new_object.get(k) for k in ['id','S','B','D','stability']),'RECOVERY_SBD_CHANGED','Восстановление C изменило исходные S/B/D.')
            require(len(old_plane['objects'])==len(new_plane['objects']))
        require(hashlib.sha256(np.stack(baselines).tobytes()).hexdigest()==old['candidate_hash'],'RECOVERY_CANDIDATES_CHANGED','Кэш не подтверждает исходный candidate hash.')
        new.update(parent_profile_id=old['profile_id'],profile_id=old['profile_id']+'__C_LOG_0_2',
                   contrast_profile_sha256=plan['profile_sha256'],compact_nomination_sha256=diagnostics[target]['sha256'],
                   parent_components_sha256=unit['components_sha256'],core_source_z=window['source_z'],
                   admission='PRELIMINARY_UNQUALIFIED',scientific_qualification=False)
    package.update(recovery=dict(plan_sha256=plan_sha,parent_components_sha256=unit['components_sha256'],
        profile_sha256=plan['profile_sha256'],SBD_unchanged=True,candidate_hashes_unchanged=True,GT_arrays_read=0,CHECK_arrays_read=0))
    atomic_json(folder/'components.json',package);atomic_json(folder/'window.json',window)
    atomic_json(folder/'nominations.json',dict(scene_id=scene['id'],source_sha256=scene['source_sha256'],profile_sha256=plan['profile_sha256'],targets=diagnostics,scientific_qualification=False))
    atomic_json(folder/'rating.json',calculate_component_package(package))
    names=['components.json','window.json','nominations.json','rating.json']+['nominations_'+t+'.npz' for t in TARGETS]
    commit=dict(schema='czi-route.suitability-recovery-commit/1',plan_sha256=plan_sha,key=unit['key'],scene_id=scene['id'],
                seconds=time.time()-started,committed_at=time.time(),files={n:dict(sha256=file_hash(folder/n),size_bytes=(folder/n).stat().st_size) for n in names})
    atomic_json(folder/'commit.json',commit)
    return dict(key=unit['key'],reused=False,seconds=commit['seconds'])


def run(directory,workers=8,limit=None):
    directory=Path(directory).resolve();plan=read_json(directory/'plan.json');sha=identity(plan)
    require(plan['directory']==str(directory) and plan['profile_sha256']==identity(profile()) and plan['profile']==profile())
    require(plan['execution_identity']==recovery_identity(),'RECOVERY_EXECUTION_CHANGED','Изменились код или библиотеки закреплённого расчёта.')
    selected=plan['units'][:limit] if limit else plan['units'];started=time.time();done=[];errors=[]
    def status(state):
        value=dict(schema='czi-route.suitability-recovery-status/1',state=state,plan_sha256=sha,expected_units=plan['expected_units'],
                   selected_units=len(selected),completed=len(done),failed=len(errors),errors=errors,units=done,
                   started_at=started,at=time.time(),elapsed_seconds=time.time()-started,workers=workers,scientific_qualification=False)
        atomic_json(directory/('pilot-status.json' if limit else 'status.json'),value)
    status('RUNNING')
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures={pool.submit(recover_unit,plan,u):u for u in selected}
        for future in as_completed(futures):
            unit=futures[future]
            try:done.append(future.result())
            except Exception as error:errors.append(dict(key=unit['key'],scene_id=unit['case']['scene']['id'],code=getattr(error,'code',type(error).__name__),message=str(error),traceback=traceback.format_exc()))
            status('RUNNING')
    if errors:status('PARTIAL');return 1
    if limit:status('PILOT_COMPLETE');return 0
    scenes=[];windows=[];files={}
    for unit in plan['units']:
        folder=directory/'units'/unit['key'];commit=checked_commit(folder,sha);require(commit is not None)
        scenes.extend(read_json(folder/'components.json')['scenes']);windows.append(read_json(folder/'window.json'))
        for name in [*commit['files'],'commit.json']:
            p=folder/name;files[str(p.relative_to(directory))]=dict(sha256=file_hash(p),size_bytes=p.stat().st_size)
    package=dict(schema='czi-route.components/1',scenes=scenes)
    rating=calculate_component_package(package)
    numeric=numeric_completeness(rating['rows'],3*plan['expected_units'])
    require(numeric['objects_missing_nomination_evidence']==0,'RECOVERY_INPUTS_INCOMPLETE','Остались объекты без nomination evidence.')
    report=dict(schema='czi-route.suitability-recovery-result/1',parent_batch_id=plan['parent_batch_id'],plan_sha256=sha,
                profile_sha256=plan['profile_sha256'],expected_units=plan['expected_units'],completed_units=len(done),
                rating_completeness=numeric,SBD_unchanged=True,candidate_hashes_unchanged=True,
                scientific_qualification=False,GT_arrays_read=0,CHECK_arrays_read=0)
    for name,value in [('components.json',package),('rating.json',rating),('windows.json',dict(schema='czi-route.raw-windows/1',windows=windows)),('report.json',report),('profile.json',plan['profile'])]:atomic_json(directory/name,value)
    for name in ['plan.json','components.json','rating.json','windows.json','report.json','profile.json']:
        p=directory/name;files[name]=dict(sha256=file_hash(p),size_bytes=p.stat().st_size)
    atomic_json(directory/'RESULT_MANIFEST.json',dict(schema='czi-route.suitability-recovery-manifest/1',plan_sha256=sha,
        expected_units=plan['expected_units'],completed_units=len(done),files=files,total_bytes=sum(v['size_bytes'] for v in files.values()),scientific_qualification=False))
    status('COMPLETE');return 0


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['prepare','run']);p.add_argument('--directory',type=Path,required=True)
    p.add_argument('--parent',type=Path);p.add_argument('--batch');p.add_argument('--workers',type=int,default=8);p.add_argument('--limit',type=int)
    a=p.parse_args()
    if a.action=='prepare':prepare(a.parent,a.batch,a.directory);return 0
    require(1<=a.workers<=16 and (a.limit is None or a.limit>0));return run(a.directory,a.workers,a.limit)


if __name__=='__main__':raise SystemExit(main())
