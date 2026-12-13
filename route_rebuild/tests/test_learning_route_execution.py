"""L03 contracts and actual engine execution on private, labelled SYN inputs."""
from copy import deepcopy
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from unittest.mock import patch

import numpy as np
import pytest

from czi_route import experiment_manager as E
from czi_route import learning_route as R,learning_route_execution as X,learning_route_calibration as C
from czi_route import learning_data as D,learning_protocol as P,learning_engine as EN
from czi_route.core import TARGETS,atomic_json,file_hash
from czi_route.remote_contracts import digest,read_json,RemoteError
from czi_route.analysis_contracts import sealed
from test_learning_route_catalog import member
from test_learning_route_intents import request

T=TARGETS[0]


@pytest.fixture
def exp(tmp_path):
    root=tmp_path/'experiment';E.create(root,'L03 SYN',managed=True,expected_n=8)
    return root


def freeze(exp,preset,ids,targets=(T,),**kw):
    preview=R.preview(exp,request(preset,ids,targets,**kw))
    assert preview['ready'],preview['blockers']
    out=R.freeze(exp,preview);op=out['intent']['operation_id']
    root=exp/out['intent']['run_directory']
    return root,op,out['intent'],out['plan']


def admit(exp,op,**kw):
    root,intent,p=X._open(exp,op,writable=True)
    with X._lock(root):
        return X._ready(root,intent,p,python=sys.executable,**kw)


def run(exp,op):
    admit(exp,op)
    return X.worker(exp,op)


@contextmanager
def node(root):
    """Own a loopback fixture; this test needs no existing server or token."""
    import czi_route
    from czi_route.remote_client import Client
    root.mkdir();workspace=root/'workspace'
    with socket.socket() as s:
        s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    env=dict(os.environ,PYTHONPATH=str(Path(czi_route.__file__).resolve().parents[1]),PYTHONNOUSERSITE='1',OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1')
    with (root/'api.log').open('w') as log:
        proc=subprocess.Popen([sys.executable,'-B','-m','czi_route.server','--workspace',str(workspace),'--port',str(port),'--test-fixtures'],
                              env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        try:
            end=time.monotonic()+20
            while True:
                assert proc.poll() is None,(root/'api.log').read_text()
                try:
                    with socket.create_connection(('127.0.0.1',port),timeout=.1):break
                except OSError:
                    assert time.monotonic()<end,'Private API startup timed out'
                    time.sleep(.05)
            client=Client('http://127.0.0.1:'+str(port),(workspace/'access.token').read_text().strip(),root/'client',timeout=10)
            identity=client.connect();client.expected_server=identity['server_id'];client.expected_workspace=identity['workspace_id']
            yield client
        finally:
            if proc.poll() is None:proc.terminate();proc.wait(timeout=10)


def test_historical_fixed50_adapter_contract_is_installed():
    from czi_route.real_training_resources import contract
    assert contract()['schema']=='czi-route.training-resource-compatibility/1'


def test_full_fixed100_all_four_n_and_three_targets(exp):
    ids=[member(exp,i) for i in range(4)]
    root,op,intent,p=freeze(exp,'ALL_BASE_FIXED100',ids,TARGETS)
    original=deepcopy(p)
    with pytest.raises(RemoteError,match='допуска'):
        from czi_route.learning_run import launch
        launch(root,sys.executable)
    read=D.arrays;calls=[]
    def train_only(pool,s,**kw):
        assert s['role']=='TRAIN';calls.append(s['id'])
        return read(pool,s,**kw)
    with patch.object(D,'arrays',side_effect=train_only):
        pre=X.preflight(exp,op,python=sys.executable)
        assert pre['maximum_validation_inferences']==dict.fromkeys(TARGETS,0)
        assert read_json(root/'status.json')['state']=='FROZEN'
        assert not (root/'budget.json').exists()
        done=run(exp,op)
    assert calls and done['state']=='COMPLETE' and done['models']==3
    assert sum(r['dose']['total'] for r in done['targets'].values())==21600
    for t,row in done['targets'].items():
        assert row['epochs']==100 and row['dose']==dict(by_stage={'FINAL':7200},final=7200,search=0,total=7200)
        assert len(row['current_TRAIN'])==8 and row['weights']['sha256']==file_hash(root/row['weights']['file'])
        report=read_json(root/row['report']['file'])
        assert [e['update'] for e in sorted(report['checkpoint_history'],key=lambda e:e['update'])]==list(range(720,7201,720))
        assert sum(e['retained'] for e in report['checkpoint_history'])==2
    assert R.read_intent(exp,op)['plan']==original
    assert len(E.read(exp)['models'])==3
    from czi_route.operation_history import experiment_rows
    view=lambda: [r for r in experiment_rows(E.read(exp),exp) if r['context']['run_id']==op]
    assert len(view())==3 and all(r['verified']==1 and r['compute']==7200 for r in view())
    # The queue carries the saved receipt; a lost weight cannot be shown
    # as a freshly verified model, even when its terminal is intact.
    w=root/done['targets'][T]['weights']['file'];saved=w.with_suffix('.test-held')
    w.rename(saved)
    try:
        row=next(r for r in view() if r['context']['target']==T)
        assert row['state']=='WEIGHTS_MISSING_OR_CHANGED' and row['verified'] is None
    finally:saved.rename(w)
    with pytest.raises(RemoteError,match='не переисполняется'):admit(exp,op)
    assert X.worker(exp,op)==done


@pytest.mark.parametrize('preset,expected',[('LOCAL_XY_FIXED100',1800),('LOCAL_XY_ADAPTIVE',None),('LEGACY_3D_ADAPTIVE',None)])
def test_legacy_presets_execute_original_engine(exp,preset,expected):
    pid=member(exp,0)
    targets=TARGETS if preset=='LEGACY_3D_ADAPTIVE' else (T,)
    root,op,i,p=freeze(exp,preset,[pid],targets)
    pre=X.preflight(exp,op,python=sys.executable)
    assert all(c['fixture'] for c in pre['profiles'].values())
    done=run(exp,op)
    assert done['state']=='COMPLETE',done
    for r in done['targets'].values():
        per=50 if preset=='LEGACY_3D_ADAPTIVE' else 18
        assert r['dose']['final']==r['epochs']*per
        if expected:assert r['dose']['final']==expected and r['dose']['search']==0
        else:assert r['dose']['search']>0
        assert r['model_id'] is None  # its own SYN backend, not modern CPSAM
    assert not E.read(exp)['models']
    from czi_route.learning_route_history import registered_rows
    rows=registered_rows(exp,E.read(exp))
    assert {row['target'] for row in rows}==set(targets)
    assert all(row['state']=='ARCHIVE_RESULT_NOT_REGISTERED' and row['model_id'] is None
               and row['updates']==done['targets'][row['target']]['dose']['final']
               and row['observed_search_updates']==done['targets'][row['target']]['dose']['search'] for row in rows)


def test_cumulative_replay_and_no_gain_then_explicit_base(exp):
    a=member(exp,0,[T]);root,op,i,p=freeze(exp,'JOINT_BASE',[a])
    m1=run(exp,op)['targets'][T]['model_id']
    b=member(exp,1,[T])
    root,op,i,p=freeze(exp,'CUMULATIVE',[b],parents={T:m1},mode='ADAPTIVE')
    old=read_json(root/'plan.json')
    assert all(f['scope']=='WITHIN_ONE_N_HELD_OUT_WHOLE_STACK' for f in i['fold_plan'][T])
    done=run(exp,op)
    row=done['targets'][T]
    assert done['state']=='NO_INNER_GAIN' and row['weights'] is None and row['dose']['final']==0
    assert row['dose']['search']>0 and row['parent']==m1
    assert not (root/'targets'/T/'last_model.pt').exists()
    assert R.read_intent(exp,op)['plan']==old
    from czi_route.learning_route_history import registered_rows
    history=registered_rows(exp,E.read(exp))
    assert len(history)==2
    search=next(r for r in history if r['terminal']=='NO_INNER_GAIN')
    assert search['updates'] is None and search['model_id'] is None and search['weights_sha256'] is None
    assert search['observed_search_updates']==row['dose']['search'] and search['selected_parent']==m1
    assert next(r for r in history if r['model_id']==m1)['observed_search_updates']==0
    # Read a sealed previous-release terminal, then freeze a new plan.
    # Resuming the old executable plan must still be rejected.
    with patch('czi_route.server.qualification.code_identity',return_value='f'*64):
        with pytest.raises(RemoteError,match='immutable'):X._open(exp,op,writable=True)
        revised=X.fixed_after_no_gain(exp,op)
    assert revised['intent']['source_hash']=='f'*64
    assert X.verify_receipt(exp,op)==done
    revised_op=revised['intent']['operation_id']
    assert revised_op!=op and revised['intent']['mode']=='FIXED_100' and revised['intent']['source_bindings']==i['source_bindings']
    assert not (exp/revised['intent']['run_directory']/'budget.json').exists()
    # Fixed with replay is a separate frozen launch, not a retry of search.
    root,op,i,p=freeze(exp,'CUMULATIVE',[b],parents={T:m1},replay_projects={T:[a]},mode='FIXED_100')
    row=run(exp,op)['targets'][T]
    assert row['dose']['final']==3600 and row['dose']['search']==0 and len(row['replay_TRAIN'])==2
    model=E.read(exp)['models'][row['model_id']]
    assert model['parent_model_id']==m1 and len(model['trained_biological_units'])==2
    root,op,i,p=freeze(exp,'ALL_BASE_FIXED100',[a,b])
    row=run(exp,op)['targets'][T]
    assert row['parent'] is None and row['initial_sha256']==R.ANALYTICAL_BASE and row['dose']['final']==3600


@pytest.mark.parametrize('preset,route,n',[('ALL_BASE_ADAPTIVE','XY',4),('ORTHOGONAL_3D','ORTHOGONAL',2)])
def test_actual_adaptive_joint_base_fit_and_fresh_final(exp,preset,route,n):
    ids=[member(exp,i,[T]) for i in range(n)]
    kw=dict(route=route,mode='ADAPTIVE')
    if preset=='ORTHOGONAL_3D':kw.update(scope='SELECTED',project_ids=ids)
    root,op,i,p=freeze(exp,preset,ids,**kw)
    assert len(i['source_ids'])==2*n
    assert all(f['scope']=='HELD_OUT_BIOLOGICAL_N' for f in i['fold_plan'][T])
    done=run(exp,op);row=done['targets'][T]
    assert done['state']=='COMPLETE'
    assert row['parent'] is None and row['initial_sha256']==R.ANALYTICAL_BASE
    assert row['epochs']==10 and row['dose']['final']==10*n*(50 if route=='ORTHOGONAL' else 18)
    assert row['dose']['search']>0
    from czi_route.learning_route_history import registered_rows
    history=registered_rows(exp,E.read(exp))
    assert len(history)==1 and history[0]['model_id']==row['model_id']
    assert history[0]['observed_search_updates']==row['dose']['search']


def test_pause_resume_corruption_wrong_runtime_budget_and_idempotency(exp):
    a=member(exp,0,[T]);root,op,i,p=freeze(exp,'JOINT_BASE',[a])
    admission,budget=admit(exp,op)
    old_emit=EN.Engine.emit
    def emit(engine,stage,**kw):
        old_emit(engine,stage,**kw)
        if stage=='FINAL' and kw.get('update')==11:X._write_control(root,'PAUSE')
    with patch.object(EN.Engine,'emit',emit):
        assert X.worker(exp,op)['state']=='PAUSED'
    target=root/'targets'/T
    state=read_json(target/'state.json');cp=target/state['stages']['FINAL']['checkpoint']['file']
    assert state['stages']['FINAL']['update']==11
    assert read_json(cp)['optimizer_update']==11
    crc=cp.read_bytes();cp.chmod(0o644);cp.write_bytes(crc+b'corrupt')
    admit(exp,op)
    with pytest.raises(RemoteError):X.worker(exp,op)
    cp.write_bytes(crc)
    admit(exp,op)
    done=X.worker(exp,op)
    assert done['state']=='COMPLETE' and done['targets'][T]['dose']['final']==1800
    assert done['budget']==budget and done['admission_id']==admission['id']
    assert len(E.read(exp)['models'])==1
    assert X.reconcile(exp,op)==done
    with pytest.raises(RemoteError):admit(exp,op)
    # A second operation that has not started may be cancelled without
    # creating any budget, artifact or model.
    other,new,_,_=freeze(exp,'JOINT_BASE',[a])
    X.control(exp,new,'CANCEL')
    assert X._read(other/'route-terminal.json')['state']=='CANCELLED'
    assert not (other/'budget.json').exists()


def test_absolute_budget_never_resets(exp):
    a=member(exp,0,[T]);root,op,i,p=freeze(exp,'JOINT_BASE',[a])
    _,b=admit(exp,op);b['deadline']=b['started_at']-1
    atomic_json(root/'budget.json',b)
    assert X.worker(exp,op)['state']=='PAUSED_LIMIT'
    with pytest.raises(RemoteError,match='Лимит'):admit(exp,op)
    _,ext=admit(exp,op,extend_seconds=600)
    assert ext['started_at']==b['started_at'] and ext['extensions'][0]['previous_deadline']==b['deadline']
    assert X.worker(exp,op)['state']=='COMPLETE'


def test_p09_fit_only_and_normalization_oracles(exp):
    from czi_route.adaptive_profiles import width_reference
    a,b=[member(exp,i,[T]) for i in range(2)]
    root,op,i,p=freeze(exp,'ORTHOGONAL_3D',[a,b],route='ORTHOGONAL',mode='ADAPTIVE',scope='SELECTED',project_ids=[a,b])
    pre=X.preflight(exp,op,python=sys.executable)
    c=pre['profiles'][T];assert len(c['folds'])==2
    for f in c['folds'].values():
        assert set(f['fit']).isdisjoint(f['validation'])
        assert f['profile']['learning_profile']['TRAIN']==f['fit']
        assert {s['source'] for s in f['profile']['D_reference']['sources']}==set(f['fit'])
    truth=np.zeros((1,12,15),np.uint32);truth[:,3:7,4:10]=1;truth[:,0,10:12]=2;truth[:,8,7:9]=3
    ref=width_reference(truth,[2,.5,.25])
    # 4×6 rectangular physical coordinates: population variances 5/16, 35/192.
    minor=4*np.sqrt(35/192)
    assert ref['D_y_um']==pytest.approx(min(2.,minor))
    assert ref['D_x_um']==pytest.approx(min(1.5,minor))
    assert ref['excluded_XY_border_components']==ref['excluded_degenerate_components']==1
    w=np.arange(14*6,dtype=np.float32).reshape(14,2,3)
    normalized,stats=C.acquired_normalization(w,list(range(14)),list(range(3,10)))
    flat=w[1:12].ravel();lo=flat[0]+.01*(len(flat)-1);hi=flat[0]+.998*(len(flat)-1)
    assert stats['P1']==pytest.approx(lo) and stats['P99_8']==pytest.approx(hi)
    assert normalized.dtype==np.float32 and np.allclose(normalized,np.clip((w[1:12]-lo)/(hi-lo),0,1))
    assert stats['source_z']==list(range(1,12))
    with pytest.raises(RemoteError):C.acquired_normalization(np.ones_like(w),list(range(14)),list(range(3,10)))


def test_normalization_recomputed_from_exact_retained_W_not_from_GT(tmp_path):
    import tifffile
    pool=tmp_path/'pool';pool.mkdir()
    raw=np.arange(3*8*5*5,dtype=np.float32).reshape(3,8,5,5)
    observed=list(range(8));core=[3,4,5]
    context,limits=C.acquired_normalization(raw[0],observed,core);indices=[limits['source_z'].index(z) for z in core]
    w=tmp_path/'w.tif';ctx=tmp_path/'ctx.tif';prep=tmp_path/'prep.json'
    tifffile.imwrite(ctx,raw,photometric='minisblack');tifffile.imwrite(w,raw[:,core],photometric='minisblack')
    atomic_json(prep,dict(source_item=dict(observed_source_z_0based=observed)))
    refs=[E.capture(pool,p) for p in (w,ctx,prep)]
    image=context[indices];gt=np.zeros_like(image,np.uint32);gt[:,2:4,2:4]=9
    source=D.write_source(pool,dict(project_id='n1',biological_unit_id='n1'),'s1',T,'TRAIN',image,gt,np.ones_like(gt,np.uint8),
        geometry=dict(source_z=core,context_source_z=limits['source_z'],core_indices=indices,spacing_zyx_um=[1.,.5,.5],
                      context_W_sha256=refs[1]['sha256'],P1=limits['P1'],P99_8=limits['P99_8']),
        native_identity='scene',provenance=dict(model_input='PROCESSED_W',normalization={k:limits[k] for k in ('P1','P99_8')},
        W_sha256=refs[0]['sha256'],preparation_sha256=refs[2]['sha256'],GT_sha256='fixture'),environment='REAL',context_image=context)
    source['id']='source'
    base=tmp_path/'base.json';atomic_json(base,dict(fixture=True));weight=E.capture(pool,base)
    p=dict(schema='compass.experiment-learning-run/2',route='XY',mode='FIXED_100',seed=42,recipe=P.MULTIPROJECT_RECIPE,
        sources=[source],folds={T:[]},initializations={T:[dict(weights=weight,model_id=None,ancestry=dict(source_identities=[],biological_units=[],history_known=True))]},
        envelope_closure={T:refs})
    c=C.modern_target(pool,p,T)
    assert c['sources'][0]['normalization']['state']=='VERIFIED_FROM_FROZEN_W'
    bad=deepcopy(p);bad['sources'][0]['geometry']['P1']+=.25
    with pytest.raises(RemoteError,match='нормирования'):C.modern_target(pool,bad,T)
    bad=deepcopy(p);bad['envelope_closure'][T].pop()
    with pytest.raises(RemoteError,match='доказательства'):C.modern_target(pool,bad,T)


def test_learning_rate_and_candidate_tie():
    r=P.MULTIPROJECT_RECIPE
    assert P.learning_rate(0,18,recipe=r)==pytest.approx(1e-6)
    assert P.learning_rate(179,18,recipe=r)==pytest.approx(1e-5)
    assert P.learning_rate(180,18,recipe=r)==pytest.approx(1e-5)
    changes=[dict(after_epoch=20,lr=5e-6),dict(after_epoch=30,lr=2.5e-6)]
    assert P.learning_rate(360,18,changes,recipe=r)==pytest.approx(5e-6)
    assert P.learning_rate(540,18,changes,recipe=r)==pytest.approx(2.5e-6)
    x=dict(state='SELECTED',selected_epochs=20,score=.409,LR_changes=[],CHECK_used=False)
    assert P.choose({'0':x,'1':dict(x,score=.409+1e-9)},[dict(model_id=None),dict(model_id='parent')])['selected_candidate']==0
    baseline={'a':dict(AP50=.4,AP75=.3),'b':dict(AP50=.4,AP75=.3)}
    c=P.Controller(dict(AP50=.4,AP75=.3),recipe=r)
    for epoch in range(10,101,10):
        if c.state!='RUNNING':break
        s={10:.405,20:.409}.get(epoch,.411)
        individual={k:dict(AP50=s,AP75=.3) for k in baseline}
        c.observe(epoch,dict(AP50=s,AP75=.3),individual,baseline)
    assert c.selection()['selected_epochs']==20
    assert P.Controller.restore(c.export(),baseline,recipe=r).selection()==c.selection()
    guarded=P.Controller(dict(AP50=.4,AP75=.3),recipe=r)
    e=guarded.observe(10,dict(AP50=.5,AP75=.29),
        dict(a=dict(AP50=.5,AP75=.279),b=dict(AP50=.5,AP75=.301)),baseline)
    assert not e['admissible']


def test_noisy_validation_not_part_of_fold_profile(exp):
    a,b=[member(exp,i,[T]) for i in range(2)]
    root,op,i,p=freeze(exp,'ORTHOGONAL_3D',[a,b],route='ORTHOGONAL',mode='ADAPTIVE',scope='SELECTED',project_ids=[a,b])
    first=C.modern_target(root/'pool',p,T)
    fold=next(iter(first['folds'].values()));held=set(fold['validation'])
    modified=deepcopy(p)
    for s in modified['sources']:
        if s['id'] not in held:continue
        im,gt,sup=D.arrays(root/'pool',s)
        # Change only held-out mask, keeping acquisitions/role fixed.
        gt[:]=0;gt[:,1:4,1:4]=1
        from czi_route.full_route_data import save_npz
        f=root/(s['id']+'.npz');save_npz(f,dict(image=im,labels=gt,support=sup))
        s['data']=E.capture(root/'pool',f)
    new=C.modern_target(root/'pool',modified,T)
    key=next(iter(first['folds']))
    assert first['folds'][key]['profile_sha256']==new['folds'][key]['profile_sha256']
    assert first['id']!=new['id']


def test_remote_lost_reply_and_hold_no_new_submission(exp,tmp_path):
    from czi_route import learning_remote as S
    a=member(exp,0,[T]);private=tmp_path/'private';private.mkdir()
    with node(tmp_path/'server') as client:
        client.import_project(dict(schema='compass.project-snapshot/1',project_id=a,title='SYN',biological_n=1,source_revision=0,records=[]))
        project=client.request('GET','/v1/projects/'+a)
        profile=next(q for q in client.snapshot['profiles'] if q['id']=='synthetic-contract')
        provider=lambda:(client,project,profile)
        cfg=S.configuration_from_provider(private,provider)
        root,op,i,p=freeze(exp,'JOINT_BASE',[a],execution=dict(location='REMOTE',profile=str(cfg),maximum_seconds=3600))
        admit(exp,op)
        X.control(exp,op,'PAUSE')
        X.worker(exp,op,provider=provider)
        assert not client.request('GET','/v1/projects/'+a+'/jobs')
        admit(exp,op)
        request_=client.request;lost={'once':True}
        def uncertain(method,path,*args,**kwargs):
            reply=request_(method,path,*args,**kwargs)
            if method=='POST' and path=='/v1/jobs' and lost['once']:
                lost['once']=False;raise RemoteError('REMOTE_OUTCOME_UNKNOWN','deliberately lost accepted reply')
            return reply
        client.request=uncertain
        with pytest.raises(RemoteError):X.worker(exp,op,provider=provider)
        client.request=request_;client.connect()
        old=client.request('GET','/v1/projects/'+a+'/jobs')
        assert len(old)==1
        admit(exp,op)
        done=X.worker(exp,op,provider=provider)
        assert done['state']=='COMPLETE' and done['targets'][T]['dose']['final']==1800
        assert len(E.read(exp)['models'])==1
        jobs=client.request('GET','/v1/projects/'+a+'/jobs')
        assert [j['id'] for j in jobs]==[j['id'] for j in old]
        assert X.worker(exp,op,provider=provider)==done


def test_foreign_or_interrupted_preflight_is_not_ready_after_reopen(exp):
    root,op,intent,plan=freeze(exp,'ALL_BASE_FIXED100',[member(exp,0,[T])])
    report=X.preflight(exp,op,python=sys.executable)
    assert X.snapshot(root,intent,plan)['preflight']==report
    path=root/'route-preflight.json'
    for invalid in (dict(report,state='BROKEN'),sealed(dict(report,intent_id='f'*64)),
                    sealed(dict(report,plan_sha256='0'*64)),sealed(dict(report,CHECK_arrays_read=1))):
        atomic_json(path,invalid)
        state=X.snapshot(root,intent,plan)
        assert state['preflight_conflict'] and state['preflight'] is None
    atomic_json(path,report)
    with pytest.raises(RemoteError):
        X.preflight(exp,op,python=root/'missing-python')
    assert not X.snapshot(root,intent,plan)['preflight']
    assert read_json(root/'route-preflight.previous.json')==report
    X.preflight(exp,op,python=sys.executable)
    assert X.snapshot(root,intent,plan)['preflight']['state']=='READY'
