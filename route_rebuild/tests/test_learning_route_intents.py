"""L02 exact plan contracts. Only synthetic arrays and fixture model weights."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from czi_route import experiment_manager as E, learning_route as R, learning_run as L
from czi_route import learning_data as D, learning_protocol as P, learning_workflow as W
from czi_route.analysis_contracts import sealed
from czi_route.core import TARGETS, atomic_json, file_hash
from czi_route.project import Project
from czi_route.remote_contracts import digest, read_json, RemoteError

from test_learning_route_catalog import member

T=TARGETS[0]


@pytest.fixture
def experiment(tmp_path):
    root=tmp_path/'experiment'
    E.create(root,'SYN L02',managed=True,expected_n=8)
    return root


def request(preset,pids,targets=TARGETS,**kwargs):
    r=R.defaults(preset,project_id=pids[0] if pids else None,environment='SYNTHETIC')
    r.update(targets=list(targets),parents={t:None for t in targets},replay_projects={t:[] for t in targets})
    if r['scope']=='SELECTED':r['project_ids']=pids
    r.update(kwargs)
    return r


def frozen(experiment,p):
    assert p['ready'],p['blockers']
    out=R.freeze(experiment,p)
    assert out['intent']['training_signature']==p['training_signature']
    assert out['intent']['dispatch_state']=='NOT_DISPATCHED'
    assert out['intent']['training_started'] is False
    assert out['evaluation']['CHECK_arrays_read']==0
    assert out['availability']=='LOCAL_PLAN_VERIFIED'
    return out


@pytest.mark.parametrize('n',[1,2,4,5])
def test_all_active_exact_dose_before_and_after_new_member(experiment,n):
    pids=[member(experiment,i) for i in range(n)]
    r=request('ALL_BASE_FIXED100',pids)
    p=R.preview(experiment,r)
    assert p['ready'],p['blockers']
    assert set(p['project_ids'])==set(pids)
    assert all(x['fixed_updates']==1800*n and x['unique_TRAIN']==2*n for x in p['dose'].values())
    assert all(not f for f in p['fold_plan'].values())
    assert p['evaluation']['expected_units']==12*n
    if n==4:
        out=frozen(experiment,p);old_plan=deepcopy(out['plan'])
        assert len(E.read(experiment)['runs'])==1
        member(experiment,4)
        new=R.preview(experiment,r)
        assert len(new['project_ids'])==5 and new['training_signature']!=p['training_signature']
        assert R.read_intent(experiment,p['operation_id'])['plan']==old_plan


def test_uneven_train_dose_and_explicit_subset(experiment):
    pids=[member(experiment,i,[T],train=k) for i,k in enumerate((1,2,5))]
    p=R.preview(experiment,request('ALL_BASE_FIXED100',pids,[T]))
    assert p['ready'],p['blockers'];d=p['dose'][T]
    assert d['updates_per_epoch']==54 and d['fixed_updates']==5400
    by_n={E.read(experiment)['sources'][sid]['biological_unit_id']:share
          for sid,share in d['source_shares'].items()}
    assert set(by_n)=={'n0','n1','n2'}
    assert by_n['n0']==pytest.approx(1/3) and by_n['n1']==pytest.approx(1/6) and by_n['n2']==pytest.approx(1/15)
    assert sum(d['source_shares'].values())==pytest.approx(1)
    v=E.read(experiment);selected=[next(s['id'] for s in E.latest_sources(v) if s['project_id']==pid and s['role']=='TRAIN') for pid in pids]
    r=request('JOINT_BASE',pids,[T],source_ids=selected)
    q=R.preview(experiment,r)
    assert q['ready'] and q['dose'][T]['unique_TRAIN']==3
    assert any(w['code']=='EXPLICIT_TRAIN_SUBSET' for w in q['warnings'])
    assert q['training_signature']!=p['training_signature']
    with pytest.raises(RemoteError):R.preview(experiment,request('ALL_BASE_FIXED100',pids,[T],source_ids=selected))


def test_missing_declared_channel_and_stale_scope(experiment):
    a=member(experiment,0)
    b=member(experiment,1,TARGETS[:2])
    r=request('ALL_BASE_FIXED100',[a,b]);p=R.preview(experiment,r)
    assert not p['ready'] and any(x['target']==TARGETS[2] and x['code']=='WAIT_TRAIN' for x in p['blockers'])
    assert len(p['gradient_roster'][TARGETS[2]]['rows'])==4
    with pytest.raises(RemoteError):R.freeze(experiment,p)
    allowed=R.preview(experiment,request('ALL_BASE_FIXED100',[a,b],TARGETS[:2]))
    assert allowed['ready']
    member(experiment,2,TARGETS[:2])
    with pytest.raises(RemoteError,match='Реестр изменился'):R.freeze(experiment,allowed)
    assert not E.read(experiment)['runs'] and not R.index(E.read(experiment))['entries']
    # The declaration changes without a manager revision.
    p=R.preview(experiment,request('JOINT_BASE',[a],[T]))
    v=E.read(experiment);project=Project(Path(v['projects'][a]['directory']))
    sample=project.get('sample','current');sample['selected'].append(dict(scene_key='NEW_TRAIN',role='TRAIN'))
    project.put('sample','current',sample);project.close()
    with pytest.raises(RemoteError,match='изменились'):R.freeze(experiment,p)
    assert not E.read(experiment)['runs']


def test_fold_eligibility_and_dose(experiment):
    a=member(experiment,0,[T],train=1)
    r=request('ALL_BASE_ADAPTIVE',[a],[T]);blocked=R.preview(experiment,r)
    assert not blocked['ready'] and any(x['code']=='WAIT_TRAIN_VALIDATION' for x in blocked['blockers'])
    b=member(experiment,1,[T],train=1)
    p=R.preview(experiment,r);assert p['ready'],p['blockers']
    assert all(f['scope']=='HELD_OUT_BIOLOGICAL_N' for f in p['fold_plan'][T])
    assert p['dose'][T]['maximum_search_updates']==3600
    assert p['dose'][T]['maximum_final_updates']==3600
    for f in p['fold_plan'][T]:assert set(f['fit']).isdisjoint(f['validation'])
    q=R.preview(experiment,dict(r,seed=43));assert q['training_signature']!=p['training_signature']
    out=frozen(experiment,p);assert out['plan']['folds']==p['fold_plan']


@pytest.mark.parametrize('preset,mode,epochs,per',[('LOCAL_XY_FIXED100','FIXED_100',100,18),
    ('LOCAL_XY_ADAPTIVE','ADAPTIVE',100,18),('LEGACY_3D_ADAPTIVE','ADAPTIVE',100,50)])
def test_exact_old_engine_projection(experiment,tmp_path,preset,mode,epochs,per):
    a=member(experiment,0)
    targets=TARGETS if preset=='LEGACY_3D_ADAPTIVE' else [T]
    r=request(preset,[a],targets);p=R.preview(experiment,r)
    assert p['ready'],p['blockers']
    assert p['dose'][T]['updates_per_epoch']==per
    assert p['dose'][T]['maximum_final_updates']==epochs*per
    assert p['legacy']['registered_arrays_used'] is False
    if mode=='ADAPTIVE':assert p['dose'][T]['fold_doses']['A_to_B']['updates_per_epoch']==per//2
    out=frozen(experiment,p)
    if preset=='LEGACY_3D_ADAPTIVE':
        from czi_route.adaptive_local import create
        direct=create(E.read(experiment)['projects'][a]['directory'],None,None,None,synthetic=True,seed=r['seed'])
    else:
        from czi_route.xy_local import create
        from czi_route.xy_protocol import FIXED,ADAPTIVE
        direct=create(tmp_path/'direct',a,FIXED if mode=='FIXED_100' else ADAPTIVE,targets,synthetic=True,seed=r['seed'],auto_check=False)
    actual=read_json(direct/'launch-plan.json')
    # L03 adds only a separate admission marker to the legacy launch
    # envelope. All numerical and input fields must remain identical.
    assert out['plan']['route_execution_contract']=='compass.training-route-execution/1'
    assert {k:v for k,v in actual.items() if k!='run_id'}=={k:v for k,v in out['plan'].items() if k not in ('run_id','route_execution_contract')}
    # Local engine plans are addressed by the intent, not misrepresented as D04.
    assert not E.read(experiment)['runs']
    run=experiment/out['intent']['run_directory']
    if preset=='LEGACY_3D_ADAPTIVE':
        from czi_route import adaptive_local as old
        execute=old.supervise
    else:
        from czi_route import xy_local as old
        execute=old.execute
    for action in (lambda:old.control(run,'RUN'),lambda:old.launch(run,'not-an-executor'),lambda:execute(run)):
        with pytest.raises(RemoteError,match='План закреплён'):action()
    assert read_json(run/'status.json')['state']=='FROZEN'


def test_historical_fixed50_stays_real_only_and_retains_original_dose(experiment):
    from czi_route.real_training_protocol import protocols,protocol_identity
    a=member(experiment,0)
    p=R.preview(experiment,request('HISTORICAL_3D_FIXED50',[a]))
    assert not p['ready'] and any(x['code']=='LEARNING_ROUTE_LEGACY_REAL' for x in p['blockers'])
    assert p['recipe_sha256']==protocol_identity()
    cfg=protocols()['P08']['training']
    assert cfg['updates_per_target']==2500
    v=E.read(experiment);rows=[s for s in E.latest_sources(v) if s['role']=='TRAIN']
    dose,fold=R.legacy_dose(R.FIXED50,p['request'],rows,dict(effective_scenes=['TRAIN_1','TRAIN_2'],registered_arrays_used=False))
    assert dose[T]['epochs']==50 and dose[T]['fixed_updates']==2500 and not fold[T]


def _fit(experiment,pid,targets):
    v=E.read(experiment)
    ids=[s['id'] for s in E.latest_sources(v) if s['project_id']==pid and s['role']=='TRAIN' and s['target'] in targets]
    run=L.create(experiment,experiment.parent/'parents',ids,targets,model_engine='ANALYTICAL',workflow_version=2,auto_check=False)
    L.execute(run)
    return {m['target']:mid for mid,m in E.read(experiment)['models'].items() if m['run_id']==run.name}


def test_parent_per_channel_replay_and_base_reset(experiment):
    a,b,c=[member(experiment,i) for i in range(3)]
    first=_fit(experiment,a,TARGETS[:2])
    second=_fit(experiment,b,[TARGETS[2]])
    parents=dict(first,**second)
    r=request('CUMULATIVE',[c],parents=parents,mode='ADAPTIVE',
        replay_projects={T:[a],TARGETS[1]:[],TARGETS[2]:[b]})
    p=R.preview(experiment,r);assert p['ready'],p['blockers']
    assert p['replay_roster'][T] and not p['replay_roster'][TARGETS[1]]
    assert len(p['replay_roster'][TARGETS[2]])==2
    assert p['dose'][T]['biological_units']==2 and p['dose'][TARGETS[1]]['biological_units']==1
    assert all(f['scope']=='WITHIN_ONE_N_HELD_OUT_WHOLE_STACK' for fs in p['fold_plan'].values() for f in fs)
    out=frozen(experiment,p)
    assert {t:out['plan']['initializations'][t][0]['model_id'] for t in TARGETS}==parents
    base=R.preview(experiment,request('JOINT_BASE',[a,b,c],scope='SELECTED',project_ids=[a,b,c]))
    assert base['ready'] and base['training_signature']!=p['training_signature']
    assert all(i['kind']=='BASE' for i in base['initializations'].values())
    wrong=R.preview(experiment,dict(r,route='ORTHOGONAL'))
    assert not wrong['ready'] and any(x['code']=='LEARNING_PARENT_INCOMPATIBLE' for x in wrong['blockers'])
    with pytest.raises(RemoteError):R.preview(experiment,request('JOINT_BASE',[a,a],[T]))
    # Unknown history is a risk only for an explicit fixed warm-start;
    # never make a validation fold from unknown parent exposure.
    incomplete=E.read(experiment)
    incomplete['models'][parents[T]]['exposure']['history_known']=False
    fixed=R.preview(experiment,dict(r,mode='FIXED_100'),value=incomplete)
    assert fixed['ready'] and any(x['code']=='ANCESTRY_UNKNOWN' for x in fixed['warnings'])
    adaptive=R.preview(experiment,r,value=incomplete)
    assert not adaptive['ready'] and any(x['code']=='ANCESTRY_UNKNOWN' for x in adaptive['blockers'])
    # A conflicting historical CHECK must block even explicit fixed dose.
    conflict=E.read(experiment);m=conflict['models'][parents[T]]
    card=read_json(E.checked(experiment,m['card']))
    card['source_TRAIN']=[next(s['id'] for s in conflict['sources'].values() if s['role']=='CHECK' and s['target']==T)]
    conflict_path=experiment.parent/'wrong-role.json';atomic_json(conflict_path,card);m['card']=E.capture(experiment,conflict_path)
    bad=R.preview(experiment,dict(r,mode='FIXED_100'),value=conflict)
    assert not bad['ready'] and any(x['code']=='CHECK_TRAINING_FORBIDDEN' for x in bad['blockers'])
    # Parent must be pinned to the same root BASE, not merely the same target.
    v=E.read(experiment);m=v['models'][parents[T]]
    card=read_json(E.checked(experiment,m['card']));card['base_root_sha256']='f'*64
    path=experiment.parent/'wrong-root.json';atomic_json(path,card);m['card']=E.capture(experiment,path)
    blocked=R.preview(experiment,r,value=v)
    assert any(x['code']=='LEARNING_ROUTE_BASE_LINEAGE' for x in blocked['blockers'])


def test_orthogonal_plan_and_wrong_base(experiment,tmp_path):
    a=member(experiment,0,[T])
    p=R.preview(experiment,request('ORTHOGONAL_3D',[a],[T]))
    assert p['ready'] and p['dose'][T]['fixed_updates']==5000 and p['profile_plan']['state']=='WAIT_FIT_PROFILE'
    out=frozen(experiment,p);assert out['plan']['route']=='ORTHOGONAL'
    fake=tmp_path/'not-base.pt';fake.write_bytes(b'SYN fixture cannot be CPSAM')
    p=R.preview(experiment,request('JOINT_BASE',[a],[T],model_engine='FULL_CPSAM',base_path=str(fake)))
    assert not p['ready'] and any(x['code']=='LEARNING_BASE' for x in p['blockers'])


def test_check_only_new_revision_never_reads_its_arrays(experiment):
    a=member(experiment,0,[T]);r=request('JOINT_BASE',[a],[T])
    v=E.read(experiment);old=next(s for s in E.latest_sources(v) if s['role']=='CHECK')
    image,gt,support=D.arrays(experiment,old)
    gt=np.zeros_like(gt)
    new=D.write_source(experiment,v['projects'][a],old['scene_id'],T,'CHECK',image,gt,support,
        geometry=old['geometry'],native_identity=old['native_identity'],provenance=old['provenance'],environment='SYNTHETIC')
    files={s['data']['file'] for s in v['sources'].values() if s['role']=='CHECK'}|{new['data']['file']}
    original=E.checked
    def checked(root,ref):
        assert ref['file'] not in files
        return original(root,ref)
    with patch.object(E,'checked',side_effect=checked):
        p=R.preview(experiment,r)
    E.add_sources(experiment,[new])
    with patch.object(E,'checked',side_effect=checked):
        q=R.preview(experiment,r)
        assert q['training_signature']==p['training_signature']
        assert q['evaluation']['id']!=p['evaluation']['id']
        out=frozen(experiment,q)
        with pytest.raises(RemoteError):R.freeze(experiment,p)
    assert out['plan']['sources'] and all(s['role']=='TRAIN' for s in out['plan']['sources'])


def test_double_freeze_atomic_failure_and_exact_reopen(experiment):
    a=member(experiment,0,[T]);r=request('JOINT_BASE',[a],[T])
    p=R.preview(experiment,r)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:R.freeze(experiment,p),range(2)))
    assert results[0]==results[1]
    v=E.read(experiment);assert len(v['runs'])==len(R.index(v)['entries'])==1
    op=p['operation_id'];run=experiment/results[0]['intent']['run_directory']
    assert read_json(run/'status.json')['state']=='FROZEN'
    assert read_json(run/'control.json')['intent']=='PAUSE'
    p2=R.preview(experiment,r);before=E.read(experiment)['revision']
    with patch.object(E,'update',side_effect=RemoteError('SYN_FAIL','Simulated publication failure')):
        with pytest.raises(RemoteError,match='Simulated'):R.freeze(experiment,p2)
    assert E.read(experiment)['revision']==before
    assert p2['operation_id'] not in E.read(experiment)['runs']
    assert p2['operation_id'] not in R.index(E.read(experiment))['entries']
    with pytest.raises(RemoteError):R.freeze(experiment,p2)
    old=read_json(run/'plan.json');old['seed']+=1;atomic_json(run/'plan.json',old)
    with pytest.raises(RemoteError):R.read_intent(experiment,op)




def test_train_revision_and_late_publication_race(experiment):
    pid=member(experiment,0,[T]);r=request('JOINT_BASE',[pid],[T])
    initial=R.preview(experiment,r)
    value=E.read(experiment);source=next(s for s in E.latest_sources(value) if s['role']=='TRAIN')
    image,gt,support=D.arrays(experiment,source)
    label=gt.copy();label[label>0]+=1
    new=D.write_source(experiment,value['projects'][pid],source['scene_id'],T,'TRAIN',image,label,support,
        geometry=source['geometry'],native_identity=source['native_identity'],provenance=source['provenance'],environment='SYNTHETIC')
    E.add_sources(experiment,[new]);p=R.preview(experiment,r)
    assert p['ready'] and p['training_signature']!=initial['training_signature']
    with pytest.raises(RemoteError):R.freeze(experiment,initial)
    update=E.update
    def race(root,action,**kw):
        # Change only the project's current declaration after staged_binding
        # has performed its final verified preflight and before HEAD publish.
        project=Project(value['projects'][pid]['directory'])
        sample=project.get('sample','current');sample['selected'].append(dict(scene_key='LATE',role='TRAIN'))
        project.put('sample','current',sample);project.close()
        return update(root,action,**kw)
    with patch.object(E,'update',side_effect=race):
        with pytest.raises(RemoteError,match='изменились'):R.freeze(experiment,p)
    assert not E.read(experiment)['runs'] and not R.index(E.read(experiment))['entries']


def test_published_head_after_acknowledgement_failure(experiment):
    pid=member(experiment,0,[T]);p=R.preview(experiment,request('JOINT_BASE',[pid],[T]))
    update=E.update
    def publish_then_fail(root,action,**kw):
        update(root,action,**kw)
        raise RemoteError('SYN_ACK_LOST','Acknowledgement lost after publication')
    with patch.object(E,'update',side_effect=publish_then_fail):
        result=frozen(experiment,p)
    assert R.freeze(experiment,p)==result
    assert len(E.read(experiment)['runs'])==len(R.index(E.read(experiment))['entries'])==1
    run=experiment/result['intent']['run_directory']
    assert read_json(run/'status.json')['state']=='FROZEN'



def test_check_revision_updates_existing_intent_without_training(experiment):
    a=member(experiment,0,[T])
    p=R.preview(experiment,request('JOINT_BASE',[a],[T]))
    old=frozen(experiment,p)
    revision=E.read(experiment)
    check=next(s for s in E.latest_sources(revision) if s['role']=='CHECK')
    image,gt,support=D.arrays(experiment,check)
    new=D.write_source(experiment,revision['projects'][a],check['scene_id'],T,'CHECK',image,np.zeros_like(gt),support,
        geometry=check['geometry'],native_identity=check['native_identity'],provenance=check['provenance'],environment='SYNTHETIC')
    E.add_sources(experiment,[new])
    run=experiment/old['intent']['run_directory']
    original_files={n:file_hash(run/n) for n in ('plan.json','check-plan.json','plan-commit.json','status.json','control.json')}
    current=E.read(experiment);checks={s['data']['file'] for s in current['sources'].values() if s['role']=='CHECK'}
    actual=E.checked
    def checked(root,ref):
        assert ref['file'] not in checks
        return actual(root,ref)
    with patch.object(E,'checked',side_effect=checked):
        result=R.revise_evaluation(experiment,p['operation_id'])
        assert result['intent']==old['intent'] and result['plan']==old['plan']
        assert result['evaluation']==old['evaluation']
        assert result['latest_evaluation']['id']!=result['evaluation']['id']
        assert result['latest_evaluation']['training_signature']==old['intent']['training_signature']
        assert len(result['evaluation_revisions'])==1
        again=R.revise_evaluation(experiment,p['operation_id'])
        assert again==result
    assert len(E.read(experiment)['runs'])==1
    assert {n:file_hash(run/n) for n in original_files}==original_files
    with pytest.raises(RemoteError):L.control(run,'RUN')
    with pytest.raises(RemoteError):L.launch(run,'not-an-executor')


@pytest.fixture
def real_format_training(experiment,tmp_path):
    return _format_training(experiment,tmp_path)


def _format_training(experiment,tmp_path,*,catalog=False):
    """A small synthetic fixture stored in the accepted historical REAL schema.

    The test redirects only the BASE pin to a fixture file; it performs no
    neural update and proves no actual CPSAM/scientific qualification.
    """
    import hashlib,json,tifffile
    from czi_route.learning_catalog_contracts import ORIGIN,supplement
    root=tmp_path/'legacy-input';root.mkdir()
    project=Project(tmp_path/'legacy-project','SYN bytes · legacy REAL format');pid=project.meta('id')
    rows=[];selected=[];files={};arrays={}
    def descriptor(path):
        ref=dict(file=path.relative_to(root).as_posix(),sha256=file_hash(path),bytes=path.stat().st_size)
        files[ref['file']]=ref
        return ref
    z=list(range(9));spacing=[2.,.2,.2]
    labels=np.zeros((9,512,512),np.uint32);labels[1:8,20:30,20:30]=1
    for j in range(2):
        scene=f'fixture-{j}';folder=root/scene;folder.mkdir()
        raw_sha=digest(dict(fixture=scene))
        im=np.broadcast_to(np.linspace(0,1,512,dtype=np.float32),(3,9,512,512)).copy()+j
        tifffile.imwrite(folder/'W.tif',im,metadata={'axes':'CZYX'},photometric='minisblack',compression='deflate')
        w=descriptor(folder/'W.tif')
        atomic_json(folder/'prep.json',dict(source_file_sha256=raw_sha,native_scene_index=0,
            source_item=dict(observed_source_z_0based=z)))
        prep=descriptor(folder/'prep.json')
        source=dict(scene_key=scene,scene_name=scene,role='TRAIN_DEVELOPMENT',W=w,context_W=w,preparation_manifest=prep,targets={})
        project.put('scene',scene,dict(id=scene,source_sha256=raw_sha,selectors={'S':0},source_z=z,
            shape_yx=[512,512],spacing_xyz_um=[.2,.2,2.],channel_map={t:i for i,t in enumerate(TARGETS)}))
        project.put('window',scene,dict(source_z=z,scene_key=scene,source_sha256=raw_sha))
        selected.append(dict(scene_key=scene,role='TRAIN_DEVELOPMENT',core_source_z=z,source_sha256=raw_sha))
        for i,t in enumerate(TARGETS):
            path=folder/t;path.mkdir()
            task=dict(id=scene+'-'+t,scene_key=scene,scene_name=scene,role='TRAIN_DEVELOPMENT',
                target=t,channel_index=i,working_sha256=w['sha256'],view_sha256='fixture-view',
                initial_labels_sha256='fixture-labels',source_Z=z,spacing_zyx_um=spacing)
            np.savez_compressed(path/'snapshot.npz',labels=labels,unknown=np.zeros_like(labels,bool),reviewed=np.ones(9,bool))
            snap=descriptor(path/'snapshot.npz')
            binding={k:task[k] for k in ('id','working_sha256','view_sha256','initial_labels_sha256','source_Z','spacing_zyx_um')}
            h=hashlib.sha256((json.dumps(binding,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()).hexdigest()
            atomic_json(path/'current.json',dict(binding=h,snapshot=snap,reviewed=[True]*9))
            row=dict(task=task,current=descriptor(path/'current.json'),snapshot=snap)
            source['targets'][t]=row
            project.put('annotation_task',task['id'],dict(id=task['id'],scene_key=scene,target=t,
                role='TRAIN_DEVELOPMENT',sample_id='FIXTURE',owner_snapshot=row))
            arrays[scene,t]=(raw_sha,im[i],w,prep,row)
        rows.append(source)
    sample=dict(frozen=True,freeze_id='FIXTURE',selected=selected)
    project.put('sample','current',sample);project.close()
    manifest=root/'input.json';atomic_json(manifest,dict(schema='czi-route.corrected-mac-train-input/1',
        project_id=pid,biological_n=1,input_class='OWNER_SUPPLIED_CORRECTED_TRAIN',CHECK_arrays_read=0,
        sources=rows,files=files))
    if catalog:
        from czi_route import xy_data
        snap=E.project_context(tmp_path/'legacy-project')['snapshot']
        scope=xy_data.scope_from_project(snap,list(TARGETS),'TRAIN')
        manifest=xy_data.freeze(manifest,tmp_path/'train-package',pid,list(TARGETS),'TRAIN',scope=scope)
        project=Project(tmp_path/'legacy-project')
        for task in project.list('annotation_task'):
            task.pop('owner_snapshot')
            project.put('annotation_task',task['id'],task)
        project.close()
    E.add_project(experiment,tmp_path/'legacy-project','SYN-REAL-FORMAT',environment='REAL')
    value=E.read(experiment);registered=[]
    for (scene,t),(raw_sha,image,w,prep,row) in arrays.items():
        source=D.write_source(experiment,value['projects'][pid],scene,t,'TRAIN',image,labels,np.ones_like(labels,np.uint8),
            geometry=dict(source_z=z,spacing_zyx_um=spacing),native_identity=raw_sha,
            provenance=dict(W_sha256=w['sha256'],GT_sha256=row['snapshot']['sha256'],preparation_sha256=prep['sha256'],
                annotation_task_id=row['task']['id'],volume_IDs_confirmed=True,project_sample_sha256=digest(sample),
                project_sample_project_id=pid),environment='REAL',origin=dict(kind=ORIGIN))
        source['acquisition']=dict(source_sha256=raw_sha,selectors={'S':0})
        refs=[E.capture(experiment,root/x['file']) for x in (w,prep,row['snapshot'],row['current'])]
        evidence=dict(data_sha256=source['data']['sha256'])
        if catalog:
            evidence['manifest_sha256']=file_hash(manifest)
            refs.append(E.capture(experiment,manifest))
        source['catalog_evidence']=supplement(experiment,kind='SOURCE',original=evidence,
            files=refs,facts=dict(complete_core=True),missing=[])
        registered.append(source)
    E.add_sources(experiment,registered)
    base=tmp_path/'fixture-base.pt';base.write_bytes(b'NOT CPSAM: isolated format fixture')
    return pid,manifest,base



def test_catalog_restores_local_xy_without_owner_snapshot(experiment,tmp_path,monkeypatch):
    from czi_route import learning_route_freeze as F,xy_data,xy_local
    pid,manifest,base=_format_training(experiment,tmp_path,catalog=True)
    for module in (R,F,xy_local):monkeypatch.setattr(module,'MODEL_SHA256',file_hash(base))
    v=E.read(experiment)
    current=Path(v['projects'][pid]['directory'])
    snap=E.project_context(current)['snapshot']
    selected=[s for s in v['sources'].values() if s['target']==T]
    request=R.defaults('LOCAL_XY_ADAPTIVE',project_id=pid)
    request.update(targets=[T],parents={T:None},replay_projects={T:[]},base_path=str(base))
    original=file_hash(manifest)
    manual=R.preview(experiment,dict(request,legacy_input=str(manifest)))
    assert manual['ready'] and manual['legacy']['catalog_train']['manifest_sha256']==original
    # A user-specified file is authoritative. Never fall back to the catalog.
    assert not R.preview(experiment,dict(request,legacy_input=str(tmp_path/'missing')))['ready']
    changed=read_json(manifest);changed['project_id']='other'
    foreign=tmp_path/'other.json';atomic_json(foreign,changed)
    assert not R.preview(experiment,dict(request,legacy_input=str(foreign)))['ready']
    manifest.rename(tmp_path/'original-unavailable.json')
    p=R.preview(experiment,request)
    assert p['ready'] and p['training_signature']==manual['training_signature']
    assert p['CHECK_arrays_read']==0 and p['dose'][T]['updates_per_epoch']==18
    assert {d['updates_per_epoch'] for d in p['dose'][T]['fold_doses'].values()}=={9}
    out=frozen(experiment,p)
    x=xy_data.validate(out['plan']['input_manifest'],'TRAIN',require_scope=True)
    assert x['targets']==[T] and x['original_manifest_sha256']==original
    assert x['project_binding']['project_id']==pid and x['project_binding']['sample_id']=='FIXTURE'
    assert all(list(row['targets'])==[T] for row in x['sources'])
    # An active conflict cannot be masked by a previously accepted roster.
    foreign=deepcopy(snap)
    next(r for r in foreign['records'] if r['kind']=='sample')['value']['freeze_id']='changed'
    with pytest.raises(RemoteError):
        R._catalog_xy_input(experiment,v,foreign,pid,selected,[T],None)
    wrong=deepcopy(selected)
    wrong[0]['provenance']['annotation_task_id']='another'
    with pytest.raises(RemoteError):
        R._catalog_xy_input(experiment,v,snap,pid,wrong,[T],None)
    missing=deepcopy(snap)
    next(r for r in missing['records'] if r['kind']=='annotation_task' and r['value']['target']==T)['value']['owner_snapshot']={'wrong':True}
    with pytest.raises(RemoteError):
        R._catalog_xy_input(experiment,v,missing,pid,selected,[T],None)


def test_real_format_legacy_xy_and_fixed50_exact_adapter(experiment,real_format_training,tmp_path,monkeypatch):
    from czi_route import learning_route_freeze as F,xy_local,real_training
    from czi_route.xy_protocol import FIXED
    pid,manifest,base=real_format_training
    sha=file_hash(base)
    # Only the fixture's local pin is relocated; the released protocol and
    # exact engine readers still run as written.
    for module in (R,F,xy_local,real_training):monkeypatch.setattr(module,'MODEL_SHA256',sha)
    r=R.defaults('LOCAL_XY_FIXED100',project_id=pid,environment='REAL')
    r.update(targets=[T],parents={T:None},replay_projects={T:[]},base_path=str(base),legacy_input=str(manifest))
    p=R.preview(experiment,r);assert p['ready'],p['blockers']
    out=frozen(experiment,p)
    assert out['intent']['legacy']['registered_arrays_used']
    snap,_=E.project_snapshot(E.read(experiment)['projects'][pid]['directory'])
    direct=xy_local.create(tmp_path/'direct-xy',pid,FIXED,[T],input_path=manifest,base=base,auto_check=False,project_snapshot=snap)
    expected=read_json(direct/'launch-plan.json')
    assert out['plan']['input_sha256']==expected['input_sha256']
    assert out['plan']['recipe_sha256']==expected['recipe_sha256']
    # L03 uses the preserved actual input bytes and the original normalizer.
    from czi_route import learning_route_calibration as calibration
    profiles=calibration.legacy(experiment/out['intent']['run_directory'],out['intent'],out['plan'])
    assert len(profiles[T]['sources'])==2 and profiles[T]['final']['fit']==out['intent']['legacy']['effective_scenes']
    assert all(r['normalization']['source_z']==list(range(9)) and r['normalization']['P99_8']>r['normalization']['P1'] for r in profiles[T]['sources'])
    # A mixed legacy roster can change only CHECK metadata in the same file.
    # The exact original manifest remains part of the engine plan, but the
    # scientific gradient signature depends on the selected TRAIN closure.
    original=read_json(manifest);mixed=deepcopy(original)
    mixed['schema']='czi-route.corrected-mac-roster/1'
    mixed['sources'].append(dict(scene_key='CHECK_ONLY',role='CHECK_DEVELOPMENT'))
    atomic_json(manifest,mixed);again=R.preview(experiment,r)
    assert again['ready'] and again['training_signature']==p['training_signature']
    assert again['legacy']['input_ref']['sha256']!=p['legacy']['input_ref']['sha256']
    atomic_json(manifest,original)
    r=R.defaults('HISTORICAL_3D_FIXED50',project_id=pid,environment='REAL')
    r.update(base_path=str(base),legacy_input=str(manifest))
    p=R.preview(experiment,r);assert p['ready'],p['blockers']
    out=frozen(experiment,p)
    direct=real_training.create_run(E.read(experiment)['projects'][pid]['directory'],manifest,base)
    actual=read_json(direct/'plan.json')
    for key in ('protocol_sha256','epochs','updates_per_target','sections_per_epoch','targets','sources','input_manifest_sha256','base_checkpoint_sha256'):
        assert out['plan'][key]==actual[key]
    assert out['plan']['updates_per_target']==2500
    profiles=calibration.legacy(experiment/out['intent']['run_directory'],out['intent'],out['plan'])
    assert set(profiles)==set(TARGETS)
    assert all(p['dose']['fixed_updates']==2500 and not p['folds'] and len(p['sources'])==2 for p in profiles.values())
    from czi_route.core import RouteError
    run=experiment/out['intent']['run_directory']
    for action in (lambda:real_training.control_run(run,'RUN'),lambda:real_training.launch_service(run,'not-an-executor'),
                   lambda:real_training.supervise(run)):
        with pytest.raises(RouteError,match='План закреплён'):action()
    assert read_json(run/'run.json')['state']=='FROZEN'
    assert not E.read(experiment)['runs']


def test_multi_engine_projection_and_portable_reopen(experiment,tmp_path):
    from czi_route import experiment_portable as portability
    a,b=[member(experiment,i,[T]) for i in range(2)]
    r=request('JOINT_BASE',[a,b],[T],mode='ADAPTIVE')
    preview=R.preview(experiment,r)
    old=L.create(experiment,tmp_path/'old-direct',preview['source_ids'],[T],route='XY',mode='ADAPTIVE',
        model_engine='ANALYTICAL',workflow_version=2,auto_check=False)
    direct=read_json(old/'plan.json')
    p=R.preview(experiment,r);result=frozen(experiment,p)
    for field in ('sources','initializations','folds','dose','recipe_sha256','training_signature','model_engine','seed'):
        assert result['plan'][field]==direct[field]
    path=tmp_path/'bundle.zip';portability.export(experiment,path)
    received=tmp_path/'received';portability.intake(path,received)
    reopened=R.read_intent(received,p['operation_id'])
    assert reopened['intent']==result['intent'] and reopened['plan']==result['plan']
    assert reopened['availability']=='ARCHIVED_PLAN_ONLY'
    with pytest.raises(RemoteError):R.freeze(received,p)


def test_malformed_route_rejected_before_reservation(experiment):
    pid=member(experiment,0,[T]);r=request('JOINT_BASE',[pid],[T])
    for bad in (dict(r,preset=[]),dict(r,targets=[{}]),dict(r,source_ids=[{}])):
        with pytest.raises(RemoteError):R.preview(experiment,bad)
    with pytest.raises(RemoteError):R.preview(experiment,r,op='')
    assert not (experiment/'training-routes').exists()
