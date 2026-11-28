"""Whole-field deep equality for the owner-signed fast background on three native pitches."""
from study_inputs import study_value
import argparse
from collections import defaultdict
import gzip,json,time
from pathlib import Path
import numpy as np
import tifffile
from czi_route import measurement_background as background
from czi_route.core import TARGETS,atomic_json,file_hash
from czi_route.remote_contracts import digest
from intake import SOURCE,read,checked
from check_prepare import npz
from common_biology import raw_candidates
from common_extra_measure import field


def verify_sources(run):
    receipt=run/'receipts/background-parity.json';proof=read(receipt)
    assert proof['state']=='VERIFIED_IDENTICAL_TEST_MEMBERSHIP_AND_NATIVE_STATISTICS'
    assert file_hash(Path(background.__file__))==proof['original']
    for name in ['article_background.py','article_distances.py']:checked(run/name,proof['sources'][name])
    return receipt,proof


def main(run):
    receipt,proof=verify_sources(run)
    import article_background
    original=background.measure_background;catalog=read(run/'catalog/catalog.json');groups=defaultdict(dict)
    for c in catalog:groups[c['animal'],c['scene']][c['target']]=c
    samples=[];seen=set();root=run/'common-fast-parity';root.mkdir(exist_ok=True)
    # Deterministic first available full registered field at each required native
    # pitch. Selection precedes both background implementations and their results.
    for (animal,scene),cs in groups.items():
        shape=cs[TARGETS[0]]['capture']['shape_yx'][0]
        if shape not in [study_value('common_fast_parity.l35c25'),study_value('common_fast_parity.l35c29'),study_value('common_fast_parity.l35c34')] or shape in seen or not all(Path(c['label']['path']).exists() for c in cs.values()):continue
        selected={};files=raw_candidates(run)
        for t,c in cs.items():
            key=digest(dict(scene=scene,target=t,labels=c['label']['sha256']));unit=root/'units'/key;unit.mkdir(parents=True,exist_ok=True)
            labels=tifffile.imread(checked(Path(c['label']['path']),c['label']['sha256']));assert labels.dtype==np.uint32
            npz(unit/'masks.npz',labels3D=labels)
            atomic_json(unit/'logit-statistics.json',dict(state='MISSING',reason='PARITY_SCOPE_GEOMETRY_RAW_BACKGROUND_NOT_LOGITS',objects={}))
            atomic_json(unit/'result.json',dict(mask_sha256=file_hash(unit/'masks.npz'),logit_statistics_sha256=file_hash(unit/'logit-statistics.json'),weights_sha256=c['model'],mode=c['mode'],method=c['method']))
            selected[t]=dict(animal=animal,scene=scene,target=t,key=key,catalog=c)
        plan=dict(id=digest(dict(source=SOURCE,parent_parity=file_hash(receipt),units={t:r['key'] for t,r in selected.items()})),guard_id=read(run/'common-profile-verified.json')['id'])
        records={};durations={}
        try:
            for mode,implementation in [('original',original),('fast',article_background.measure_background)]:
                background.measure_background=implementation;start=time.monotonic()
                r=field(run,plan,selected,files,output_root=root/mode,units_root=root/'units',model_set='PARITY_EXISTING_LOCAL_MASKS',require_plan_id=False)
                path=root/mode/animal/(scene+'.json.gz');records[mode]=json.load(gzip.open(path,'rt'));durations[mode]=time.monotonic()-start
            assert records['original']==records['fast'],'WHOLE_FIELD_NUMERIC_DIFFERENCE'
        finally:background.measure_background=original
        sample=dict(animal=animal,scene=scene,native_shape=shape,native_pitch_zyx_um=cs[TARGETS[0]]['native_pitch'],counts=r['counts'],seconds=durations,
            source_CZI_sha256=cs[TARGETS[0]]['source_sha'],field_deep_equality=True,
            original_output_sha256=file_hash(root/'original'/animal/(scene+'.json.gz')),fast_output_sha256=file_hash(root/'fast'/animal/(scene+'.json.gz')),
            RAW={t:c['raw']['state'] for t,c in records['fast']['channels'].items()},
            observed_backgrounds={t:sum(o['background'].get('state')=='OBSERVED' for o in c['objects']) for t,c in records['fast']['channels'].items()})
        samples.append(sample);seen.add(shape);atomic_json(root/'progress.json',dict(samples=samples,required_shapes=[512,1024,study_value('common_fast_parity.l58c127')]));print('FULL_FIELD_FAST_PARITY',shape,sample,flush=True)
        if seen=={study_value('common_fast_parity.l59c18'),study_value('common_fast_parity.l59c22'),study_value('common_fast_parity.l59c27')}:break
    assert seen=={study_value('common_fast_parity.l60c18'),study_value('common_fast_parity.l60c22'),study_value('common_fast_parity.l60c27')}
    result=dict(schema='article.common-fast-whole-field-parity/1',state='WHOLE_FIELD_DEEP_EQUALITY_PASSED',source=SOURCE,
        owner_parity_sha256=file_hash(receipt),original_background_sha256=proof['original'],fast_sources={n:proof['sources'][n] for n in ['article_background.py','article_distances.py']},
        operator_sha256=file_hash(Path(__file__)),adapter_sha256=file_hash(run/'common_extra_measure.py'),samples=samples,
        scope='ALL_FIELDS_AND_THREE_CHANNELS_GEOMETRY_NATIVE_RAW_BACKGROUND_RISK_OVERLAP_EXACT_JSON_EQUALITY',scientific_qualification=False)
    atomic_json(run/'receipts/common-fast-parity.json',result)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);main(p.parse_args().run)
