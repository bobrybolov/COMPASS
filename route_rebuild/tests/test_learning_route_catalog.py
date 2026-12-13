"""L01: deterministic metadata, historical readers and explicit acceptance.

Every array/weight here is synthetic. The REAL-format test uses schema fixtures,
not real CPSAM weights or scientific evidence.
"""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from czi_route import experiment_manager as E, learning_data as D, learning_roster as R
from czi_route import learning_route_history as H, learning_run as L
from czi_route import learning_catalog as C, learning_collections as Collections
from czi_route.analysis_contracts import sealed
from czi_route.core import TARGETS, MODEL_SHA256, atomic_json, file_hash
from czi_route.project import Project
from czi_route.remote_contracts import digest, read_json, RemoteError

T = TARGETS[0]


@pytest.fixture
def catalog(tmp_path):
    root = tmp_path/'experiment'
    E.create(root, 'SYN catalogue', expected_n=8, managed=True)
    return root


def member(root, n, targets=TARGETS, *, declared=True, train=2, check=4):
    path = root.parent/f'project-{n}'
    p = Project(path, title=f'SYN {n}')
    pid = p.meta('id')
    if declared:
        p.put('sample', 'current', dict(frozen=True, selected=[
            dict(scene_key=f'{role}_{i+1}', role=role) for role, count in
            [('TRAIN', train), ('CHECK', check)] for i in range(count)]))
    p.close()
    E.add_project(root, path, f'n{n}', environment='SYNTHETIC')
    if targets:
        D.synthetic(root, pid, selected=targets, size=8, train=train, check=check)
    return pid


def test_declared_all_members_role_isolation_and_frozen_snapshot(catalog):
    pids = [member(catalog, i, TARGETS if i != 3 else TARGETS[:2]) for i in range(4)]
    v = E.read(catalog)
    check_files = {s['data']['file'] for s in v['sources'].values() if s['role']=='CHECK'}
    actual = E.checked
    def checked(root, ref):
        # Opposite-role metadata is legal; its binary file must not be read.
        assert ref['file'] not in check_files
        return actual(root, ref)
    with patch.object(E, 'checked', side_effect=checked):
        train = R.resolve(catalog, v, 'TRAIN', verify=True)
    assert train['expected_units'] == 24
    assert len(train['verified_source_ids']) == 22
    assert not train['complete_verified'] and train['declaration_complete']
    absent = [r for r in train['rows'] if r['source_id'] is None]
    assert {r['target'] for r in absent} == {TARGETS[-1]} and len(absent) == 2
    check = R.resolve(catalog, v, 'CHECK')
    assert check['expected_units'] == 48 and len(check['candidate_source_ids']) == 44
    assert check['verified_source_ids'] == []
    assert R.resolve(catalog, v, 'TRAIN', targets=[T], verify=True)['complete_verified']
    saved = R.save_snapshot(catalog, train)
    assert R.read_snapshot(saved) == train
    member(catalog, 4, (), declared=False)
    new = R.resolve(catalog, E.read(catalog), 'TRAIN')
    assert len(new['project_ids']) == 5 and new['expected_units'] is None
    assert R.read_snapshot(saved) == train and len(train['project_ids']) == 4
    assert R.resolve(catalog, E.read(catalog), 'TRAIN', project_ids=pids)['expected_units'] == 24


def test_empty_and_stale_and_role_conflict(catalog):
    pid = member(catalog, 0, [T])
    v = E.read(catalog)
    row = next(s for s in v['sources'].values() if s['role']=='TRAIN')
    im, gt, support = D.arrays(catalog, row)
    blank = D.write_source(catalog, v['projects'][pid], row['scene_id'], T, 'TRAIN', im,
        np.zeros_like(gt), support, geometry=row['geometry'], native_identity=row['native_identity'],
        provenance=row['provenance'], environment='SYNTHETIC')
    E.add_sources(catalog, [blank])
    roster = R.resolve(catalog, E.read(catalog), 'TRAIN', targets=[T], verify=True)
    assert roster['complete_verified'] and any(r['reference_state']=='VALID_EMPTY' for r in roster['rows'])
    current = E.read(catalog); train = next(s for s in E.latest_sources(current) if s['role']=='TRAIN')
    check = next(s for s in E.latest_sources(current) if s['role']=='CHECK')
    proof = catalog.parent/'repeat.json'; atomic_json(proof, {'fixture':True})
    Collections.register_overlap(catalog,[train['id'],check['id']], explanation='SYN repeat',
                                 evidence=proof, confirmed=True, expected_revision=current['revision'])
    result = R.resolve(catalog,E.read(catalog),'TRAIN',targets=[T])
    assert 'TRAIN_CHECK_OVERLAP' in next(r for r in result['rows'] if r['source_id']==train['id'])['reasons']
    p=Project(catalog.parent/'project-0');s=p.get('sample','current');s['stale']=True;p.put('sample','current',s);p.close()
    result=R.resolve(catalog,E.read(catalog),'TRAIN',targets=[T])
    assert result['expected_units'] is None and not result['candidate_source_ids']


def test_ambiguous_revision_duplicate_and_wrong_project(catalog):
    pid=member(catalog,0,[T])
    v=E.read(catalog);s=next(s for s in v['sources'].values() if s['role']=='TRAIN')
    changed=deepcopy(s);changed['id']='other';changed['geometry']['spacing_zyx_um']=[1.,.3,.3]
    v['sources'][changed['id']]=changed
    r=R.resolve(catalog,v,'TRAIN',targets=[T])
    assert 'CATALOG_ROSTER_CONFLICT' in next(row for row in r['rows'] if row['scene_id']==s['scene_id'])['reasons']
    v=E.read(catalog)
    a=next(s for s in v['sources'].values() if s['role']=='TRAIN' and s['scene_id']=='TRAIN_1')
    b=next(s for s in v['sources'].values() if s['role']=='TRAIN' and s['scene_id']=='TRAIN_2')
    b['native_identity']=a['native_identity']
    r=R.resolve(catalog,v,'TRAIN',targets=[T])
    assert all('DUPLICATE_ACQUISITION' in row['reasons'] for row in r['rows'])
    wrong=Project(catalog.parent/'wrong','Other SYN');wrong.close()
    v=E.read(catalog);v['projects'][pid]['directory']=str(catalog.parent/'wrong')
    assert not R.resolve(catalog,v,'TRAIN')['candidate_source_ids']
    with pytest.raises(RemoteError):R.resolve(catalog,v,'TRAIN',project_ids=['not-a-member'])


def test_real_format_frozen_declaration_and_stale_gt_z(catalog):
    from czi_route.learning_catalog_contracts import supplement,ORIGIN
    p=Project(catalog.parent/'real-format','REAL format fixture')
    pid=p.meta('id')
    scene=dict(id='field',source_sha256='a'*64,selectors={'S':0},source_z=list(range(13)),
               shape_yx=[8,8],spacing_xyz_um=[.5,.5,1.],channel_map={t:i for i,t in enumerate(TARGETS)})
    p.put('scene','field',scene)
    p.put('window','field',dict(source_z=list(range(2,11)),scene_key='field',source_sha256='a'*64))
    p.put('annotation_task','task',dict(id='task',target=T,scene_key='field',role='TRAIN',
          owner_snapshot=dict(snapshot={'sha256':'b'*64})))
    sample=dict(frozen=True,selected=[dict(scene_key='field',role='TRAIN'),dict(scene_key='not-yet',role='TRAIN')])
    p.put('sample','current',sample);p.close()
    E.add_project(catalog,catalog.parent/'real-format','real-format-fixture',environment='REAL')
    value=E.read(catalog);shape=(9,8,8);labels=np.ones(shape,np.uint32)
    src=D.write_source(catalog,value['projects'][pid],'field',T,'TRAIN',labels.astype(np.float32),labels,np.ones(shape,np.uint8),
        geometry=dict(source_z=list(range(2,11)),spacing_zyx_um=[1.,.5,.5]),native_identity='a'*64,environment='REAL',
        provenance=dict(W_sha256='c'*64,GT_sha256='b'*64,annotation_task_id='task',
                        project_sample_project_id=pid,project_sample_sha256=digest(sample)),origin=dict(kind=ORIGIN))
    src['acquisition']=dict(source_sha256='a'*64,selectors={'S':0})
    bind=sealed(dict(schema=R.SAMPLE,project_id=pid,sample=sample))
    path=catalog/'catalog/evidence'/f"{bind['id']}.json";atomic_json(path,bind);ref=E.capture(catalog,path)
    src['catalog_evidence']=supplement(catalog,kind='SOURCE',original=dict(data_sha256=src['data']['sha256']),
        files=[ref],facts=dict(complete_core=True),missing=[])  # existing format without pointer
    E.add_sources(catalog,[src])
    assert len(R.resolve(catalog,E.read(catalog),'TRAIN',targets=[T])['candidate_source_ids'])==1
    p=Project(catalog.parent/'real-format')
    p.put('window','field',dict(source_z=list(range(3,12)),scene_key='field',source_sha256='a'*64))
    task=p.get('annotation_task','task');task['owner_snapshot']['snapshot']['sha256']='d'*64;p.put('annotation_task','task',task);p.close()
    changed=R.resolve(catalog,E.read(catalog),'TRAIN',targets=[T])
    reasons=next(r['reasons'] for r in changed['rows'] if r['scene_id']=='field')
    assert {'REFERENCE_Z_WINDOW_CHANGED','REFERENCE_GT_CHANGED'}<=set(reasons)
    # Offline reopening preserves the addressed declaration and the known
    # absence of another stack, not an inferred new zero object count.
    v=E.read(catalog);v['projects'][pid]['directory']=str(catalog.parent/'offline')
    frozen=R.resolve(catalog,v,'TRAIN',targets=[T])
    assert frozen['declarations'][0]['basis']=='FROZEN_SAMPLE' and frozen['expected_units']==2


def train(root, pids, *, route='XY', mode='FIXED_100', initializations=None, execute=True):
    value=E.read(root)
    ids=[s['id'] for s in E.latest_sources(value) if s['role']=='TRAIN' and s['target']==T and s['project_id'] in pids]
    run=L.create(root,root.parent/'runs',ids,[T],model_engine='ANALYTICAL',workflow_version=2,
                 route=route,mode=mode,auto_check=False,initializations=initializations)
    if execute:L.execute(run,register=False)
    return run


def test_committed_model_adoption_and_exact_history(catalog):
    pids=[member(catalog,i,[T]) for i in range(2)]
    run=train(catalog,pids)
    folder=run/'targets'/T
    result=H.inspect_unit(catalog,folder/'training-report.json',run/'plan.json')
    assert result['state']=='VERIFIED_MODEL' and result['initial_eligible']
    assert result['epochs']==100 and result['updates']==3600
    assert result['observed_final_updates']==3600 and not result['CHECK_algorithm_selection']
    saved=H.register_observation(catalog,result,expected_revision=E.read(catalog)['revision'],adopt_model=True)
    mid=saved['model_id'];assert mid in E.read(catalog)['models']
    before=E.read(catalog)['revision']
    assert H.register_observation(catalog,result,expected_revision=before,adopt_model=True)['idempotent']
    assert E.read(catalog)['revision']==before
    from czi_route.learning_catalog_history import describe
    v=E.read(catalog);history=describe(catalog,v,mid)
    assert history['history_state']=='KNOWN' and history['ancestry'][0]['gradient_n']==['n0','n1']
    third=member(catalog,2,[T]);child=train(catalog,[pids[0],third],initializations={T:[mid]})
    child_row=H.inspect_unit(catalog,child/'targets'/T/'training-report.json',child/'plan.json')
    assert child_row['selected_parent']==mid and len(child_row['replay_TRAIN'])==2
    assert child_row['gradient_n']==['n0','n2'] and child_row['trained_n']==['n0','n1','n2']
    assert child_row['ancestry_known']


def test_article_plan_wrapper_missing_weights_and_exact_selection(catalog):
    from czi_route.learning_protocol import folds
    pids=[member(catalog,i,[T]) for i in range(4)]
    run=train(catalog,pids)
    folder=run/'targets'/T;original=read_json(run/'plan.json')
    plan=dict(original,schema='compass.article-pooled-fixed-yx/2',CHECK_used=False)
    plan['folds']={T:folds(plan['sources'],dict(history_known=True,source_identities=[],biological_units=[]),base_seed=plan['seed'])}
    out=catalog.parent/'article-fixed';out.mkdir()
    import shutil
    for n in ('last_model.pt','inference-profile.json'):shutil.copyfile(folder/n,out/n)
    report=read_json(folder/'training-report.json');card=dict(report['model'],plan_sha256=digest(plan))
    atomic_json(out/'model-card.json',card)
    atomic_json(out/'model-commit.json',dict(card_sha256=file_hash(out/'model-card.json'),plan_sha256=digest(plan),weights_sha256=card['sha256']))
    atomic_json(out/'training-report.json',dict(report,model=card,plan_sha256=digest(plan)))
    atomic_json(out/'plan.json',sealed(plan,field='sha256'))
    record=H.inspect_unit(catalog,out/'training-report.json',out/'plan.json')
    assert record['updates']==7200 and record['initial_eligible']
    (out/'last_model.pt').unlink()
    missing=H.inspect_unit(catalog,out/'training-report.json',out/'plan.json')
    assert missing['state']=='WEIGHTS_MISSING' and not missing['initial_eligible']
    saved=H.register_observation(catalog,missing,expected_revision=E.read(catalog)['revision'])
    assert saved['model_id'] is None
    assert not E.read(catalog)['models']
    recovered=H.inspect_unit(catalog,out/'training-report.json',out/'plan.json',weight_path=folder/'last_model.pt')
    assert recovered['state']=='VERIFIED_MODEL'
    adopted=H.register_observation(catalog,recovered,expected_revision=E.read(catalog)['revision'],adopt_model=True)
    assert adopted['model_id'] and len(H.index(E.read(catalog))['entries'])==1
    wrong=read_json(out/'plan.json');wrong['mode']='ADAPTIVE';atomic_json(out/'plan.json',wrong)
    with pytest.raises(Exception):H.inspect_unit(catalog,out/'training-report.json',out/'plan.json')


def test_no_gain_is_terminal_not_model_and_forged_preview_rejected(catalog):
    from czi_route.learning_protocol import Controller, aggregate
    pid=member(catalog,0,[T]);run=train(catalog,[pid],mode='ADAPTIVE',execute=False)
    plan=read_json(run/'plan.json');folder=run/'targets'/T;folder.mkdir(parents=True,exist_ok=True)
    rows={s['id']:s for s in plan['sources']}
    validation=[rows[s] for f in plan['folds'][T] for s in f['validation']]
    baseline={s['id']:dict(AP50=.4,AP75=.3) for s in validation}
    ctrl=Controller(aggregate(baseline,validation),recipe=plan['recipe'])
    while ctrl.state=='RUNNING':
        ctrl.observe((ctrl.events[-1]['epoch'] if ctrl.events else 0)+10,
                     aggregate(baseline,validation),baseline,baseline)
    evidence={'0':dict(controller=ctrl.export(),baseline_individual=baseline,selection=ctrl.selection())}
    atomic_json(folder/'training-report.json',dict(state='NO_INNER_GAIN',model=None,plan_sha256=digest(plan),
                CHECK_used=False,candidate_evidence=evidence))
    rec=H.inspect_unit(catalog,folder/'training-report.json',run/'plan.json')
    assert rec['state']=='VERIFIED_NO_INNER_GAIN' and rec['weights_sha256'] is None
    revision=E.read(catalog)['revision']
    fake=sealed(dict(rec,updates=999))
    with pytest.raises(RemoteError):H.register_observation(catalog,fake,expected_revision=revision)
    row=H.register_observation(catalog,rec,expected_revision=revision)
    assert row['model_id'] is None and len(H.registered_rows(catalog,E.read(catalog)))==1
    assert not E.read(catalog)['models']


def test_legacy_local_xy_fixed_and_no_gain(catalog):
    from czi_route import xy_local
    from czi_route.xy_protocol import FIXED,ADAPTIVE
    pid=member(catalog,0,[T])
    for mode,state in ((FIXED,'VERIFIED_MODEL'),(ADAPTIVE,'VERIFIED_NO_INNER_GAIN')):
        run=xy_local.create(catalog.parent/'legacy',pid,mode,[T],synthetic=True,auto_check=False,no_gain=True)
        xy_local.execute(run)
        folder=run/'targets'/T
        item=H.inspect_unit(catalog,folder/'training-report.json',folder/'plan.json')
        assert item['state']==state and item['experiment_matches']
        assert item['updates']==(1800 if mode==FIXED else None)
        assert item['initial_eligible'] is False


def test_f07_two_milestones_keep_original_schedule(catalog):
    from czi_route.learning_cumulative import freeze
    from czi_route.learning_cumulative_run import execute
    rows=[dict(id=f'{n}-{i}',native_identity=f'{n}-{i}',biological_unit_id=f'n{n}',target=T,role='TRAIN')
          for n in range(4) for i in range(2)]
    base=catalog.parent/'base.json';atomic_json(base,dict(level=.12))
    dataset=catalog.parent/'dataset';dataset.mkdir()
    atomic_json(dataset/'dataset.json',dict(targets={T:[dict(source=r['id'],id=r['id'],biological_unit_id=r['biological_unit_id'],orientation='YX') for r in rows]}))
    runtime={'fixture':'ANALYTICAL'}
    plan=freeze(E.read(catalog)['experiment_id'],rows,['n0','n1'],{T:dict(BASE=file_hash(base),A='a'*64,card='b'*64)},[T],
                dataset_sha256=file_hash(dataset/'dataset.json'),runtime=runtime,code='c'*64,environment='SYNTHETIC',epochs=1)
    job=plan['jobs'][0];folder=catalog.parent/'research';execute(folder,job,base,dataset,runtime=runtime)
    points=H.f07_job(folder/'job.json',folder/'cursor.json')
    assert [r['updates'] for r in points]==[36,72]
    assert [r['epochs'] for r in points]==[.5,1.]
    assert all(r['dose']['schedule_epoch']==36 and not r['initial_eligible'] for r in points)
    row=H.register_observation(catalog,points[0],expected_revision=E.read(catalog)['revision'])
    assert row['model_id'] is None and not E.read(catalog)['models']


def test_legacy_fixed50_catalog_adapter(catalog):
    from czi_route.server.resume_compatibility import semantic_identity
    from czi_route.learning_catalog_history import describe
    p=Project(catalog.parent/'old-3d','REAL FORMAT FIXTURE');pid=p.meta('id');p.close()
    E.add_project(catalog,catalog.parent/'old-3d','old-3d-format',environment='REAL')
    root=catalog.parent/'fixed50';root.mkdir()
    expected=dict(input_manifest_sha256='d'*64,source_TRAIN=['TRAIN_A','TRAIN_B'],
                  protocol_sha256='e'*64,seed=42,base_checkpoint_sha256=MODEL_SHA256)
    provenance=dict(binding=dict(server_id='SYN',workspace_id='SYN',source_hash='a'*64,
                                 project_id=pid,batch_id='SYN_BATCH'), job_kind='BATCH',environment_kind='REAL',
                    input_snapshot_sha256='b'*64,payload_artifact='c'*64,training_input=expected)
    collection=dict(schema='compass.final-model-set/1',project_id=pid,provenance=provenance,models={})
    for t in TARGETS:
        folder=root/t;folder.mkdir();weight=folder/'last_model.pt'
        weight.write_bytes(('REAL_SCHEMA_FIXTURE_NOT_CPSAM_'+t).encode())
        card=dict(schema='compass.remote-fixed-model/1',model_kind='FULL_CPSAM_V2_REAL_FIXED_DOSE',
            target=t,file=weight.name,sha256=file_hash(weight),tensor_sha256='f'*64,epochs=50,updates=2500,
            selection='LAST_AFTER_EPOCH_50',source_TRAIN=expected['source_TRAIN'],CHECK_arrays_read=0,
            input_manifest_sha256=expected['input_manifest_sha256'],dataset_sha256='1'*64,
            protocol_sha256=expected['protocol_sha256'],spec_hash='2'*64,training_state_schema='compass.training-state/2',
            runtime=dict(source_hash='a'*64,device='cuda',dtype='float32',AMP=False,TF32=False,compile=False,
                         cellpose='4.2.1.1',torch='2.14.0+cu132'),scientific_model_C=False,quality_metrics=None)
        card['semantic_sha256']=semantic_identity(dict(seed=42),card['input_manifest_sha256'],card['dataset_sha256'],t,card['protocol_sha256'])
        manifest=folder/'model_manifest.json';atomic_json(manifest,card)
        collection['models'][t]=dict(manifest_file=str(manifest.relative_to(root)),manifest_sha256=file_hash(manifest),
            checkpoint_file=str(weight.relative_to(root)),checkpoint_sha256=file_hash(weight))
    path=root/'final-model-set.json';atomic_json(path,collection)
    preview=C.prepare(catalog,'MODELS',path,targets=[T])
    receipt=C.apply(catalog,preview);mid=receipt['model_ids'][0]
    value=E.read(catalog);row=H.registered_rows(catalog,value)[0]
    assert row['mode']=='LEGACY_FIXED50' and row['updates']==2500
    assert row['route']=='ORTHOGONAL' and not row['ancestry_known']
    assert describe(catalog,value,mid)['history_state']=='ANCESTRY_UNKNOWN'
    assert C.apply(catalog,preview)['idempotent']


def test_orthogonal_fixed_and_unknown_parent_conflict(catalog):
    pid=member(catalog,0,[T])
    run=train(catalog,[pid],route='ORTHOGONAL')
    folder=run/'targets'/T
    rec=H.inspect_unit(catalog,folder/'training-report.json',run/'plan.json')
    assert rec['updates']==5000 and rec['route']=='ORTHOGONAL'
    r=H.register_observation(catalog,rec,expected_revision=E.read(catalog)['revision'],adopt_model=True)
    mid=r['model_id'];v=E.read(catalog);v['models'][mid]['parent_model_id']=mid
    with pytest.raises(RemoteError):E.validate(v)
    v=E.read(catalog);v['models'][mid]['parent_model_id']='missing'
    with pytest.raises(RemoteError):E.validate(v)


def test_legacy_3d_no_gain_reader(catalog):
    from czi_route.adaptive_engine import AdaptiveEngine
    from czi_route.adaptive_synthetic import SyntheticBackend
    folder=catalog.parent/'legacy-3d';folder.mkdir()
    AdaptiveEngine(folder,SyntheticBackend(gain=False)).run()
    result=H.inspect_unit(catalog,folder/'adaptive-report.json',folder/'plan.json')
    assert result['state']=='VERIFIED_NO_INNER_GAIN' and result['route']=='ORTHOGONAL'
    assert not result['model_ready'] and result['weights_sha256'] is None



def test_optimizer_partial_bytes_are_not_resume_qualification(tmp_path):
    full=tmp_path/'state-a.bin'
    full.write_bytes(b'SYN optimizer state')
    exists=dict(file=full.name,sha256=file_hash(full),bytes=full.stat().st_size)
    absent=dict(file='state-b.bin',sha256='a'*64,bytes=2)
    result=H._optimizer_bytes(tmp_path,[('SEARCH_1',exists,10),('SEARCH_2',absent,10)],2)
    assert result['state']=='PARTIAL_STATE_BYTES_VERIFIED'
    assert len(result['available'])==len(result['missing'])==1
    assert result['exact_resume_qualified'] is False


def test_original_assignments_require_exact_volume_evidence(tmp_path):
    """Native owner receipt and pinned Mac roster are not interchangeable."""
    from czi_route import learning_source_evidence as S,real_data
    snap={'sha256':'a'*64}
    native=dict(original_reference_id='1'*64,original_reference_sha256='2'*64)
    task=dict(id='T',role='TRAIN',scene_key='field',target=T,**native)
    current=dict(snapshot=snap,reviewed=[True,True],**native)
    row=dict(task=task,current={'sha256':'3'*64},snapshot=snap)
    owner=dict(schema='compass.operator-native-volume-reference-authority/1',
               project_id='A',sample_id='selection',native_audit_sha256='4'*64,
               authority='OWNER_IN_THIS_CHAT',id_scope='PERSISTENT_3D_INSTANCE_IDS',
               all_18_references_confirmed=True,reference_sha256={'1'*64:'2'*64,**{digest(i):digest(i+1) for i in range(17)}})
    path=tmp_path/'receipt.json';atomic_json(path,owner)
    declaration=dict(authority='OWNER_CONFIRMED_EXACT_NATIVE_REFERENCE',authority_receipt_sha256=file_hash(path),
                     complete_acquired_core=True,id_scope=owner['id_scope'],source_sha256=snap['sha256'],**native)
    m=dict(project_id='A',project_binding=dict(project_id='A',sample_id='selection'),
           original_manifest_sha256='4'*64,volume_id_authorities={'T':declaration})
    assert S._volume_proof(m,row,current,None,[]) is None
    r,refs=S._volume_evidence(m,path)
    assert S._volume_proof(m,row,current,r,refs)==declaration['authority']
    for changed in [dict(owner,project_id='B'),dict(owner,sample_id='other'),
                    dict(owner,all_18_references_confirmed=False),dict(owner,id_scope='XY')]:
        atomic_json(path,changed)
        with pytest.raises(RemoteError):S._volume_evidence(m,path)
    for x in [dict(current,reviewed=[True,False]),dict(current,original_reference_id='b'*64),
              dict(current,snapshot={'sha256':'c'*64})]:
        with pytest.raises(RemoteError):S._volume_proof(m,row,x,r,refs)
    with pytest.raises(RemoteError):
        S._volume_proof(m,row,current,r,[dict(refs[0],sha256='0'*64)])
    mac=dict(schema=real_data.SCHEMA,sources=[dict(scene_key='field',role='TRAIN',targets={T:row})])
    assert S._volume_proof({},row,current,mac,[])=='PINNED_MAC5_OWNER_GT_INTAKE_V1'
    for newer in [dict(row,current={'sha256':'d'*64}),dict(row,snapshot={'sha256':'e'*64}),
                  dict(row,task=dict(task,role='CHECK'))]:
        with pytest.raises(RemoteError):S._volume_proof({},newer,current,mac,[])
    with pytest.raises(RemoteError):S._volume_proof({},row,dict(current,reviewed=[True,False]),mac,[])
    approval={'complete_references':{'T':{'complete_acquired_core':True}}}
    assert S._volume_proof(approval,row,dict(current,reviewed=[True,False]),mac,[])=='PINNED_MAC5_OWNER_GT_INTAKE_V1'
    assert S._volume_proof(dict(volume_references={'T':dict(snapshot_sha256='e'*64,volume_IDs_confirmed=True)}),
                           row,current,None,[]) is None


def test_last_sources_is_scoped_including_old_registry(catalog,tmp_path):
    from czi_route.learning_source_evidence import export_sources
    a,b=[member(catalog,n,[T],train=1,check=1) for n in (1,2)]
    def preview(pid):
        ids=[s['id'] for s in E.latest_sources(E.read(catalog)) if s['project_id']==pid and s['role'] in ('TRAIN','CHECK')]
        path=export_sources(catalog,ids,tmp_path/pid)
        return C.prepare(catalog,'SOURCES',path,project_id=pid)
    first=preview(a)
    with pytest.raises(RemoteError):
        C.saved_preview(catalog,'SOURCES',project_id=b)
    C.apply(catalog,first)
    second=preview(b)
    assert C.saved_preview(catalog,'SOURCES',project_id=a)==first
    assert C.saved_preview(catalog,'SOURCES',project_id=b)==second
    assert C.saved_preview(catalog,'SOURCES')==second
    scoped=C._source_pointer(catalog,a)
    scoped.unlink()
    assert C.saved_preview(catalog,'SOURCES',project_id=a)==first
    atomic_json(scoped,read_json(C._source_pointer(catalog,b)))
    with pytest.raises(RemoteError):
        C.saved_preview(catalog,'SOURCES',project_id=a)
