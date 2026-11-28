"""Declared analytical cuboids for engineering acceptance, never real evidence."""
from pathlib import Path
import numpy as np
from .analysis_contracts import *


def diagnostic(unit,folder,logits,*,threshold=0.,origin='ORIGINAL_INFERENCE'):
    from .analysis_xy_qc_contracts import DIAGNOSTICS,binding
    from .xy_qc_diagnostics import atomic_array
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=False)
    atomic_array(folder/'cellprob.npy',logits)
    atomic_json(folder/'source.json',dict(schema='DECLARED_ANALYTICAL_XY_LOGITS_NOT_CELLPOSE',scientific_qualification=False))
    m=sealed(dict(schema=DIAGNOSTICS,binding=binding(unit),cellprob_threshold=threshold,axes='ZYX',dtype='float32',origin=origin,
        sigmoid_applied=False,files={n:file_hash(folder/n) for n in ('cellprob.npy','source.json')},qualification='ENGINEERING_NOT_ACCURACY'))
    atomic_json(folder/'manifest.json',m);atomic_json(folder/'commit.json',dict(schema=DIAGNOSTICS,sha256=file_hash(folder/'manifest.json')))
    return file_binding(folder/'manifest.json')


def create(folder):
    from .analysis_synthetic import create_fixture
    import tifffile
    path,profiles=create_fixture(folder,scenes=3,objects_per_scene=5)
    value=read(path)
    for unit in value['units']:
        unit['role']='TRAIN' if unit['scene_id'] in ('SYN_ANALYSIS_1','SYN_ANALYSIS_2') else 'PROJECT'
        unit['inference_profile_sha256']='e'*64;unit['model_input_contract_sha256']='f'*64
        if unit['target']=='488_soma':
            labels=tifffile.imread(unit['labels']['path']);logits=np.where(labels>0,2.,-2.).astype(np.float32)
            unit['qc_diagnostics']=diagnostic(unit,Path(folder)/unit['scene_id']/'qc-diagnostics',logits)
    atomic_json(path,sealed(value));return path,profiles
