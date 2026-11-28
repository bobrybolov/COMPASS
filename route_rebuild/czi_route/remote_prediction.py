"""Versioned remote P09 artifacts. Legacy dense-only prediction/1 stays intact."""
import json,os,uuid
from pathlib import Path
import numpy as np
from .core import atomic_json,atomic_bytes,canonical,file_hash
from .remote_contracts import digest,read_json,require
from .application_outputs import validate_grid,validate_prediction,describe_objects,_write_stack,read_stack

SCHEMA='compass.remote-prediction/1'
FILES={'labels_context.ome.tif','labels_core.ome.tif','valid_support_core.ome.tif',
       'model_input.ome.tif','fields.npz','objects.jsonl','route_plan.json','prediction_grid.json'}

def publish(destination,unit,image,labels,vectors,logits,normalization,execution):
    core_indices=validate_prediction(unit,image,labels,vectors,logits)
    destination=Path(destination);require(not destination.exists(),'PREDICTION_ALREADY_EXISTS','Результат уже опубликован.')
    destination.parent.mkdir(parents=True,exist_ok=True);temp=destination.parent/('.prediction-'+uuid.uuid4().hex);temp.mkdir()
    grid=unit['grid'];core=labels[core_indices]
    for name,array,z in [('labels_context.ome.tif',labels,grid['context_source_z']),('labels_core.ome.tif',core,grid['core_source_z']),
                         ('valid_support_core.ome.tif',np.ones(core.shape,np.uint8),grid['core_source_z']),('model_input.ome.tif',image,grid['context_source_z'])]:
        _write_stack(temp/name,array,grid,z)
        require(np.array_equal(read_stack(temp/name,array.shape,array.dtype,grid,z),array),'PREDICTION_READBACK','Изменился OME результат.')
    from .full_route_data import save_npz
    save_npz(temp/'fields.npz',dict(dP=vectors,cellprob_logit=logits))
    objects=describe_objects(labels,grid)
    atomic_bytes(temp/'objects.jsonl',b''.join(canonical(o)+b'\n' for o in objects))
    atomic_json(temp/'route_plan.json',unit['route_plan']);atomic_json(temp/'prediction_grid.json',grid)
    flags=sorted({f for o in objects for f in o['flags']})
    if not objects:flags.append('VALID_EMPTY_PREDICTION')
    if unit.get('incomplete_halo'):flags.append('INSUFFICIENT_OBSERVED_HALO')
    manifest=dict(schema=SCHEMA,unit_key=unit['key'],binding=unit['binding'],grid=grid,
                  route_id=unit['route_plan']['route_id'],route_plan_sha256=digest(unit['route_plan']),
                  normalization=normalization,execution=execution,objects_core=len(objects),
                  context_shape=list(labels.shape),core_shape=list(core.shape),ids_preserved_from_context=True,
                  result='NONEMPTY' if objects else 'EMPTY',flags=flags,coverage=dict(complete=True,logit_basis='THREE_ORIENTATION_SUM',axes='ZYX',flow_components=['Z','Y','X']),
                  scientific_qualification='NOT_ESTABLISHED',scientific_model_C=False,quality_metrics=None,
                  diagnostic_bands='UNAVAILABLE_NO_FROZEN_TRAIN_REFERENCE',data_kind=unit['data_kind'],source_role=unit['role'],
                  files={name:file_hash(temp/name) for name in sorted(FILES)})
    atomic_json(temp/'inference_manifest.json',manifest)
    atomic_json(temp/'commit.json',dict(schema=SCHEMA,unit_key=unit['key'],manifest_sha256=file_hash(temp/'inference_manifest.json')))
    verify(temp,unit);os.rename(temp,destination)
    fd=os.open(destination.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)
    return manifest

def verify(folder,unit):
    folder=Path(folder);commit=read_json(folder/'commit.json');manifest=read_json(folder/'inference_manifest.json')
    require(commit==dict(schema=SCHEMA,unit_key=unit['key'],manifest_sha256=file_hash(folder/'inference_manifest.json')),'PREDICTION_INTEGRITY','Не совпал commit.')
    require(manifest['schema']==SCHEMA and manifest['unit_key']==unit['key'] and manifest['binding']==unit['binding'] and manifest['grid']==unit['grid'],'PREDICTION_INTEGRITY','Не совпала identity результата.')
    require(set(manifest['files'])==FILES and all(file_hash(folder/n)==h for n,h in manifest['files'].items()),'PREDICTION_INTEGRITY','Повреждены файлы результата.')
    require(read_json(folder/'route_plan.json')==unit['route_plan'] and manifest['route_plan_sha256']==digest(unit['route_plan']) and manifest['route_id']==unit['route_plan']['route_id'],'PREDICTION_INTEGRITY','Изменён маршрут.')
    grid=unit['grid'];shape=(len(grid['context_source_z']),*grid['shape_yx']);indices=validate_grid(grid);core_shape=(len(indices),*shape[1:])
    labels=read_stack(folder/'labels_context.ome.tif',shape,np.uint32,grid,grid['context_source_z'])
    core=read_stack(folder/'labels_core.ome.tif',core_shape,np.uint32,grid,grid['core_source_z'])
    image=read_stack(folder/'model_input.ome.tif',shape,np.float32,grid,grid['context_source_z'])
    support=read_stack(folder/'valid_support_core.ome.tif',core_shape,np.uint8,grid,grid['core_source_z'])
    with np.load(folder/'fields.npz',allow_pickle=False) as fields:validate_prediction(unit,image,labels,fields['dP'],fields['cellprob_logit'])
    objects=[json.loads(line) for line in (folder/'objects.jsonl').read_text().splitlines()]
    require(np.array_equal(core,labels[indices]) and np.all(support==1) and objects==describe_objects(labels,grid),'PREDICTION_INTEGRITY','Изменились core IDs/support/objects.')
    require(manifest['objects_core']==len(objects) and manifest['result']==('NONEMPTY' if objects else 'EMPTY') and manifest['ids_preserved_from_context'] is True,'PREDICTION_INTEGRITY','Не совпала полнота результата.')
    require(manifest['coverage']==dict(complete=True,logit_basis='THREE_ORIENTATION_SUM',axes='ZYX',flow_components=['Z','Y','X']),'PREDICTION_INTEGRITY','Неполное покрытие полей.')
    return manifest
