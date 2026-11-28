"""Critical CHECK regressions for independent references, paired effects and physical endpoints."""
import numpy as np
import pytest

from czi_route import article_check_context as C, article_check_math as M, article_check_sources as S
from czi_route import learning_check_metrics as metrics, xy_volume_selection as stitch
from czi_route.core import RouteError, TARGETS


def cell(case, model='BASE', mode='W', *, hits=2, fp=1, fn=1, gt=3, pred=3):
    matching=M.matching(hits,fp,fn)
    space=dict(gt=hits+fn,pred=hits+fp,splits=1,merges=0,AP50=matching,AP75=matching)
    return dict(case=case,target=TARGETS[0],animal='mouse',input=mode,model=model,state='COMPLETE',
                weights=model,image=mode,assembly='G0',binding=case,spaces={'3D':space,'XY':space},
                core_volume=110,p10=M.endpoints(gt,pred,100),prediction_sha256=case+model+mode)


@pytest.mark.parametrize('space',['3D','XY'])
def test_real_matcher_handles_valid_empty(space):
    empty=np.zeros((2,5,5),dtype=np.uint32)
    mask=empty.copy();mask[0,1:4,1:4]=1
    for pred,ap in ((mask,0),(empty,None)):
        raw=metrics.evaluate(empty,pred,np.ones_like(empty,dtype=bool),[1.,1.,1.],space)
        s=S.match_space(raw)
        assert s['AP50']['AP']==ap and s['AP75']['AP']==ap


def test_error_can_worsen_while_ap_improves_and_signed_errors_cancel():
    improving=[cell('a',hits=5,fp=3,gt=37,pred=35),cell('a',hits=6,fp=3,gt=37,pred=49)]
    assert improving[0]['spaces']['3D']['AP50']['AP']<improving[1]['spaces']['3D']['AP50']['AP']
    assert [r['p10']['absolute'] for r in improving]==[2,12]
    a=cell('a',hits=1,fp=1,fn=0,gt=2,pred=0)
    b=cell('b',hits=8,fp=0,fn=0,gt=1,pred=3)
    s=M.project([a,b],2)
    assert s['metrics']['3D_AP50']==.9 and s['metrics']['3D_AP50_MACRO']==.75
    assert s['metrics']['P10_MAE']==2 and s['metrics']['P10_ABS_TOTAL']==s['metrics']['P10_DENSITY']==0
    assert s['metrics']['P10_ABS_DENSITY']==20_000_000
    assert M.endpoints(0,0,0)['density'] is None
    with pytest.raises(RouteError):M.endpoints(1,0,0)


def quartet(case):
    return [cell(case,m,n,pred=i+2) for i,(m,n) in enumerate((('BASE','RAW'),('BASE','W'),('LOCAL_mouse','RAW'),('LOCAL_mouse','W')))]


@pytest.mark.parametrize('changed',['gt','donor','weights','image','assembly','missing'])
def test_hold_incompatible_or_incomplete_quartet(changed):
    arms=quartet('c')
    if changed=='missing':arms.pop()
    elif changed=='gt':arms[-1]['binding']='changed-GT'
    elif changed=='donor':arms[-1]['model']='LOCAL_other'
    else:arms[-1][changed]='changed'
    s=M.factorial([arms],1)
    assert s['fields']==0 and not s['effects'] and not s['complete']
    assert all(a['state']=='WAIT_MATCHED_CHECK' for a in s['arms'])


def test_pairing_is_order_independent_and_reuses_prediction_without_logits():
    rows=quartet('c')
    assert M.pairs(rows)==M.pairs(list(reversed(rows)))
    s=M.factorial([rows],1)
    assert s['effects']['P10_DELTA']==dict(INPUT_BASE=1,INPUT_LOCAL=1,WEIGHTS_RAW=2,WEIGHTS_W=2,INTERACTION=0)
    assert M.physical_id(rows[0])==M.physical_id(dict(rows[0],logical_id='different',model='different'))
    assert M.physical_id(rows[0])!=M.physical_id(dict(rows[0],weights='other'))
    sums=M.comparisons(rows,{'c':dict(animal='mouse')},['mouse','other'],TARGETS[:1])
    own=next(r for r in sums['transfer'] if r['recipient']==r['donor']=='mouse')
    assert own['field_ids']==s['cases'] and own['metrics']==s['arms'][-1]['metrics']


def test_replay_flat_window_and_inadmissible_selection():
    z=list(range(20));p={t:[.3]*len(z) for t in TARGETS};starts=list(range(2,10))
    good=C.window_scores(z,starts,p,list(range(5,14)))
    assert good['recommended']==good['central']==list(range(5,14))
    assert all(abs(c['regret'])<1e-12 for c in good['channels'].values())
    assert 'ALL_CHANNELS_UNINFORMATIVE_FOR_Z_BOUNDARIES' in good['flags']
    short=list(range(8));short_scores={t:[.5]*len(short) for t in TARGETS}
    empty=C.window_scores(short,[],short_scores,short)
    assert empty['state']=='NO_ADMISSIBLE_START' and empty['recommended'] is None
    bad=C.window_scores(z,starts,p,list(range(11,20)))
    assert bad['state']=='ARCHIVED_WINDOW_INADMISSIBLE' and all(c['selected'] is None for c in bad['channels'].values())


def test_foreign_or_changed_result_binding_and_invalid_object_counts():
    bad=dict(metric_policy='COMPASS_OBJECT_MATCHING_V2',matching='MAX_CARDINALITY_THEN_SUM_IOU_ONE_TO_ONE',
        positive_instances=2,predicted_instances=3,split_candidates=0,merge_candidates=0,
        metrics={'AP50':dict(TP=2,FP=1,FN=1,denominator=4,value=.5)},AP50=.5)
    with pytest.raises(RouteError):S.match_space(bad)
    with pytest.raises(RouteError):M.project([cell('duplicate'),cell('duplicate')],2)


def test_tied_methods_keep_frozen_precedence():
    entries={m:dict(chosen=0,results=[dict(mean_AP50=.4+i*1e-10)]) for i,m in enumerate(reversed(stitch.METHODS))}
    assert stitch.winner(entries)=='G0'
