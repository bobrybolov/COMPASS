"""L05 independent numerical/closure tests; no research images or weights."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
import numpy as np
import pytest

from czi_route import (experiment_manager as E, learning_run as L, learning_results as Q,
    learning_evaluation as V, learning_evaluation_report as Report, learning_data as D,
    learning_assembly as A, learning_check3d_v2 as C3, learning_check_metrics as M,
    learning_observed as O, experiment_p10 as P10, measurement_guard_auto as H)
from czi_route.core import TARGETS,file_hash,atomic_json
from czi_route.remote_contracts import RemoteError,read_json,digest
from czi_route.learning_workflow import read_check
from czi_route.learning_backend import SyntheticBackend
from learning_z_fixture import create,member,synthetic_p10_training

T=TARGETS[0]

def train(root,folder,pids,*,parent=None,route='XY',targets=(T,)):
    ids=[s['id'] for s in E.latest_sources(E.read(root)) if s['role']=='TRAIN'
         and s['project_id'] in pids and s['target'] in targets]
    run=L.create(root,folder,ids,list(targets),model_engine='ANALYTICAL',workflow_version=2,
                 auto_check=False,route=route,initializations={t:[parent[t]] for t in targets} if parent else None)
    state=L.execute(run);assert state['state']=='COMPLETE',state
    return run,read_json(run/'registered-models.json')

def test_pairwise_oracles_and_missing_denominators():
    ev=dict(arms={T:[{'variant':'BASE'},{'variant':'CHILD'}]},route='XY',assembly_mode='COMMON_Z',targets=[T],
            previous_n={T:['A']},current_n={T:['B']},unknown_rosters=[])
    def row(n,seat,variant,ap,count,volume):
        return dict(target=T,level='3D',variant=variant,seat=seat,source_id=seat,project_id=n,scene_id=seat,
            biological_unit_id=n,state='MEASURED',conditions={'support':seat},metrics={'AP50':ap,'AP75':ap,'count_error':count},
            endpoints={'P10':dict(state='READY',N_GT=3,N_pred=3+count,V_um3=volume,frame={'seat':seat},reference_id='f')})
    rows=[row('A','a1','BASE',0,0,100_000),row('A','a2','BASE',0,0,300_000),
          row('A','a1','CHILD',0,2,100_000),row('A','a2','CHILD',0,-1,300_000),
          row('B','b1','BASE',0,0,100_000),row('B','b1','CHILD',1,0,100_000)]
    pair=M.paired_summary(rows,ev)['pairs'][0];a=pair['animals'][0]
    assert a['P10']['full']['after']['delta_rho_mm3']==2500
    assert a['P10']['full']['after']['MAE_N']==1.5
    assert pair['macro']['ALL']['metrics']['AP50']['full_mean']==.5
    rows[-1]['state']='HELD'
    pair=M.paired_summary(rows,ev)['pairs'][0]
    assert pair['macro']['ALL']['metrics']['AP50']['full_mean'] is None
    assert pair['macro']['ALL']['metrics']['AP50']['available_mean']==0
    absolute=next(a for a in M.paired_summary(rows,ev)['absolute'] if a['variant']=='CHILD')
    # A stale READY endpoint in a held row cannot enter a density denominator.
    assert absolute['animals'][-1]['P10']['available'] is None
    rows[-1]['state']='MEASURED'
    rows[-2]['conditions']=rows[-1]['conditions']=None
    assert M.paired_summary(rows,ev)['pairs'][0]['fields'][-1]['metrics']['AP50']['delta'] is None
    rows[-1]['state']='MEASURED';rows[-1]['conditions']={'support':'different'}
    assert M.paired_summary(rows,ev)['pairs'][0]['fields'][-1]['reason']=='DIFFERENT_CHECK_OPERATOR_OR_SUPPORT'

def test_multi_arm_generation_and_p10(tmp_path,monkeypatch):
    root=tmp_path/'exp';a,b=create(root,2,targets=[T],check=4)
    parent,old=train(root,tmp_path/'runs',[a])
    child,current=train(root,tmp_path/'runs',[b],parent=old)
    snapshot=E.read(root);assembly=A.synthetic(snapshot['experiment_id'],[a,b],[T],[1.,.5,.5])
    with patch.object(H,'project_training',side_effect=synthetic_p10_training):
        P10.freeze(root,[a,b],'SYNTHETIC')
    before=file_hash(child/'plan.json')
    calls=[]
    original=O._infer
    def inference(*args,**kwargs):
        calls.append(1)
        return original(*args,**kwargs)
    monkeypatch.setattr(O,'_infer',inference)
    # Metadata preview and freeze must not read any CHECK arrays.
    real_arrays=D.arrays
    def guard_arrays(root,source,**kw):
        assert source['role']=='TRAIN'
        return real_arrays(root,source,**kw)
    with monkeypatch.context() as mp:
        mp.setattr(D,'arrays',guard_arrays)
        shown=V.preview(child,root,scope='CONTRIBUTING',extras={T:[old[T],current[T]]},assembly=assembly,assembly_mode='OWN_Z')
        assert len(shown['roster'])==8 and shown['evaluation']['logical_units']==40
        assert set(shown['evaluation']['previous_n'][T])=={'n0'} and set(shown['evaluation']['current_n'][T])=={'n1'}
        selected=V.freeze(child,root,shown)
    assert file_hash(child/'plan.json')==before
    xy=Q.check(child);assert xy['completed_rows']==40,xy['missing']
    assert len(calls)==8*len({a['weights']['sha256'] for a in selected['evaluation']['arms'][T]})
    # The frozen runtime must be read exactly once per target and snapshot.
    from czi_route import learning_check
    with patch.object(Q,'check_runtime',wraps=Q.check_runtime) as runtime:
        assert learning_check.collect(child)==xy
        assert runtime.call_count==1
    publications=[]
    def record_progress(**event):
        if event['stage']=='CHECK_3D':publications.append(event['completed'])
    volume=C3.execute(child,assembly,xy=xy,progress=record_progress)
    assert volume['completed_rows']==40,volume['missing']
    assert publications[0]>=1 and publications[-1]==40 and len(publications)<=9
    # The previous generation is immutable. A reused stamp for a different
    # arm or a newly missing observation may not inherit a valid binding.
    cache={}
    assert C3.collect(child,xy,assembly,unit_cache=cache)==volume
    foreign=deepcopy(xy);foreign['rows'][0]['unit_sha256']='f'*64
    damaged=C3.collect(child,foreign,assembly,unit_cache=cache)
    assert damaged['completed_rows']==39
    assert any(r['state']=='CHECK_CLOSURE_INVALID' for r in damaged['missing'])
    assert C3.collect(child,xy,assembly,unit_cache=cache)==volume
    report=Report.publish(child);assert report['completed']==80,[(r['state'],r['reason']) for r in report['rows']]
    assert Report.read(child)==report and file_hash(child/'plan.json')==before
    from czi_route.server import qualification
    with monkeypatch.context() as mp:
        mp.setattr(qualification,'code_identity',lambda:'f'*64)
        with pytest.raises(RemoteError) as change:Report.publish(child)
        assert change.value.code=='LEARNING_SOURCE_CHANGED' and Report.read(child)==report

    ready=[r for r in report['rows'] if r['level']=='3D']
    assert all(r['endpoints']['P10']['state']=='READY' for r in ready),[r['endpoints']['P10'] for r in ready]
    assert all(r['endpoints']['RAW_MASK_J']['state']=='NOT_APPLICABLE' for r in ready)
    # A correctly re-sealed report must still agree with its generation,
    # exposure history, actual prediction, Z assembly and endpoint receipts.
    from czi_route.analysis_contracts import sealed
    original=read_json(child/'EVALUATION_HEAD.json')
    report_file=child/original['file']
    inputs=set(Report.dependencies(child,report_file))
    assert any(p.parent.name=='measurements' for p in inputs)
    assert any(p.parent.parent.name=='check-runtime' for p in inputs)
    for change in ('look','volume','conditions','qualification','relation','state','unit','profile','swap_seat'):
        forged=deepcopy(report)
        row=next(r for r in forged['rows'] if r['level']=='3D')
        if change=='look':
            row['check_look']='MODEL_ASSISTED' if row['check_look']!='MODEL_ASSISTED' else 'NO_RECORDED_LOOK'
        if change=='volume':row['endpoints']['P10']['V_um3']+=1
        if change=='conditions':row['conditions']['runtime_sha256']='a'*64
        if change=='qualification':forged['scientific_qualification']=True
        if change=='relation':row['relation']='OTHER'
        if change=='state':forged['state']='PARTIAL'
        if change=='profile':row['inference_profile_sha256']='f'*64
        if change=='swap_seat':
            second=next(r for r in forged['rows'] if r['level']=='3D' and r['variant']==row['variant'] and r['seat']!=row['seat'])
            row['seat'],second['seat']=second['seat'],row['seat']
        if change=='unit':
            original_xy=next(x for x in forged['rows'] if x['level']=='XY' and x['seat']==row['seat'] and x['variant']==row['variant'])
            for k in ('unit_file','unit_sha256','metrics'):row[k]=original_xy[k]
        if change=='swap_seat':
            with pytest.raises(RemoteError):
                M.paired_summary(forged['rows'],forged['evaluation'])
        else:
            forged['statistics']=M.paired_summary(forged['rows'],forged['evaluation'])
        forged=sealed(forged)
        path=report_file.parent/(digest(forged)+'.json')
        assert path!=report_file
        atomic_json(path,forged)
        with pytest.raises(RemoteError):
            Report.read(child,path=path,metadata_only=True)
    assert read_json(child/'EVALUATION_HEAD.json')==original
    assert Report.read(child,metadata_only=True)==report
    assert len({r['unit_file'] for r in xy['rows']})<len(xy['rows'])
    assert all(r['CHECK_selection'] is False for r in xy['rows'])
    again=V.preview(child,root,scope='NEW',assembly=assembly,assembly_mode='OWN_Z')
    assert again['evaluation']['projects']==[b] and any(c['check_look']=='HISTORICAL' for c in again['evaluation']['claims'].values())
    # A missing logits/flows closure is not a successful returned unit.
    from czi_route.learning_check import collect
    import shutil
    missing=(child/xy['rows'][0]['unit_file']).parent/'xy-observed.npz'
    backup=tmp_path/'observed.npz';shutil.move(missing,backup)
    with pytest.raises((OSError,RemoteError)):Report.read(child)
    assert C3.collect(child,xy,assembly,unit_cache=cache)['completed_rows']<40
    partial=collect(child);assert partial['completed_rows']<40
    assert any(r['state']=='CHECK_CLOSURE_INVALID' for r in partial['missing'])
    C3.collect(child,partial,assembly)
    assert Report.publish(child)['state']=='PARTIAL'
    shutil.move(backup,missing)
    complete=collect(child)
    C3.collect(child,complete,assembly)
    assert Report.publish(child)['completed']==80


# Import the analytical U0 fixture used in L04; the real uSegment3D runtime
# is tested separately via the actual Ubuntu desktop.
from test_learning_common_z import sidecar,selected


def test_common_release_admission_and_application(tmp_path,sidecar):
    from czi_route import (learning_channel_catalog as Catalog,learning_channel_validation as CV,
        learning_channel_worker as CW,learning_evaluation_admission as Ad,learning_application as App,
        learning_application_analysis as Offers,learning_remote as LR,learning_check3d_remote as Remote3)
    import shutil
    root=tmp_path/'exp';a,b=create(root,2,targets=[T],check=4,project_everywhere=True)
    run,models=train(root,tmp_path/'runs',[a,b])
    _,z=selected(root,sidecar)
    authority=A.from_selected_set(root,z['selected_path'],[a,b])
    with patch.object(H,'project_training',side_effect=synthetic_p10_training):P10.freeze(root,[a,b],'SYNTHETIC')
    release=Catalog.publish(root,models[T],title='SYN common',assembly=authority,expected_revision=E.read(root)['revision'])
    assert release['assembly']['schema']==A.COMMON_SCHEMA
    # Thresholds are derived only from BASE/TRAIN *before* looking at CHECK.
    work=tmp_path/'qualification';p=L.plan(run);base=E.checked(run/'pool',p['base_weights'])
    training=CV.stage_train(root,work,release['id'],[a,b],base)
    training_result=CW.execute(training,useg_python=sidecar)
    assert training_result['limits'],training_result
    scope=CV.scope(root,release['id'],[a],[b],title='SYN contrast',sampling_evidence='Same synthetic acquisition')
    checking=CV.stage_check(root,work,scope,training)
    assert CV.read_work(checking)['history']=='PROSPECTIVE'
    result=CW.execute(checking,useg_python=sidecar)
    assert result['contrast']['state']=='ENGINEERING_PASS',result['animals']
    receipt=CV.publish(root,checking)
    shown=V.preview(run,root,scope='ALL_ACTIVE',assembly=authority,assembly_mode='COMMON_Z',useg_python=sidecar)
    plan=V.freeze(run,root,shown)
    assert all(c['check_look']=='HISTORICAL' for c in plan['evaluation']['claims'].values())
    xy=Q.check(run);assert xy['completed_rows']==16
    full=C3.execute(run,authority,python=sidecar,xy=xy);assert full['completed_rows']==16
    # The packet carries only this CHECK acquisition and exact arm weights.
    source=plan['sources'][0]
    files,args=LR.payload(run,T,LR.CHECK,source=source)
    # Identical fixture W/GT bytes can be content-addressed by both roles;
    # the submitted manifest, not the byte identity, defines that role.
    check_plan=read_json(files['check-plan.json'])
    assert check_plan['sources']==[source]
    assert all(r['role']=='CHECK' for r in check_plan['sources'])
    assert {n for n in files if n.startswith('pool/')} == {
        'pool/'+r['file'] for r in [source['data'],p['base_weights']]+
        [a[k] for a in plan['evaluation']['arms'][T] if a['state']=='READY' for k in ('weights','card') if a[k]]
    }
    remote=tmp_path/'remote-check';remote.mkdir()
    for n,f in files.items():
        dest=remote/('plan.json' if n=='learning-plan.json' else n);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(f,dest)
    from czi_route.server.learning import validate_inference_files
    validate_inference_files(p,args,source,'check-plan.json',remote)
    remote_xy=Q.check(remote,reference_root=remote/'pool',only_target=T)
    assert remote_xy['completed_rows']==2
    # Accept exact numerical closure; reject missing original observed fields.
    from czi_route.learning_check import collect
    for path in {run/r['unit_file'] for r in xy['rows'] if r['source_id']==source['id']}:
        shutil.move(path.parent,tmp_path/('before-'+path.parent.name))
    collect(run)
    first,last=remote_xy['rows']
    part=LR.accept_check(run,remote,dict(source_id=source['id'],target=T,rows=[first],
        missing=[dict(last,state='WAIT_RETURN',reason='SYN partial return')]))
    assert part['completed_rows']==15
    assert any(r['source_id']==source['id'] and r['variant']==last['variant'] and r['state']=='WAIT_RETURN' for r in part['missing'])
    got=LR.accept_check(run,remote,dict(source_id=source['id'],target=T,rows=remote_xy['rows'],missing=[]))
    assert got['completed_rows']==16
    for path in {run/r['unit_file'] for r in full['rows'] if r['source_id']==source['id']}:
        shutil.move(path.parent,tmp_path/('before3-'+path.parent.name))
    files,args=LR.payload(run,T,LR.CHECK3D,source=source)
    remote3=tmp_path/'remote3';remote3.mkdir()
    for n,f in files.items():
        dest=remote3/('plan.json' if n=='learning-plan.json' else n);dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(f,dest)
    v=Remote3.server(remote3,p,args,python=sidecar,boundary=lambda:None,progress=lambda **_:None)
    assert v['completed_rows']==2
    assert Remote3.accept(run,remote3,dict(source_id=source['id'],target=T,rows=v['rows'],missing=[]))['completed_rows']==16
    report=Report.publish(run);assert report['completed']==32
    import zipfile
    Q.report(run);archive=tmp_path/'offline.zip';Q.export(run,archive)
    offline=tmp_path/'offline'
    with zipfile.ZipFile(archive) as z:z.extractall(offline)
    assert Report.read(offline)==report
    from czi_route import experiment_comparison_sources as CS
    catalogue=CS.read_catalog(root)
    observed=[r for r in catalogue['models'].get((a,T),[]) if r['report_id']==report['id']]
    assert len(observed)==16 and any(r['level']=='3D' and r['evidence']['density'] is not None for r in observed)
    admitted=Ad.selected(run,root,report,{T:'CHILD'},[a,b])
    assert admitted['state']=='ADMITTED',admitted
    with pytest.raises(RemoteError,match='CHECK'):
        Ad.selected(run,root,dict(report,completed=0),{T:'CHILD'},[a,b])
    with pytest.raises(RemoteError,match='CHECK'):
        Ad.publish(run,root,{T:'CHILD'},[a,b],title='stale',expected_report_id='0'*64)
    common=Ad.publish(run,root,{T:'CHILD'},[a,b],title='SYN admitted')
    preview=App.preview(root,[a,b],models,branch='COMMON_FROZEN',common_set_id=common)
    assert preview['common_semantics']=='CHECK_ADMITTED_TECHNICAL'
    app=App.create(root,tmp_path/'apps',[a,b],models,branch='COMMON_FROZEN',common_set_id=common,useg_python=sidecar)
    assert Ad.verify_application(App.plan(app))
    out=App.execute(app,sidecar_python=sidecar);assert out['completed_units']==16
    proof=read_json(app/'ANALYSIS_OFFERS.json')
    _,rows,_,_=Offers.resolve(app/proof['projects'][a]['file'])
    assert all(r['check_receipt_id']==receipt['id'] and r['check_qualification']=='ENGINEERING_ONLY' for r in rows)
    from czi_route.analysis_contracts import application_scope
    assert application_scope(rows)==(T,)
    assert all(r['admission_p10_reference_id']==plan['evaluation']['guard']['id'] for r in rows)
    # Changed CHECK is not a new training run or a valid old admission.
    val=E.read(root);src=next(s for s in E.latest_sources(val) if s['role']=='CHECK' and s['project_id']==a)
    new={k:deepcopy(v) for k,v in src.items() if k not in ('id','registered_revision')}
    new['provenance']['comment']='SYN new GT revision';E.add_sources(root,[new])
    assert Report.read(run)==report
    with pytest.raises(RemoteError):App.preview(root,[a,b],models,branch='COMMON_FROZEN',common_set_id=common)


def test_partial_declared_check_new_generation_and_orthogonal(tmp_path):
    root=tmp_path/'exp';a,b=create(root,2,targets=[T],check=1)
    run,models=train(root,tmp_path/'runs',[a,b],route='ORTHOGONAL')
    # A new declared field has no registered GT. It must remain in the matrix.
    from czi_route.project import Project
    v=E.read(root);project=Project(v['projects'][b]['directory'])
    sample=project.get('sample','current');sample['selected'].append(dict(scene_key='CHECK_MISSING',role='CHECK'))
    project.put('sample','current',sample);project.close()
    shown=V.preview(run,root,scope='ALL_ACTIVE',assembly_mode='NATIVE_3D')
    assert len(shown['roster'])==3 and len(shown['sources'])==2
    s=V.freeze(run,root,shown);r=Q.check(run)
    assert r['completed_rows']==4 and len(r['missing'])==2
    report=Report.publish(run)
    assert Report.read(run)==report
    assert report['state']=='PARTIAL' and report['expected']==6
    assert {r['level'] for r in report['rows']}=={'3D'}
    assert all(Q.read_unit(run/r['unit_file'])['inference_fields']['origin']=='ANALYTICAL_NOT_CPSAM' for r in r['rows'])
    assert report['statistics']['pairs'][0]['macro']['ALL']['metrics']['AP50']['full_mean'] is None


def test_six_arms_four_n_three_channels_logical_roster(tmp_path):
    root=tmp_path/'exp';pids=create(root,4)
    parent,one=train(root,tmp_path/'runs',pids[:2],targets=TARGETS)
    joint,two=train(root,tmp_path/'runs',pids,targets=TARGETS)
    child,three=train(root,tmp_path/'runs',pids[2:],parent=one,targets=TARGETS)
    shown=V.preview(child,root,scope='ALL_ACTIVE',assembly_mode='XY_ONLY',
                    extras={t:[one[t],two[t],three[t]] for t in TARGETS})
    ev=shown['evaluation']
    assert len(shown['roster'])==48 and ev['logical_units']==288
    assert ev['expected_by_target']=={t:96 for t in TARGETS}
    assert all(len(ev['arms'][t])==6 and set(ev['previous_n'][t])=={'n0','n1'}
               and set(ev['current_n'][t])=={'n2','n3'} for t in TARGETS)
    sel=V.freeze(child,root,shown)
    empty=Report.read(child)
    assert empty['expected']==288 and empty['completed']==0
    assert empty['state']=='WAIT_RESULT' and not empty['numeric_complete']
    assert {r['level'] for r in empty['rows']}=={'XY'}  # No hidden second branch.
    # All variants remain visible, including duplicate logical arms.
    assert len({r['variant'] for r in empty['rows'] if r['target']==T})==6
