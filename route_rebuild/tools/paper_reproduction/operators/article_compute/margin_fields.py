"""Read saved untransformed cell probabilities on the measured 3D IDs, without changing archived P16."""
from study_inputs import study_value
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import argparse
import gzip
import json
import multiprocessing as mp

import numpy as np
import tifffile
from scipy.ndimage import find_objects
from czi_route import analysis
from czi_route.analysis_xy_qc import support
from czi_route.analysis_xy_qc_contracts import diagnostics
from czi_route.core import file_hash,atomic_json
from intake import checked,read
from margin_train import roots
from extra_gpu import boundary

UNITS={}
BASE=None
OPERATOR=None


def process(job):
    animal,scene=job
    boundary(BASE)
    field=BASE/'biology'/animal/(scene+'.json.gz')
    proof=read(field.with_suffix('.receipt.json'))
    out=BASE/'margin-evidence/fields'/animal/(scene+'.json')
    mark=out.with_suffix('.receipt.json')
    if mark.exists():
        old=read(mark)
        if old['source']!=proof['sha256'] or old['operator']!=OPERATOR or file_hash(out)!=old['sha256']:raise ValueError('Margin binding changed')
        return
    d=json.loads(gzip.decompress(checked(field,proof['sha256']).read_bytes()))
    out.parent.mkdir(exist_ok=True,parents=True)
    channels={}
    for target,ch in d['channels'].items():
        unit=UNITS[animal,scene,target]
        if (ch['unit'],ch['labels'],ch['weights'],d['grid'])!=(unit['key'],unit['labels']['sha256'],unit['model_sha256'],unit['grid']):
            raise ValueError('Mask, weights, unit or acquired grid differs')
        m,logits=diagnostics(unit)
        assert m['sigmoid_applied'] is False
        labels=tifffile.imread(checked(Path(unit['labels']['path']),ch['labels']))
        assert labels.shape==logits.shape and labels.dtype==np.uint32
        boxes=find_objects(labels)
        values={}
        for obj in ch['objects']:
            key=obj['id'];box=boxes[key-1]
            if box is None:raise ValueError('Object not present in original labels')
            _,v=support(dict(id=key,observed_complete=obj['complete']),labels[box],logits[box],m['cellprob_threshold'])
            margin=v['logit_minus_threshold_median']
            status='UNKNOWN' if margin is None else 'TRUE' if margin<0 else 'FALSE'
            values[key]=dict(key=obj['key'],value=margin,support=v['cp_fg_support'],n=v['cp_voxels'],observed_complete=obj['complete'],
                             numerator=v['cp_supported_voxels'],reason=v['cp_reason'],state=status,canonical_archived=obj['rules']['LOW_MARGIN'])
        channels[target]=dict(unit=unit['key'],labels_sha256=ch['labels'],weights_sha256=ch['weights'],
            manifest_sha256=unit['qc_diagnostics']['sha256'],map_sha256=m['files']['cellprob.npy'],threshold=m['cellprob_threshold'],
            origin=m['origin'],source_z=m['source_z'],objects=values)
    atomic_json(out,dict(source=proof['sha256'],animal=animal,scene=scene,channels=channels))
    atomic_json(mark,dict(source=proof['sha256'],sha256=file_hash(out),operator=OPERATOR))


def main(run):
    global BASE,OPERATOR
    BASE=run;OPERATOR=file_hash(Path(__file__))
    scenes=set()
    for animal,root in roots().items():
        plan=analysis.plan(root)
        for u in plan['units']:
            refs=plan['profiles'].get('xy_qc_diagnostics',{})
            if u['key'] in refs:u={**u,'qc_diagnostics':refs[u['key']]}
            UNITS[animal,u['scene_id'],u['target']]=u
            scenes.add((animal,u['scene_id']))
    assert len(scenes)==study_value('margin_fields.l75c24') and len(UNITS)==study_value('margin_fields.l75c44')
    with ProcessPoolExecutor(4,mp_context=mp.get_context('fork')) as pool:
        for index,_ in enumerate(pool.map(process,sorted(scenes),chunksize=1),1):
            if index%study_value('margin_fields.l78c21')==0:atomic_json(run/'margin-evidence/field-progress.json',dict(completed=index,total=len(scenes)))
    atomic_json(run/'margin-evidence/fields-complete.json',dict(fields=len(scenes),channel_volumes=len(UNITS),operator=OPERATOR,
        rule='Median original bound Cellpose logit minus the original model threshold below zero, complete 3D masks only. An engineering sensitivity measure, separate from historical channel-specific P16 qualification.'))
    print('BOUND_MARGIN_FIELDS',len(scenes),flush=True)


if __name__=='__main__':
    import sys
    main(Path(sys.argv[1]))
