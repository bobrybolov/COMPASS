"""L04: role-only four-member calibration and acquired context handoff.

The CI U0 double is explicitly analytical. A separate live Ubuntu run exercises
the pinned uSegment3D environment and the real U0 worker.
"""
from copy import deepcopy
from pathlib import Path
import sys

import numpy as np
from scipy import ndimage
import pytest

from learning_z_fixture import create,member
from czi_route import (experiment_manager as E,learning_z as Z,learning_z_jobs as J,
    learning_observed as O,learning_assembly as A,learning_data as D,
    learning_run as L,learning_results as Q,learning_check3d_v2 as Q3,
    learning_application as APP,learning_application_return as RET)
from czi_route import xy_volume_useg as U,xy_volume_input as I
from czi_route.core import TARGETS,atomic_json,file_hash
from czi_route.remote_contracts import digest,read_json,RemoteError
from czi_route.analysis_contracts import sealed
from czi_route.xy_protocol import PROFILE
from czi_route.learning_route import ANALYTICAL_BASE
from czi_route.learning_backend import SyntheticBackend

T=TARGETS[0]

@pytest.fixture
def sidecar(tmp_path,monkeypatch):
    path=tmp_path/'sidecar/bin/python';path.parent.mkdir(parents=True);path.touch()
    atomic_json(path.parent.parent/'source-pin.json',dict(fixture=True))
    monkeypatch.setattr(U,'verify_environment',lambda _:dict(state='SYNTHETIC_STUB_NOT_USEG'))
    # No fake scientific qualification: only CI wiring/numeric graph tests.
    def execute(labels,profile,folder,python,boundary,progress):
        boundary()
        return ndimage.label(labels>0)[0].astype(np.uint32),dict(fixture='NOT_USEG',state='COMPLETE')
    monkeypatch.setattr(U,'execute',execute)
    monkeypatch.setattr(J,'probe',lambda python,up,neural:J.runtime(up,neural))
    return str(path)


def selected(root,sidecar,targets=(T,),extent=O.CONTEXT):
    p=J.preview(root,targets=targets,environment='SYNTHETIC',extent=extent,useg_python=sidecar)
    assert p['ready'],p['blockers']
    g=J.freeze(root,p['plan']);J._set_control(g,'RUN')
    v=J.run(g)
    assert v['state']['state']=='FROZEN',v['state']
    return g,v


def test_roster_24_role_only_missing_gt_and_context(tmp_path,monkeypatch):
    root=tmp_path/'exp';pids=create(root);v=E.read(root)
    # Identical SYN W/GT can have identical file hash across roles. Force the
    # guard at the role-bearing API, not on a content-addressed identical blob.
    arrays=D.arrays
    def guarded(root,source,**kw):
        assert source['role']=='TRAIN'
        return arrays(root,source,**kw)
    monkeypatch.setattr(D,'arrays',guarded)
    p=Z.preview(root,environment='SYNTHETIC')
    assert p['ready'] and p['expected_units']==24
    assert all(len(r['fields'])==8 and len(r['members'])==4 for r in p['rosters'].values())
    monkeypatch.setattr(D,'arrays',arrays)
    missing=member(root,5,targets=TARGETS[:2],volume=False)
    p=Z.preview(root,environment='SYNTHETIC')
    assert not p['ready'] and any(r['project_id']==missing for r in p['blockers'])
    pid=member(root,6,targets=[T],context=False)
    p=Z.preview(root,environment='SYNTHETIC',project_ids=[pid],targets=[T])
    assert not p['ready'] and any(r['code']=='XZ_CONTEXT_REQUIRED' for r in p['blockers'])
    assert Z.preview(root,environment='SYNTHETIC',project_ids=[pid],targets=[T],extent=O.CORE)['ready']


def test_equal_n_guards_and_ties():
    fields=[dict(source_id=str(i),biological_unit_id='A' if i<3 else 'B') for i in range(4)]
    score=lambda ap:dict(AP50=ap,AP75=.9,split=2,merge=2,count=2)
    guards=[score(.5)]*4;scores=[score(.2)]*3+[score(1.)]
    good=[dict(source_id=f['source_id'],score=s) for f,s in zip(fields,scores)]
    r=Z.result(0,good,guards,fields)
    assert r['admitted'] and r['mean_AP50']==pytest.approx(.6)
    assert Z.result(0,good[::-1],guards[::-1],fields[::-1])==dict(r,observations=good[::-1])
    for key,value in [('AP75',.87),('split',4),('merge',4),('count',4)]:
        x=deepcopy(good);x[0]['score']=dict(x[0]['score'],**{key:value})
        assert not Z.result(0,x,guards,fields)['admitted']
    unknown=deepcopy(good);unknown[0]=dict(source_id='0',error='USEG_UNSUPPORTED_FOREGROUND')
    r0=Z.result(0,unknown,guards,fields);assert not r0['admitted'] and r0['mean_AP50'] is None
    unknown[0]['error']='USEG_TIME_LIMIT'
    with pytest.raises(RemoteError):Z.result(0,unknown,guards,fields)
    methods={m:dict(results=[r],chosen=0) for m in reversed(Z.S.METHODS)}
    assert Z.S.winner(methods)=='G0'
    methods['G1']=dict(results=[dict(r,mean_AP50=.8)],chosen=0)
    assert Z.S.winner(methods)=='G1'
    methods['U0']=dict(results=[dict(r,mean_AP50=.9)],chosen=0)
    assert Z.S.winner(methods)=='U0'
    for m in methods:methods[m]['chosen']=None
    assert Z.S.winner(methods) is None


def test_full_common_z_4x2x3_frozen_cache_and_check_only_change(tmp_path,sidecar,monkeypatch):
    root=tmp_path/'exp';pids=create(root)
    calls=[];original=O._infer
    def infer(backend,weight_path,expected,image,g,path,boundary):
        assert expected['source']['role']=='TRAIN'
        calls.append(expected['source']['target'])
        return original(backend,weight_path,expected,image,g,path,boundary)
    monkeypatch.setattr(O,'_infer',infer)
    g,v=selected(root,sidecar,TARGETS)
    assert len(calls)==24 and set(v['reports'])==set(TARGETS)
    assert all(x['winner'] and len(x['binding']['inputs'])==8 and len(x['guards'])==8
               and all(len(m['results'])<=12 for m in x['methods'].values()) for x in v['reports'].values())
    frozen=Z.read_set(v['selected_path']);assert frozen['targets']==list(TARGETS)
    # Different per-channel winners are independently frozen. These are
    # intentionally synthetic score fixtures, not actual performance claims.
    custom={}
    for t,m in zip(TARGETS,Z.S.METHODS):
        original=v['reports'][t];fields=original['binding']['roster']['fields']
        guard=dict(AP50=.5,AP75=.5,split=0,merge=0,count=0);guards=[guard]*len(fields)
        methods={}
        for method,table in original['parameters'].items():
            metric=dict(guard,AP50=.9 if method==m else .6)
            obs=[dict(source_id=f['source_id'],score=metric) for f in fields]
            rr=[Z.result(i,obs,guards,fields) for i,_ in enumerate(table)]
            methods[method]=dict(results=rr,chosen=Z.S.best_candidate(rr))
        custom[t]=sealed(dict(original,guards=guards,methods=methods,winner=m,decision=Z.decision(methods)))
    path=Z.freeze(custom,tmp_path/'different',targets=TARGETS,scope='ALL_ACTIVE')
    assert [Z.read_set(path)['profiles'][t]['method'] for t in TARGETS]==list(Z.S.METHODS)
    with pytest.raises(RemoteError):Z.freeze({T:custom[T]},tmp_path/'partial',targets=TARGETS,scope='ALL_ACTIVE')
    assert not (tmp_path/'partial'/'selected-set.json').exists()
    a=A.from_selected_set(root,v['selected_path'],pids);assert a['schema']==A.COMMON_SCHEMA
    p=read_json(g/'plan.json');deadline=read_json(g/'budget.json')['deadline']
    assert J.freeze(root,p)==g and J.run(g)['selected']==frozen and len(calls)==24
    accepted=J.preview(root,targets=TARGETS,environment='SYNTHETIC',useg_python=sidecar,
                       archive=root/'common-z'/'base-cache')
    assert accepted['ready'] and len(accepted['plan']['archives'])==24 and accepted['plan']['base'] is None
    offline=J.freeze(root,accepted['plan'])
    assert len(list((offline/'archive').glob('*/input.json')))==24 and len(calls)==24
    def revise_gt(source, comment):
        # Change the actual reference payload, not just its metadata. Preserve
        # the declared role, physical grid and acquired W on every layer.
        w, gt, support = D.arrays(root, source)
        with np.load(E.checked(root, source['data']), allow_pickle=False) as payload:
            context = payload['context_image']
        edited = gt.copy()
        edited[tuple(np.argwhere(edited > 0)[0])] = 0
        assert not np.array_equal(edited, gt)
        row = D.write_source(root, E.read(root)['projects'][source['project_id']],
            source['scene_id'], source['target'], source['role'], w, edited, support,
            geometry=source['geometry'], native_identity=source['native_identity'],
            provenance=dict(source['provenance'], comment=comment),
            environment=source['environment'], context_image=context)
        assert row['data']['sha256'] != source['data']['sha256']
        E.add_sources(root, [row])
        latest = next(x for x in E.latest_sources(E.read(root))
                      if (x['project_id'], x['scene_id'], x['target'], x['role']) ==
                         (source['project_id'], source['scene_id'], source['target'], source['role']))
        assert latest['id'] != source['id'] and latest['data'] == row['data']
    # A CHECK-only new GT revision must not affect selection or BASE cache.
    current=E.read(root);source=next(x for x in E.latest_sources(current) if x['role']=='CHECK')
    revise_gt(source, 'SYN revised CHECK only')
    assert Z.fresh_rosters(root,p['rosters'])
    assert A.from_selected_set(root,v['selected_path'],pids)==a
    assert read_json(g/'budget.json')['deadline']==deadline
    # Explicit transfer vs new n. Old TRAIN and selected set remain useful.
    new=member(root,5)
    with pytest.raises(RemoteError,match='перенос'):A.from_selected_set(root,v['selected_path'],pids+[new])
    transferred=A.from_selected_set(root,v['selected_path'],pids+[new],allow_transfer=True)
    assert transferred['transferred_project_ids']==[new]
    # Changing TRAIN outside the frozen calibration roster must not change
    # the selected method or the explicitly transferred assembly authority.
    outside=next(x for x in E.latest_sources(E.read(root))
                 if x['role']=='TRAIN' and x['project_id']==new and x['target']==T)
    revise_gt(outside, 'SYN changed TRAIN of transferred n')
    assert A.freshness(root,a) and A.freshness(root,transferred)
    # Select the exact frozen source, not the first globally registered TRAIN
    # (UUID ordering may put the new n first). GT edits in this roster must
    # invalidate both authorities, without changing the historical archive.
    frozen_source=p['rosters'][T]['fields'][0]['source_id']
    train=next(x for x in E.latest_sources(E.read(root)) if x['id']==frozen_source)
    assert train['role']=='TRAIN' and train['project_id'] in pids
    revise_gt(train, 'SYN changed calibrated TRAIN')
    for authority in (a,transferred):
        with pytest.raises(RemoteError) as error:A.freshness(root,authority)
        assert error.value.code=='LEARNING_ASSEMBLY_STALE'
    assert Z.read_set(v['selected_path'])==frozen


def test_partial_and_pause_resume(tmp_path,sidecar,monkeypatch):
    root=tmp_path/'exp';create(root,2,targets=[T],check=1)
    p=J.preview(root,targets=[T],environment='SYNTHETIC',useg_python=sidecar)
    assert p['ready'],p['blockers']
    g=J.freeze(root,p['plan']);J._set_control(g,'RUN')
    def pause(**kw):
        if kw.get('stage')=='Z_COMPARE_TRAIN' and kw['completed']==3:J._set_control(g,'PAUSE')
    first=J.run(g,progress=pause)
    assert first['state']['state']=='PAUSED' and first['selected'] is None
    deadline=first['budget']['deadline']
    J._set_control(g,'RUN')
    original=Z.R.assemble
    monkeypatch.setattr(O,'_infer',lambda *a,**k:pytest.fail('BASE repeated'))
    def incomplete(path,profile,*args,**kw):
        if profile['method']=='U0':return dict(state='PARTIAL_SOLUTION')
        return original(path,profile,*args,**kw)
    monkeypatch.setattr(Z.R,'assemble',incomplete)
    second=J.run(g)
    assert second['state']['state']=='ERROR' and second['selected'] is None and second['budget']['deadline']==deadline
    assert second['state']['error_code']=='XZ_PARTIAL'
    monkeypatch.setattr(Z.R,'assemble',original)
    v=J.run(g);assert v['state']['state']=='FROZEN' and v['budget']['deadline']==deadline


def test_cache_exact_and_observed_check_application(tmp_path,sidecar,monkeypatch):
    root=tmp_path/'exp';pids=create(root,2,targets=[T],check=1)
    g,v=selected(root,sidecar)
    authority=A.from_selected_set(root,v['selected_path'],pids)
    from czi_route import learning_z_archive as H
    report=v['reports'][T];binding=report['binding'];r=binding['roster']
    seal=lambda x:dict(x,sha256=digest(x))
    positions=sorted(range(len(r['fields'])),key=lambda i:(r['fields'][i]['project_id'],r['fields'][i]['scene_id']))
    oldfields=[{k:r['fields'][i][k] for k in ('project_id','scene_id','target','role','biological_unit_id','native_identity',
        'source_id','GT_sha256','preparation_sha256')} for i in positions]
    oldroster=seal(dict(schema=H.ROSTER,experiment_id=r['experiment_id'],target=T,members=r['members'],fields=oldfields))
    oldinputs=[dict(binding['inputs'][i],**{k:f[k] for k in f if k not in binding['inputs'][i]}) for f,i in zip(oldfields,positions)]
    oldbinding=seal(dict(roster=oldroster,inputs=oldinputs,spacing=r['spacing_zyx_um'],environment=r['environment'],
        runtimes=binding['runtimes'],recipe_sha256=Z.P.RECIPE_SHA,policy_sha256=digest(H.POLICY)))
    guards=[report['guards'][i] for i in positions];methods={}
    for m,p in report['methods'].items():
        result=[H.candidate(j,[row['observations'][i] for i in positions],guards,oldfields) for j,row in enumerate(p['results'])]
        methods[m]=dict(results=result,chosen=Z.S.best_candidate(result))
    winner=Z.S.winner(methods);decision=Z.S.decision(methods)
    if decision['reason']=='MAX_EQUAL_TRAIN_MEAN_AP50':decision['reason']='MAX_EQUAL_MOUSE_MEAN_TRAIN_AP50'
    legacy=seal(dict(schema=H.REPORT,binding=oldbinding,scales=report['scales'],distributions=[report['distributions'][i] for i in positions],
        parameters=report['parameters'],guards=guards,methods=methods,winner=winner,decision=decision,state='SELECTED',
        CHECK_used=False,scientific_qualification=False))
    profile=dict(schema=H.PROFILE,method=winner,parameters=legacy['parameters'][winner][methods[winner]['chosen']],environment_kind='SYNTHETIC',
        calibration=dict(role='TRAIN',CHECK_used=False,target=T,spacing_zyx_um=r['spacing_zyx_um'],binding=dict(runtime=binding['runtimes'][winner]),
        sources=[f['scene_id'] for f in oldfields],report=legacy),scientific_qualification=False)
    archive=tmp_path/'historical.json';atomic_json(archive,seal(dict(schema=H.SET,experiment_id=r['experiment_id'],targets=[T],profiles={T:profile},
        CHECK_used=False,scientific_qualification=False)))
    assert H.read_set(archive)['profiles'][T]==profile
    with pytest.raises(RemoteError):A.from_selected_set(root,archive,pids)
    assert A.from_selected_set(root,archive,pids,legacy_extent=O.CONTEXT)['selection_schema']==H.SET
    # The historical BASE cache can be opened without a network or a model.
    f=v['plan']['rosters'][T]['fields'][0];s=f['source'];runtime=v['plan']['base_runtimes'][T]
    old=O.prediction(root/'common-z/base-cache',g/'pool',s,O.CORE,ANALYTICAL_BASE,PROFILE,runtime)
    assert old['cache_hit']
    with pytest.raises(RemoteError):O.prediction(root/'common-z/base-cache',g/'pool',s,O.CORE,'a'*64,PROFILE,runtime,archive=old['path'])
    # A fresh common CHECK never uses copied or training GT as its prediction.
    ids=[x['id'] for x in E.latest_sources(E.read(root)) if x['role']=='TRAIN']
    run=L.create(root,tmp_path/'runs',ids,[T],model_engine='ANALYTICAL',workflow_version=2,auto_check=False)
    L.execute(run);before=file_hash(run/'plan.json');new_plan=Q.set_check_assembly(run,root,authority,useg_python=sidecar)
    from czi_route.learning_workflow import check_executor
    from czi_route.server.qualification import code_identity
    assert check_executor(L.plan(run),new_plan)==code_identity()
    assert Q.set_check_assembly(run,root,authority,useg_python=sidecar)==new_plan
    xy=Q.check(run)
    assert xy['completed_rows']==4 and xy['numeric_complete'];assert file_hash(run/'plan.json')==before
    full=Q3.execute(run,authority,python=sidecar,xy=xy)
    assert full['completed_rows']==4 and full['numeric_complete']
    for row in xy['rows']:
        u=Q.read_unit(run/row['unit_file'])
        assert u['binding']['xy_support_policy']==O.CONTEXT and u['xy_observed']['binding']['grid']['core_indices']==list(range(2,11))
    # A CPU CHECK packet contains full observed XY payloads, but no
    # TRAIN arrays or inference weights; acceptance binds those exact arrays.
    from czi_route import learning_check3d_remote as R3,learning_remote as LR
    from czi_route.learning_workflow import read_check
    import shutil
    source=read_check(run)['sources'][0]
    files,args=LR.payload(run,T,LR.CHECK3D,source=source)
    observed_names=[n for n in args['files'] if n.endswith('/xy-observed.npz')]
    assert len(observed_names)==2
    assert set(n for n in args['files'] if n.startswith('pool/'))=={'pool/'+source['data']['file']}
    remote=tmp_path/'cpu-return';remote.mkdir()
    for name,path in files.items():
        dest=remote/('plan.json' if name=='learning-plan.json' else name)
        dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(path,dest)
    server=R3.server(remote,L.plan(run),args,python=sidecar,boundary=lambda:None,progress=lambda **_:None)
    assert server['completed_rows']==2
    for row in [r for r in full['rows'] if r['source_id']==source['id']]:
        d=(run/row['unit_file']).parent
        d.rename(tmp_path/('old-'+d.name))
    restored=R3.accept(run,remote,dict(source_id=source['id'],target=T,rows=server['rows'],missing=server['missing']))
    assert restored['completed_rows']==4 and restored['numeric_complete']
    # PROJECT has no GT. Retain original fields and halo-only objects.
    models=read_json(run/'registered-models.json')
    app=APP.create(root,tmp_path/'apps',pids,models,assembly=authority,useg_python=sidecar)
    report=APP.execute(app,sidecar_python=sidecar)
    assert report['analysis_inputs_complete'],report
    for row in report['rows']:
        u,mask=RET.read_unit(app/row['unit_file'],arrays=True)
        assert mask.shape==(9,20,20) and 'xy-observed.npz' in u['files']
        folder=(app/row['unit_file']).parent
        objects=read_json(folder/'objects.json')
        assert any(o['halo_only'] for o in objects) and sum(not o['halo_only'] for o in objects)==u['object_count_core']
        with np.load(folder/'assembly/labels-context.npz',allow_pickle=False) as a:
            assert np.array_equal(a['labels'][2:11],mask)
    # Reopening doesn't rerun inference; removing context breaks portable return.
    monkeypatch.setattr(O,'_infer',lambda *a,**k:pytest.fail('duplicate inference'))
    assert APP.execute(app,sidecar_python=sidecar)['analysis_inputs_complete']
    unit=app/report['rows'][0]['unit_file']
    (unit.parent/'xy-observed.npz').unlink()
    with pytest.raises(RemoteError):RET.read_unit(unit)


def test_missing_halo_bad_core_and_orthogonal(tmp_path):
    root=tmp_path/'exp';pid=create(root,1,targets=[T])[0]
    s=next(x for x in E.latest_sources(E.read(root)) if x['role']=='TRAIN')
    img,sup,g=O.neutral(root,s,O.CONTEXT)
    assert img.shape[0]==13 and g['core_indices']==list(range(2,11))
    damaged=deepcopy(s);damaged['geometry']['core_indices']=[3,4,5,6,7,8,9,10,11]
    with pytest.raises(RemoteError):O.grid_for(damaged,O.CONTEXT)
    from czi_route.full_route_data import save_npz
    p=tmp_path/'bad.npz';core=img[2:11].copy();core[0,0,0]=.123
    save_npz(p,dict(image=core,context_image=img,support=np.ones_like(core,np.uint8)))
    with pytest.raises(RemoteError):O.neutral_file(p,s,O.CONTEXT)
