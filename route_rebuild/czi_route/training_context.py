"""Separate image-only P05 contexts for the two frozen TRAIN sources.

Never updates annotation W/GT or accepts CHECK inputs. The resulting working
images support an O06 pilot; their presence does not choose Omega_norm.
"""
from __future__ import annotations

import io,json,os,uuid
from pathlib import Path
import numpy as np

from .core import RouteError,atomic_bytes,atomic_json,file_hash,identity,TARGETS,read_specification
from .datasets import train_role
from .training_plan import train_sources
from .czi import import_czi,read_scene,assert_source
from .preparation import prepare_images
from .backends import AuthorBackends


def context_request(project,author_backends):
    sample,sources=train_sources(project)
    files=project.list('file');directories=sorted({str(Path(f['path']).parent) for f in files if f.get('path')})
    rows=[]
    for row in sources:
        scene=project.get('scene',row['scene_key'])
        matching=[Path(f['path']) for f in files if f.get('content_sha256')==row['source_sha256']]
        candidates=matching+[Path(d)/scene['file_name'] for d in directories]
        paths=list(dict.fromkeys(p for p in candidates if p.is_file()))
        if not paths:
            raise RouteError('NATIVE_TRAIN_SOURCE_REQUIRED','Добавьте исходный CZI TRAIN на странице 1.',file_name=scene['file_name'])
        rows.append({k:row[k] for k in ['scene_key','source_sha256','role','core_source_z','name']}|{
                    'scene_name':scene['name'],'selectors':scene['selectors'],'channel_map':scene['channel_map'],
                    'spacing_xyz_um':scene['spacing_xyz_um'],'czi_path':str(paths[0])})
    return {'sample_freeze_id':sample['freeze_id'],'sources':rows,'author_backends':str(author_backends),
            'scope':'TRAIN_IMAGE_CONTEXT_ONLY_NO_GT_REBIND',
            'P05_semantic_sha256':identity(read_specification('05_3D_image_preparation_v3.0/image_preparation_protocol_v3_0.json'))}


def context_code():
    return {n:file_hash(Path(__file__).with_name(n)) for n in ['training_context.py','preparation.py','backends.py','geometry.py','czi.py']}


def prepare_contexts(request,directory,progress=None):
    sources=request['sources']
    if len(sources)!=2 or any(not train_role(s.get('role')) for s in sources):
        raise RouteError('CHECK_TRAINING_FORBIDDEN','W-контекст готовится только для двух frozen TRAIN.')
    if len({s['source_sha256'] for s in sources})!=2:
        raise RouteError('TWO_TRAIN_SOURCES_REQUIRED','Два источника должны различаться по содержимому.')
    backends=AuthorBackends(Path(request['author_backends']))
    root=Path(directory)/'training'/'context_W';results=[]
    for number,source in enumerate(sources):
        inputs={'source':source,'sample_freeze_id':request['sample_freeze_id'],'code':context_code(),
                'P05_semantic_sha256':request['P05_semantic_sha256'],
                'backends':{k:backends.identity(k) for k in ['spitfire','mclahe']}}
        key=identity(inputs);destination=root/key
        if destination.exists():
            old=json.loads((destination/'manifest.json').read_text())
            if old['inputs']!=inputs or file_hash(destination/'working.npz')!=old['artifact']['sha256']:
                raise RouteError('TRAIN_CONTEXT_CHANGED','Повреждён сохранённый контекст W.')
            results.append(dict(old,path=str(destination.relative_to(directory)),cache_reused=True));continue
        def report(done,total,message):
            if progress:progress(number,2,f"TRAIN {number+1}/2 · {source['scene_name']}: {message}")
        report(0,0,'чтение CZI и проверка content identity')
        native=import_czi(Path(source['czi_path']),progress=report)
        file_record=native['file']
        if file_record['content_sha256']!=source['source_sha256']:
            raise RouteError('NATIVE_TRAIN_SOURCE_CHANGED','CZI не совпадает с frozen TRAIN identity.')
        hits=[s for s in native['scenes'] if s['name']==source['scene_name'] and
              all(s['selectors'].get(a,0)==v for a,v in source['selectors'].items())]
        if len(hits)!=1:raise RouteError('NATIVE_TRAIN_SCENE_AMBIGUOUS','Не найдена одна точная TRAIN сцена.')
        scene=hits[0]
        if scene['channel_map']!=source['channel_map'] or not np.allclose(scene['spacing_xyz_um'],source['spacing_xyz_um'],rtol=1e-8,atol=1e-10):
            raise RouteError('NATIVE_TRAIN_GEOMETRY_CHANGED','Изменились каналы или физические шаги TRAIN.')
        stacks=read_scene(file_record,scene,progress=report)
        arrays,manifest=prepare_images(stacks,scene,{'source_z':source['core_source_z']},backends,progress=report)
        assert_source(file_record)
        W={n:arrays['W_'+n] for n in TARGETS}
        if any(a.dtype!=np.float32 or a.shape!=(len(manifest['source_z']),512,512) or not np.isfinite(a).all() for a in W.values()):
            raise RouteError('TRAIN_CONTEXT_GRID','Контекст должен содержать конечную W Z×512×512 каждого канала.')
        stage=root/('.writing-'+str(uuid.uuid4()));stage.mkdir(parents=True)
        buffer=io.BytesIO();np.savez_compressed(buffer,**{'W_'+k:v for k,v in W.items()});atomic_bytes(stage/'working.npz',buffer.getvalue())
        artifact={'path':'working.npz','sha256':file_hash(stage/'working.npz')}
        result={'schema':'czi-route.training-context/1','id':key,'inputs':inputs,'scene_key':source['scene_key'],
                'source_sha256':source['source_sha256'],'role':source['role'],'sample_freeze_id':request['sample_freeze_id'],
                'artifact':artifact,'manifest':manifest,'state':'READY_TECHNICAL_TRAIN_CONTEXT',
                'GT_rebound':False,'annotation_prepared_record_updated':False,'normalization_profile_accepted':False,
                'scientific_qualification':'NOT_ESTABLISHED'}
        atomic_json(stage/'manifest.json',result);os.replace(stage,destination)
        results.append(dict(result,path=str(destination.relative_to(directory)),cache_reused=False))
        if progress:progress(number+1,2,'Отдельный W-контекст TRAIN сохранён; исходная GT не перепривязана')
    return {'schema':'czi-route.training-context-batch/1','state':'COMPLETE','contexts':results,'sample_freeze_id':request['sample_freeze_id'],
            'CHECK_array_access':'FORBIDDEN','GT_array_access':False,'old_W_and_GT_unchanged':True,'normalization_profile_accepted':False}
