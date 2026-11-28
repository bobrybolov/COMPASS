"""File, assembly and sampler preflight. CHECK reader receives only frozen archived projections."""
from study_inputs import study_value
from collections import Counter
import numpy as np
from check import *
from czi_route.learning_protocol import sample,seed

d=read_json(MANIFEST)
r0=d['rows'][0];r1=d['rows'][-1]
results=[]
for t,r,arm in [('488_soma',r0,'BASE'),('647_soma',r1,'LOCAL_ADAPTIVE'),('DAPI_nucleus',r1,'BASE')]:
    im,z,pin=pinned_w(r,t)
    pred,wh,bind=archived_xy(r,t,arm,pin)
    full,assembly=g0(pred,r,z)
    ix=[z.index(k) for k in r['core_z']]
    with np.load(ROOT/'check-intake'/r['GT_file'],allow_pickle=False) as x:
        truth,support=x[t],x['valid_'+t]
    actual=p10(truth,support,r,t,d['P10'])
    assert actual['IDs']==r['reference'][t]['GT']['IDs']
    counts=p10(full[ix],support,r,t,d['P10'])
    vals=learning_check_metrics.evaluate(truth,full[ix],support,r['spacing'],'CHECK_3D')
    r_=dict(case=r['case'],target=t,arm=arm,reference_P10=actual['N_P10'],archived_arm_P10=counts['N_P10'],AP50=vals['AP50'])
    print(r_,flush=True)
    results.append(r_)
cfg=read_json(JOB/'plan.json');data=read_json(JOB/'dataset/dataset.json')
counts={}
for t in TARGETS:
    rows=data['targets'][t];ids=[r['id'] for r in cfg['sources'] if r['target']==t]
    draw=[sample(rows,ids,'XY',seed(cfg['seed'],t,'FINAL'),i,recipe=cfg['recipe'])[0] for i in range(study_value('legacy_training/verify_reader.l28c101'))]
    assert len(rows)==study_value('legacy_training/verify_reader.l29c22') and set(r['orientation'] for r in rows)=={'YX'}
    c=Counter(r['source'] for r in draw)
    assert len(c)==study_value('legacy_training/verify_reader.l31c19') and set(c.values())=={study_value('legacy_training/verify_reader.l31c43')}
    counts[t]=dict(visits_by_source=c,empty_train_planes=sum(r['negative'] for r in rows))
print('BALANCED_900_PER_STACK_ALL_CHANNELS')
atomic_json(ROOT/'CHECK_READER_AND_DOSE_AUDIT.json',dict(phase='READER_PREFLIGHT_ARCHIVED_MODELS_ONLY',no_fit_or_selection_changes=True,
                            verified_units=results,sampler=counts))
