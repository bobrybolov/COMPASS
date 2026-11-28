"""Small explicitly declared synthetic volume for full-model CPU qualification."""
from __future__ import annotations

import io
from pathlib import Path
import numpy as np
from scipy import ndimage

from .core import RouteError,atomic_bytes,atomic_json,file_hash
from .sections import SectionGeometry,extract_section,ORIENTATIONS
from .training_plan import explicit_normalization

SOURCES=['SYNTH_A','SYNTH_B']


def compact_phantom(seed):
    rng=np.random.default_rng(seed);z,y,x=np.indices((7,16,16));labels=np.zeros(z.shape,np.uint32)
    for label,(cy,cx) in enumerate([(4.5,4.5),(11.,11.)],1):
        jitter=rng.uniform(-.2,.2,3)
        mask=((z-3-jitter[0])/1.45)**2+((y-cy-jitter[1])/2.8)**2+((x-cx-jitter[2])/2.8)**2<=1
        labels[mask]=label
    signal=ndimage.gaussian_filter((labels>0).astype(np.float32),(.15,.45,.45),mode='nearest')
    return {'W':(200+6000*signal+rng.normal(0,20,z.shape)).astype(np.float32),
            'labels':labels,'support':np.ones(z.shape,np.uint8)}


def compact_normalization(volume,clip):
    W=volume['W']
    if W.shape!=(7,16,16) or not np.all(volume['support']==1):
        raise RouteError('FULL_SYNTHETIC_GRID','Нужен полный синтетический контекст 7×16×16 с известной поддержкой.')
    lo,hi=np.percentile(W.astype(np.float64),[1,99.8],method='linear')
    return explicit_normalization(W,lo,hi,clip=clip)[2:5],{
        'domain':'CORE_PLUS_OBSERVED_HALO_2','P1':float(lo),'P99_8':float(hi),'quantile_method':'linear_float64',
        'clip':clip,'core_source_z':[2,3,4],'observed_normalization_source_z':list(range(7)),
        'incomplete_halo':False,'normalization_inside_model':False}


def save_npz(path,arrays):
    stream=io.BytesIO();np.savez_compressed(stream,**arrays);atomic_bytes(path,stream.getvalue())


def prepare_compact(directory,seed,clip,progress=None):
    import torch
    from cellpose import dynamics
    from .flow_targets import CELLPOSE_DYNAMICS_SHA256
    if file_hash(Path(dynamics.__file__))!=CELLPOSE_DYNAMICS_SHA256:
        raise RouteError('FLOW_BACKEND_MISMATCH','Изменился код full-section flow targets.')
    manifest={'scope':'FULL_CELLPOSE_SYNTHETIC_ONLY','sources':{},'pools':[],'negative_sections':0,
              'sections':{},'flow_before_padding':True,'real_data_access':False,'CHECK_access':'FORBIDDEN'}
    arrays={};done=0
    for si,source in enumerate(SOURCES+['SYNTH_APPLY']):
        v=compact_phantom(seed+101*si);save_npz(directory/(source+'.npz'),v)
        image,norm=compact_normalization(v,clip);geometry=SectionGeometry((3,16,16),(2.,1.,1.),(2,3,4))
        manifest['sources'][source]={'file':source+'.npz','sha256':file_hash(directory/(source+'.npz')),
            'role':'DEMO_TRAIN' if source in SOURCES else 'ENGINEERING_APPLY',
            'normalization':norm,'geometry':geometry.manifest(),'truth_class':'SYNTHETIC_NOT_HUMAN_GT'}
        if source not in SOURCES:continue
        for orientation in ORIENTATIONS:
            ids=[]
            for index in range(geometry.count(orientation)):
                section=extract_section(image,v['labels'][2:5],v['support'][2:5],geometry,orientation,index)
                fields=dynamics.labels_to_flows([section.labels.copy()],files=None,device=torch.device('cpu'),
                           redo_flows=True,niter=None,return_flows=True)[0]
                if fields.shape!=(4,*section.image.shape) or not np.isfinite(fields).all():
                    raise RouteError('FLOW_TARGET_OUTPUT','Некорректные full-section flows.')
                key=f'{source}_{orientation}_{index:03d}';ids.append(key)
                arrays[key+'_image']=section.image;arrays[key+'_labels']=section.labels
                arrays[key+'_flow']=fields[2:].astype(np.float32)
                manifest['sections'][key]={'source':source,'orientation':orientation,'index':index,
                    'negative':not bool(section.labels.any()),'shape':list(section.image.shape)}
                manifest['negative_sections']+=not bool(section.labels.any());done+=1
                if progress:progress(done,70,'Полный Cellpose: синтетические 3D-сечения и fresh flows')
            manifest['pools'].append({'source':source,'orientation':orientation,'role':'DEMO_TRAIN','tiles':ids})
    save_npz(directory/'tiles.npz',arrays);manifest['tiles_sha256']=file_hash(directory/'tiles.npz');manifest['M']=16
    atomic_json(directory/'dataset.json',manifest)
    return manifest
