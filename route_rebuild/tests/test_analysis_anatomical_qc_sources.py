"""AQ01 producer/consumer, archive and immutable workspace checks."""
from __future__ import annotations

import gzip
import json
import hashlib
from pathlib import Path

import numpy as np
import pytest

from czi_route import analysis as A
from czi_route.analysis_contracts import read, sealed, atomic_json, file_binding
from czi_route.analysis_synthetic import create_fixture
from czi_route.analysis_sources import resolve_segmentation
from czi_route.core import Cancelled, RouteError, file_hash, identity
from czi_route.project import Project
from czi_route.analysis_anatomical_qc_contracts import (
    DEFAULTS, make_profile, make_scope, typed_binding, GROUPINGS,
)
from czi_route.analysis_anatomical_qc_inputs import prepare_queue, read_queue, scope_for_run
from czi_route.analysis_anatomical_qc_train import train_witness
from czi_route.analysis_anatomical_qc_archive import ArchiveRoster, SnapshotWitness, archived_field_evidence
from czi_route.xy_volume_check import write_reference, reference_identity
from czi_route.xy_volume_input import grid as reference_grid

TARGETS=('488_soma','647_soma','DAPI_nucleus')


def profile(target=TARGETS[0],**thresholds):
    return make_profile(target,z_step_um=1.25,values=dict(DEFAULTS,**thresholds),grouping='PROJECT_REPLAY')


def analysis_fixture(tmp_path,*,scenes=2,missing=False):
    path,profiles=create_fixture(tmp_path/'input',scenes=scenes,objects_per_scene=3,missing_channel=missing)
    project=Project(tmp_path/'workspace',title='SYN AQ01',specimen='SYN')
    run=A.create_analysis(project,[resolve_segmentation(path)],profiles)
    return project,run


def old_files(run):
    return {str(p.relative_to(run)):file_hash(p) for p in run.rglob('*') if p.is_file()
            and 'anatomical_qc' not in p.relative_to(run).parts}


def test_native_workspace_precompute_each_target_without_legacy_writes(tmp_path):
    p,run=analysis_fixture(tmp_path)
    try:
        before=old_files(run)
        qs=[prepare_queue(run,profile(t)) for t in TARGETS]
        assert len({q['profile_id'] for q in qs})==3
        assert all(q['status']=='DIAGNOSTIC_READY' and len(q['rows'])==2 for q in qs)
        assert all(q['target']==t and len(q['candidates'])==2 for t,q in zip(TARGETS,qs,strict=True))
        for q in qs:
            for row in q['rows']:
                assert row['decision']=='NOT_REVIEWED'
                ev=read(run/'anatomical_qc/evidence'/(row['evidence_id']+'.json'))
                assert ev['target']==q['target']
                assert ev['geometry_authority']=='ACCEPTED_MASK_GEOMETRY'
                assert row['features']['N_anchor']['value']==3
                assert any(b['role']=='NATIVE_RAW' for b in ev['bindings'])
            assert read_queue(run,q['id'],fresh=True)==q
        assert old_files(run)==before
        # A different channel profile changes candidate membership, without
        # reusing AF488 rows or activating any cohort.
        d=prepare_queue(run,profile(TARGETS[2],n_min=1))
        assert not d['candidates'] and d['id']!=qs[2]['id']
        assert old_files(run)==before
    finally:p.close()


def test_checkpoint_cancel_resume_and_source_stale_block(tmp_path,monkeypatch):
    from czi_route import analysis_anatomical_qc_inputs as qci
    p,run=analysis_fixture(tmp_path,scenes=3)
    try:
        pr=profile();calls=[]
        original=qci._prepare
        def wrap(root,scope,pf,plan,ledger,unit,boundary):
            calls.append(unit['scene_id'])
            return original(root,scope,pf,plan,ledger,unit,boundary)
        monkeypatch.setattr(qci,'_prepare',wrap)
        def stop(**v):
            if v['stage']=='FEATURES' and v['completed']==1:raise Cancelled()
        with pytest.raises(Cancelled):prepare_queue(run,pr,progress=stop)
        assert len(calls)==1
        assert not list((run/'anatomical_qc/queues').glob('*.json'))
        q=prepare_queue(run,pr)
        assert len(calls)==3 and len(q['rows'])==3
        q2=prepare_queue(run,pr)
        assert q2==q and len(calls)==3
        scope,selected,_,_,_=scope_for_run(run,pr)
        scene=scope['roster'][0]['scene_id'];lab=Path(selected[scene]['labels']['path'])
        old=lab.read_bytes();lab.write_bytes(b'CORRUPTED')
        with pytest.raises((RouteError,OSError)):read_queue(run,q['id'],fresh=True)
        # Historical evidence is still openable; current diagnostic has a
        # separate BLOCKED_INPUT row, not a zero/empty mask or exclusion.
        assert read_queue(run,q['id'])==q
        blocked=prepare_queue(run,pr)
        r=next(r for r in blocked['rows'] if r['scene_id']==scene)
        assert blocked['blocked']==[scene] and r['features']['N_anchor']['value'] is None
        assert not r['candidate']
        lab.write_bytes(old)
        assert prepare_queue(run,pr)==q
    finally:p.close()


def test_committed_objects_reused_when_native_is_offline(tmp_path,monkeypatch):
    p,run=analysis_fixture(tmp_path,scenes=1)
    try:
        assert A.execute_analysis(run)['state']=='COMPLETE'
        pr=profile()
        sc,selected,_,_,_=scope_for_run(run,pr)
        u=next(iter(selected.values()));path=Path(u['native']['file']['path'])
        q=prepare_queue(run,pr)
        assert q['status']=='DIAGNOSTIC_READY'
        e=read(run/'anatomical_qc/evidence'/(q['rows'][0]['evidence_id']+'.json'))
        assert e['geometry_authority']=='COMMITTED_ANALYSIS_AND_EXACT_MASKS'
        assert e['features']['K']['value']>0
        # Do not measure with the original offline. The sealed result still
        # closes the previously measured C; changes in availability are explicit.
        path.rename(path.with_suffix('.offline'))
        from czi_route import analysis_native
        def fail(*args,**kw):raise AssertionError('Unexpected RAW recomputation')
        monkeypatch.setattr(analysis_native,'measure_stream',fail)
        offline=prepare_queue(run,pr)
        ev=read(run/'anatomical_qc/evidence'/(offline['rows'][0]['evidence_id']+'.json'))
        assert ev['features']['K']==e['features']['K']
        assert ev['features']['C_median']==e['features']['C_median']
        assert any(b['role']=='NATIVE_RAW' and b['availability']=='EXTERNAL_REFERENCE' for b in ev['bindings'])
        assert offline['id']!=q['id']
    finally:p.close()


def test_missing_channel_roster_not_discarded(tmp_path):
    p,run=analysis_fixture(tmp_path,missing=True)
    try:
        q=prepare_queue(run,profile(TARGETS[2]))
        assert q['status']=='BLOCKED_INPUT' and len(q['rows'])==2 and len(q['blocked'])==1
        b=q['rows'][0]
        assert b['state']=='MISSING_CHANNEL' and b['features']['U']['value'] is None
    finally:p.close()


def test_train_reference_witness_and_check_never_decoded(tmp_path,monkeypatch):
    labels=np.zeros((7,12,12),np.uint32)
    labels[3,4:6,4:6]=1
    labels[1:4,7:10,8:10]=2
    labels[0,2,2]=3
    g=reference_grid(list(labels.shape),list(range(7)),[2.5,.2,.2])
    a=dict(id_scope='PERSISTENT_3D_INSTANCE_IDS',complete_acquired_core=True,source_sha256='a'*64)
    refs=[]
    for i in range(2):
        ref=write_reference(tmp_path/f'TRAIN{i}',labels,np.ones_like(labels,np.uint8),g,
                            project='SYN',scene=f'T{i}',target=TARGETS[0],role='TRAIN',authority=a,environment='SYNTHETIC')
        refs.append(dict(path=str(ref),reference_id=reference_identity(read(ref))))
    w=train_witness('SYN',TARGETS[0],refs,environment='SYNTHETIC')
    assert w['N_ids']==6 and w['N_complete']==4 and w['occupied_planes_histogram']=={'1':2,'3':2}
    assert w['volume_um3']['Q10']==pytest.approx(.4)
    assert w['contrast']['state']=='NOT_AVAILABLE' and w['contrast']['coverage']==0.
    assert make_profile(TARGETS[0],train_witness=w)['train_state']=='AVAILABLE'
    with pytest.raises(RouteError):make_profile(TARGETS[1],train_witness=w)
    chk=write_reference(tmp_path/'CHECK',labels,np.ones_like(labels,np.uint8),g,
                        project='SYN',scene='CHECK',target=TARGETS[0],role='CHECK',authority=a,environment='SYNTHETIC')
    ref=dict(path=str(chk),reference_id=reference_identity(read(chk)))
    from czi_route import xy_volume_check
    def fail(*args,**kw):raise AssertionError('CHECK must never reach the array reader')
    monkeypatch.setattr(xy_volume_check,'reference',fail)
    with pytest.raises(RouteError):train_witness('SYN',TARGETS[0],refs+[ref],environment='SYNTHETIC')


def archive_fixture(tmp_path,*,compact=False):
    from czi_route.analysis_anatomical_qc_contracts import make_profile
    g=dict(axes='ZYX',coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',
           shape_yx=[20,20],origin_xyz_um=[0.,0.,0.],spacing_zyx_um=[2.5,.2,.2],
           context_source_z=list(range(7)),core_source_z=[2,3,4])
    field=dict(schema='compass.article-local-field/1',animal='FIXTURE',scene='FIELD',
               source_sha256='a'*64,selectors={'S':1},grid=g,channels={})
    obj=dict(id=1,key='OBJECT',point=[1.,1.,8.75],core=True,complete=True,z=[3],
             volume_um3=1.,contrast=-1.,digital_endpoint_fraction=0.,q_raw=10.,
             background={'state':'OBSERVED','median':20.,**({} if compact else {'MAD':4.})})
    prog=tmp_path/'producer.py';prog.write_text('# fixture; not executed\n')
    # Native receipt + positive MAD are stored for the newer format.
    for target in TARGETS:
        field['channels'][target]=dict(objects=[obj],volumes={'whole':{'volume_um3':120.,'mask_um3':{'1':1.}}},
           labels='b'*64,weights='c'*64,method='G0',mode='LOCAL',unit='UNIT-'+target,
           raw={'unit':'ADU','source_identity':'a'*64},
           native_verification=dict(state='VERIFIED_EXACT_SHA_NATIVE_CZI',file={'sha256':'a'*64}))
    f=tmp_path/'FIELD.json.gz'
    with gzip.open(f,'wt') as out:json.dump(field,out)
    fr=tmp_path/'FIELD.json.receipt.json'
    atomic_json(fr,dict(animal='FIXTURE',scene='FIELD',sha256=file_hash(f),counts={t:1 for t in TARGETS},
                        binding=dict(program=file_hash(prog),units={t:'UNIT-'+t for t in TARGETS})))
    rr=tmp_path/'receipt.json';atomic_json(rr,dict(fields=1,branch='LOCAL',CHECK_used_for_selection=False,
                                    field_files=[dict(animal='FIXTURE',scene='FIELD',sha256=file_hash(f))]))
    roster=ArchiveRoster(rr,file_hash(rr));pr=make_profile(TARGETS[0],grouping='PROJECT_REPLAY')
    release=dict(mode='LOCAL',route=pr['route'],method='G0',model_sha256='c'*64,
                 assembly_profile_sha256='d'*64,inference_profile_sha256='e'*64)
    scope=roster.scope('FIXTURE','FIXTURE_PROJECT',TARGETS[0],
                       [dict(scene_id='FIELD',unit_key='UNIT-'+TARGETS[0])],release)
    unit=dict(project_id=scope['project_id'],scene_id='FIELD',target=TARGETS[0],unit_key='UNIT-'+TARGETS[0],
        source_sha256='a'*64,selectors={'S':1},grid=g,labels_sha256='b'*64,release=release,
        bindings=[typed_binding(fr,'SYN_ARCHIVE_UNIT_WITNESS')])
    provenance=dict(project_id=scope['project_id'],generation_id=scope['generation_id'],scene_id='FIELD',
        target=TARGETS[0],role='PROJECT',unit_key=unit['unit_key'],
        native=dict(file={'sha256':'a'*64},scene={'selectors':{'S':1}}),
        grid=g,labels={'sha256':'b'*64},mode='LOCAL',method='G0',route=pr['route'],
        model_sha256='c'*64,profile_sha256='d'*64,inference_profile_sha256='e'*64)
    mp=tmp_path/'provenance.jsonl';mp.write_text(json.dumps(provenance)+'\n')
    sm=tmp_path/'metadata-snapshot.json'
    atomic_json(sm,sealed(dict(schema='compass.dataset-analysis-snapshot/1',project_id=scope['project_id'],
                             generation_id=scope['generation_id'],biological_n=1,
        tables={'MODEL_PROVENANCE':dict(rows=1,shards=[dict(file=mp.name,sha256=file_hash(mp),bytes=mp.stat().st_size,rows=1)])})))
    snapshot=SnapshotWitness(sm.read_bytes(),typed_binding(sm,'SNAPSHOT'),file_hash(sm),
                             lambda sh:(mp.read_bytes(),typed_binding(mp,'PROVENANCE')),objects=False)
    kwargs=dict(receipt_sha256=file_hash(fr),unit_witness=unit,producer_binding=typed_binding(prog,'NATIVE_PRODUCER'),
                snapshot=snapshot)
    return scope,pr,roster,f,fr,kwargs,field


def test_archive_is_hash_bound_and_missing_mad_not_promoted(tmp_path):
    sc,pr,r,f,fr,k,_=archive_fixture(tmp_path)
    e=archived_field_evidence(sc,pr,r,'FIXTURE','FIELD',f,fr,**k)
    assert e['features']['K']['value']==1
    assert e['features']['C_median']['value']==-1
    k2=dict(k,producer_binding=None)
    assert archived_field_evidence(sc,pr,r,'FIXTURE','FIELD',f,fr,**k2)['features']['K']['value']==0
    wrong=dict(k,unit_witness=dict(k['unit_witness'],labels_sha256='f'*64))
    with pytest.raises(RouteError):archived_field_evidence(sc,pr,r,'FIXTURE','FIELD',f,fr,**wrong)
    f.write_bytes(b'changed')
    with pytest.raises(RouteError):archived_field_evidence(sc,pr,r,'FIXTURE','FIELD',f,fr,**k)


def test_compact_archive_c_requires_original_committed_witness(tmp_path):
    sc,pr,r,f,fr,k,field=archive_fixture(tmp_path,compact=True)
    assert archived_field_evidence(sc,pr,r,'FIXTURE','FIELD',f,fr,**k)['features']['K']['value']==0
    u=k['unit_witness'];native=dict(file={'sha256':'a'*64},scene={'selectors':{'S':1}})
    provenance=dict(project_id=u['project_id'],generation_id='1'*64,scene_id='FIELD',target=TARGETS[0],
                    role='PROJECT',unit_key=u['unit_key'],native=native,grid=u['grid'],labels={'sha256':'b'*64},
                    mode='LOCAL',method='G0',route=pr['route'],model_sha256='c'*64,profile_sha256='d'*64,
                    inference_profile_sha256='e'*64)
    o=dict(id=1,object_key='OBJECT',scene_id='FIELD',target=TARGETS[0],source_unit_key=u['unit_key'],
           observed_complete=True,context={'anchor_xyz_um':[1.,1.,8.75],'occupied_source_z':[3],'volume_um3':1.},
           fluorescence=dict(source_identity='a'*64,unit='ADU',context_scope='COMPLETE_OBSERVED_MASK',
                             context=dict(V_um3=1.,median=20.-1.4826*4,state='OBSERVED_UNCALIBRATED',unit='ADU',
                              digital_endpoint_fraction=0.,q_raw_J_over_V=10.),
                             background={'state':'OBSERVED','median':20.,'MAD':4.}))
    tables={}
    for name,row in [('MODEL_PROVENANCE',provenance),('OBJECTS',o)]:
        path=tmp_path/(name+'.jsonl');path.write_text(json.dumps(row)+'\n')
        tables[name]=dict(rows=1,shards=[dict(file=path.name,sha256=file_hash(path),bytes=path.stat().st_size,rows=1)])
    m=tmp_path/'snapshot.json'
    atomic_json(m,sealed(dict(schema='compass.dataset-analysis-snapshot/1',project_id=u['project_id'],
                              generation_id='1'*64,biological_n=1,tables=tables)))
    def shard(sh):
        p=tmp_path/sh['file'];return p.read_bytes(),typed_binding(p,'SNAPSHOT_SHARD')
    snapshot=SnapshotWitness(m.read_bytes(),typed_binding(m,'SNAPSHOT'),file_hash(m),shard,objects=True)
    e=archived_field_evidence(sc,pr,r,'FIXTURE','FIELD',f,fr,**dict(k,snapshot=snapshot))
    assert e['features']['K']['value']==1 and e['features']['C_median']['value']==pytest.approx(-1.)
    assert e['objects'][0]['photometry']['background_MAD']==4.



def test_queue_freshness_includes_committed_ledger_revision(tmp_path):
    project,run=analysis_fixture(tmp_path,scenes=1)
    try:
        pr=profile()
        first=prepare_queue(run,pr)
        assert A.execute_analysis(run)['state']=='COMPLETE'
        with pytest.raises(RouteError):read_queue(run,first['id'],fresh=True)
        assert read_queue(run,first['id'])==first
        second=prepare_queue(run,pr)
        assert second['scope_id']!=first['scope_id']
        assert read_queue(run,second['id'],fresh=True)==second
    finally:project.close()


def test_optional_W_not_required_for_accepted_masks(tmp_path,monkeypatch):
    path,profiles=create_fixture(tmp_path/'input',scenes=1,objects_per_scene=3)
    desc=resolve_segmentation(path);w=tmp_path/'working-source.npz'
    w.write_bytes(b'optional synthetic W (not a mask)')
    for u in desc['units']:
        u.setdefault('source_files',[]).append(file_binding(w))
        u['key']=identity({k:v for k,v in u.items() if k!='key'})
    desc=sealed(desc)
    project=Project(tmp_path/'workspace',title='SYN AQ01 optional W',specimen='SYN')
    try:
        run=A.create_analysis(project,[desc],profiles)
        w.unlink()
        from czi_route import analysis_sources
        def fail(*args,**kw):raise AssertionError('legacy loader would open optional W')
        monkeypatch.setattr(analysis_sources,'load_unit',fail)
        result=prepare_queue(run,profile())
        assert result['status']=='DIAGNOSTIC_READY' and result['rows'][0]['features']['N_anchor']['value']==3
    finally:project.close()


def test_transient_raw_error_preserves_geometry_and_can_retry(tmp_path,monkeypatch):
    from czi_route import analysis_native
    project,run=analysis_fixture(tmp_path,scenes=1)
    actual=analysis_native.measure_stream
    try:
        def fail(*args,**kw):raise OSError('transient source I/O')
        monkeypatch.setattr(analysis_native,'measure_stream',fail)
        first=prepare_queue(run,profile())
        assert first['status']=='DIAGNOSTIC_READY' and first['rows'][0]['features']['K']['value']==0
        assert first['rows'][0]['features']['N_anchor']['value']==3
        monkeypatch.setattr(analysis_native,'measure_stream',actual)
        second=prepare_queue(run,profile())
        assert second['id']!=first['id'] and second['rows'][0]['features']['K']['value']>0
    finally:project.close()


def test_registered_offline_czi_address_is_exact_not_path_identity():
    from czi_route.analysis_anatomical_qc_inputs import _source
    unit=dict(environment_kind='REAL',scene_id='S',project_id='P',target=TARGETS[0],
              source_file_id='f'*64,grid=dict(core_source_z=[1,2]),
              native=dict(kind='REGISTERED_NATIVE_GEOMETRY',file=None,scene=dict(id='S',selectors={'S':2})))
    plan=dict(upstream=[dict(window_contrasts=[dict(target=TARGETS[0],sources=[
        dict(target=TARGETS[0],source_sha256='a'*64,input_reason=None,core_source_z=[1,2],
             rows=[dict(scene_id='S')])])])])
    assert _source(unit,plan)==dict(kind='CZI',sha256='a'*64,selectors={'S':2})
    with pytest.raises(RouteError):_source(unit,{})
    plan['upstream'][0]['window_contrasts'][0]['sources'][0]['input_reason']='RATING_SOURCE_MISMATCH'
    with pytest.raises(RouteError):_source(unit,plan)


def test_recovered_native_range_bound_to_exact_snapshot_unit_commit(tmp_path):
    sc,pr,r,f,fr,kw,field=archive_fixture(tmp_path)
    old=kw['snapshot'];w=kw['unit_witness']
    m=tmp_path/'range-snapshot.json';result=tmp_path/'result.json';commit=tmp_path/'unit-commit.json'
    p=old.provenance['FIELD',TARGETS[0]]
    src=dict(key=w['unit_key'],project_id=w['project_id'],scene_id='FIELD',target=TARGETS[0],
             grid=w['grid'],generation_id=sc['generation_id'],role='PROJECT',native=p['native'],labels=p['labels'])
    raw=dict(state='OBSERVED',source_identity='a'*64,source_Z_interpolated=False,raw_interpolated=False,
             unit='ADU',whole_core=dict(V_um3=120.,P10=3.,P95=11.,unit='ADU'))
    atomic_json(result,dict(plan_id='e'*64,unit_key=w['unit_key'],no_mask_changes=True,source_unit=src,
                            geometry=dict(V_full_um3=120.),raw=raw))
    c=sealed(dict(schema='compass.analysis-commit/1',kind='UNIT',
                  binding=dict(plan_id='e'*64,unit_key=w['unit_key']),files={'result.json':file_hash(result)}))
    atomic_json(commit,c)
    atomic_json(m,sealed(dict(old.manifest,measurement_id='d'*64,source_plan_id='e'*64,
        unit_commits=[dict(scene_id='FIELD',binding=dict(measurement_id='d'*64,commits={w['unit_key']:c['id']}))])))
    def shard(sh):
        path=tmp_path/sh['file'];return path.read_bytes(),typed_binding(path,'PROVENANCE')
    snapshot=SnapshotWitness(m.read_bytes(),typed_binding(m,'SNAPSHOT'),file_hash(m),shard)
    snapshot.add_unit_raw('FIELD',TARGETS[0],typed_binding(result,'RESULT'),typed_binding(commit,'COMMIT'))
    evidence=archived_field_evidence(sc,pr,r,'FIXTURE','FIELD',f,fr,**dict(kw,snapshot=snapshot))
    assert evidence['features']['RAW_range']['value']==8.
    raw['whole_core']['P95']=99.
    atomic_json(result,dict(read(result),raw=raw))
    with pytest.raises(RouteError):
        snapshot.add_unit_raw('FIELD',TARGETS[0],typed_binding(result,'RESULT'),typed_binding(commit,'COMMIT'))


def test_archive_witness_cannot_be_substituted_with_asserted_release(tmp_path):
    sc,pr,r,f,fr,kw,_=archive_fixture(tmp_path)
    with pytest.raises(RouteError):
        archived_field_evidence(sc,pr,r,'FIXTURE','FIELD',f,fr,**dict(kw,snapshot=None))


def test_archived_generation_cannot_be_claimed_or_changed(tmp_path):
    sc,pr,r,f,fr,kw,_=archive_fixture(tmp_path)
    wrong=sealed(dict(sc,generation_id='f'*64))
    with pytest.raises(RouteError):
        archived_field_evidence(wrong,pr,r,'FIXTURE','FIELD',f,fr,**kw)


def test_train_statistics_not_accepted_by_resealing_forged_coverage(tmp_path):
    g=reference_grid([3,10,10],[0,1,2],[2.5,.2,.2])
    l=np.zeros((3,10,10),np.uint32);l[1,3:5,3:5]=1
    path=write_reference(tmp_path/'train',l,np.ones_like(l,np.uint8),g,project='P',scene='S',
          target=TARGETS[0],role='TRAIN',environment='SYNTHETIC',
          authority=dict(id_scope='PERSISTENT_3D_INSTANCE_IDS',complete_acquired_core=True,source_sha256='a'*64))
    w=train_witness('P',TARGETS[0],[dict(path=str(path),reference_id=reference_identity(read(path)))],environment='SYNTHETIC')
    w['contrast']['coverage']=1.
    with pytest.raises(RouteError):make_profile(TARGETS[0],train_witness=sealed(w))
