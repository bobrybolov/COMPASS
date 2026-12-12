"""AQ03 exact data-only transfer, synthetic acquired masks and native samples."""
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
import hashlib,json,shutil,stat,zipfile
import numpy as np
import pytest

from czi_route import analysis as A, analysis_anatomical_review as R
from czi_route import analysis_maria_transfer as T
from czi_route.analysis_anatomical_review_sources import inspection
from czi_route.analysis_anatomical_qc_contracts import DEFAULTS,TARGETS,make_profile
from czi_route.analysis_contracts import canonical,read,sealed,file_binding
from czi_route.analysis_maria_package import export_package,verify_package
from czi_route.analysis_maria_transfer_archive import FULL,DELTA,MARKERS,Archive
from czi_route.analysis_sources import resolve_segmentation
from czi_route.core import Cancelled,RouteError,file_hash
from czi_route.project import Project
from test_analysis_received import packet

ACTOR='AUTOMATED_AQ03_TEST'
RESOURCES=dict(RAM_MiB=1024,disk_MiB=2048,wall_seconds=180,cache_MiB=8,export_total_MiB=256)


def test_aq06_committed_report_has_separate_bounded_json_limit(tmp_path,monkeypatch):
    from czi_route import analysis_maria_transfer_archive as Z
    assert Z.json_limit('analysis/report.json')==Z.json_limit('baseline-analysis/report.json')==128*1024**2
    assert Z.json_limit('maria-package.json')==64*1024**2
    # Exercise both I/O readers at scaled limits; no large fixture in Git.
    monkeypatch.setattr(Z,'MAX_JSON',64)
    monkeypatch.setattr(Z,'MAX_ANALYSIS_REPORT_JSON',128)
    data={'text':'x'*80};path=tmp_path/'payload.json'
    path.write_bytes(canonical(data))
    too_big=tmp_path/'oversize.json';too_big.write_bytes(canonical({'text':'x'*140}))
    names=('analysis/report.json','baseline-analysis/report.json',
           'masks/another/project/report.json','anatomical/report.json','maria-package.json')
    e=Z.Entries()
    for n in names:e.add(n,path,'TEST')
    for n in names[:2]:assert e.json(n)==data
    for n in names[2:]:
        with pytest.raises(RouteError,match='лимит'):e.json(n)
    with pytest.raises(RouteError):e.json(names[0],cap=64)
    e2=Z.Entries();e2.add(names[0],too_big,'TEST')
    with pytest.raises(RouteError):e2.json(names[0])
    zfile=tmp_path/'small.zip'
    with zipfile.ZipFile(zfile,'w') as z:
        for n in names:z.writestr(n,path.read_bytes())
    with zipfile.ZipFile(zfile) as z:
        a=Z.Archive.__new__(Z.Archive);a.z=z;a.index={i.filename:i for i in z.infolist()};a.files=e.files
        for n in names[:2]:assert a.json(n)==data
        for n in names[2:]:
            with pytest.raises(RouteError,match='лимит'):a.json(n)
        with pytest.raises(RouteError):a.json(names[0],cap=64)
    assert Z.json_limit('analysis/report.json',256)==128


def descriptor_with_raw(received,folder):
    descriptor=resolve_segmentation(received);folder.mkdir(exist_ok=True)
    for i,u in enumerate(descriptor['units']):
        if u['state']!='READY':continue
        g=u['grid'];shape=(len(g['context_source_z']),*g['shape_yx'])
        path=folder/f'syn-native-{i}.npy'
        arr=np.random.default_rng(3310+i).integers(30,300,size=shape,dtype=np.uint16)
        np.save(path,arr,allow_pickle=False)
        u['native']=dict(kind='SYNTHETIC_NPY',environment_kind='SYNTHETIC',role='NATIVE_RAW',
             file=file_binding(path),source_z=g['context_source_z'],spacing_zyx_um=g['spacing_zyx_um'],
             origin_xyz_um=g['origin_xyz_um'],transform='VERIFIED_AXIS_ALIGNED_PHYSICAL_FOOTPRINTS',
             coordinate_error_xyz_um=[0.,0.,0.],registration='VERIFIED_SAME_SOURCE_SCENE_AXES',
             target=u['target'],unit='SYNTHETIC_ADU',acquisition_family='SYN_AQ03')
    return sealed(descriptor)


def make_selection(root,target='647_soma',*,cohort=None,exclude_index=0,parent=None,empty=False):
    cat=R.catalogue(root);o=next(x for x in cat['options'] if x['target']==target)
    profile=make_profile(target,z_step_um=o['z_step_um'],route=o['route'],values=DEFAULTS)
    b=R.prepare_review(root,profile,generation_id=o['generation_id'],variant=o['variant'],
         cohort_id=cohort or next(r['id'] for r in cat['baselines'] if r['kind']=='ALL_EXPECTED'),parent_selection_id=parent)
    if b.get('selection'):return b['selection']
    rows=[]
    for i,row in enumerate(b['draft']['rows']):
        data=inspection(root,b['queue']['id'],row['scene_id']);e=data['anatomical_evidence']
        view=R.attest_view(b['queue'],e,data['anatomical_inspection'],actor=ACTOR,
                          source_z=e['grid']['core_source_z'][0],raw_display_state='NATIVE_RAW_DISPLAYED' if data['anatomical_inspection']['raw_available'] else 'MASK_ONLY')
        rows.append(R.edit_decision(dict(row,view=view),'EXCLUDE' if i==exclude_index else 'INCLUDE',actor=ACTOR,
                      reason=R.EXCLUDE_REASONS[0],request_geometry_exclusion=i==exclude_index))
    return R.save_draft(root,b['draft'],rows,b['draft']['navigation'],actor=ACTOR,confirm=True,empty_confirmed=empty)['selection']


@pytest.fixture(scope='module')
def case(tmp_path_factory):
    root=tmp_path_factory.mktemp('aq03');native,received=packet(root);desc=descriptor_with_raw(received,root/'native-syn')
    p=Project(root/'work',title='SYN AQ03');run=A.create_analysis(p,[desc],resources=RESOURCES);assert A.execute_analysis(run)['state']=='COMPLETE'
    report=run/read(run/'latest-report.json')['path'];legacy=root/'legacy.zip';export_package(report,legacy,maximum_MiB=256)
    try:yield dict(root=root,native=native,received=received,descriptor=desc,project=p,run=run,report=report,legacy=legacy)
    finally:p.close()


def old_bytes(run):
    return {str(p.relative_to(run)):file_hash(p) for p in run.rglob('*') if p.is_file() and 'anatomical_qc' not in p.relative_to(run).parts}


@pytest.mark.parametrize('target',TARGETS)
def test_full_delta_same_roster_and_exact_masks(case,target,tmp_path):
    run=case['run'];before=old_bytes(run);v=make_selection(run,target)
    full=tmp_path/'full.zip';delta=tmp_path/'delta.zip'
    preview=T.preflight(run,v['id'],destination=full,maximum_MiB=256)
    assert preview['state']=='READY' and preview['budget']['required_free_bytes']>preview['budget']['uncompressed_bytes']
    result=T.export_transfer(run,v['id'],full,expected_manifest_id=preview['manifest_id'],maximum_MiB=256)
    m=result['manifest'];s=result['selection'];assert m['schema']==FULL and m['expected_units']==m['measured_units']==6
    assert m['anatomical_selection']['source_selection_id']==v['id'] and s['target']==target and not s['owner_acceptance']
    assert s['effective_included_scenes']==v['effective_included_scenes'] and s['geometry_requested_scenes']==v['geometry_requested_scenes']
    assert result['summary']['channels']==v['summary']['channels']
    assert sum(r['anatomical_included'] is False for r in m['units'])==3
    assert all(r['analysis_included'] for r in m['units'])
    assert not m['raw_included'] and len(m['raw_sources'])==6 and all(r['state']=='EXTERNAL_REFERENCE' for r in m['raw_sources'])
    assert any(r['media_type']=='application/x-npy' and r['state']=='EXTERNAL_REFERENCE' for r in result['bindings']['rows'])
    assert all('path' not in r for r in result['bindings']['rows'])
    with zipfile.ZipFile(full) as z,zipfile.ZipFile(case['legacy']) as old:
        assert z.read('analysis/report.json')==case['report'].read_bytes()
        masks=[n for n in old.namelist() if n.startswith('masks/') and n.endswith(('/labels_context.ome.tif','/labels_core.ome.tif','/observation_support.ome.tif'))]
        assert len(masks)==18 and all(z.read(n)==old.read(n) for n in masks)
        assert not any(n.startswith('raw/') or n.endswith(('.npy','.npz','.pt','.pth','.czi')) for n in z.namelist())
        for n in z.namelist():
            if n.startswith('anatomical/'):assert str(case['root']).encode() not in z.read(n)
    with pytest.raises(RouteError):verify_package(full,maximum_MiB=256)
    assert T.verify_transfer(case['legacy'],maximum_MiB=256)['state']=='VERIFIED_LEGACY'
    assert T.verify_transfer(full,maximum_MiB=256)['manifest']==m
    assert T.preflight(run,v['id'],mode='DELTA')['state']==T.WAIT_BASE
    assert T.preflight(run,v['id'],mode='DELTA',base_path=case['legacy'])['state']==T.WAIT_BASE
    d=T.export_transfer(run,v['id'],delta,mode='DELTA',base_path=case['legacy'],base_accepted=True,maximum_MiB=256)
    assert d['manifest']['schema']==DELTA and d['state']==T.DELTA_OK
    assert all(n.startswith('anatomical/') and n.endswith('.json') for n in d['manifest']['files'])
    assert d['manifest']['accepted_base']['archive_sha256']==file_hash(case['legacy'])
    assert d['manifest']['accepted_base']['report_sha256']==file_hash(case['report'])
    assert T.verify_transfer(delta,maximum_MiB=256)['state']==T.WAIT_BASE
    assert T.verify_transfer(delta,base_path=case['legacy'],maximum_MiB=256)['manifest']==d['manifest']
    assert delta.stat().st_size<full.stat().st_size and old_bytes(run)==before


def altered_zip(source,dest,edit,*,extra=None):
    with zipfile.ZipFile(source) as a:
        m=json.loads(a.read('maria-package.json'));name,marker,kind=MARKERS[m['schema']]
        payload={n:a.read(n) for n in m['files']}
    edit(m,payload)
    m=sealed(m);data=canonical(m)+b'\n'
    with zipfile.ZipFile(dest,'w',compression=zipfile.ZIP_DEFLATED) as z:
        for n,b in payload.items():z.writestr(n,b)
        z.writestr(name,data);z.writestr(marker,canonical(dict(schema=kind,manifest_sha256=hashlib.sha256(data).hexdigest()))+b'\n')
        if extra:extra(z)
    return dest


@pytest.fixture
def full_case(case,tmp_path):
    v=make_selection(case['run'],'647_soma');out=tmp_path/'source.zip'
    T.export_transfer(case['run'],v['id'],out,maximum_MiB=256);return out,v


def test_delta_on_full2_and_exact_base_bytes(case,full_case,tmp_path):
    base,_=full_case;v=make_selection(case['run'],'DAPI_nucleus');out=tmp_path/'delta.zip'
    d=T.export_transfer(case['run'],v['id'],out,mode='DELTA',base_path=base,base_accepted=True,maximum_MiB=256)
    assert d['manifest']['accepted_base']['package_schema']==FULL
    # Same numeric data but different transport SHA is not this exact base.
    with pytest.raises(RouteError) as err:T.verify_transfer(out,base_path=case['legacy'],maximum_MiB=256)
    assert err.value.code=='AQ03_BASE_MISMATCH'
    other=tmp_path/'other.zip';shutil.copy2(base,other)
    with zipfile.ZipFile(other,'a') as z:z.comment=b'changed transport envelope'
    with pytest.raises(RouteError) as err:T.verify_transfer(out,base_path=other,maximum_MiB=256)
    assert err.value.code=='AQ03_BASE_MISMATCH'
    assert T.verify_transfer(out,base_path=base,maximum_MiB=256)['state']==T.DELTA_OK


def test_resealed_membership_mask_and_foreign_channel_rejected(full_case,tmp_path):
    base,_=full_case
    def membership(m,payload):m['units'][0]['anatomical_included']=not m['units'][0]['anatomical_included']
    def missing(m,payload):
        name=next(n for n in payload if n.startswith('masks/') and n.endswith('/labels_context.ome.tif'))
        del payload[name];del m['files'][name]
    def channel(m,payload):
        m['anatomical_selection']=sealed(dict(m['anatomical_selection'],diagnostic_target='DAPI_nucleus'))
    for i,change in enumerate((membership,missing,channel)):
        bad=altered_zip(base,tmp_path/f'bad{i}.zip',change)
        with pytest.raises(RouteError):T.verify_transfer(bad,maximum_MiB=256)


def test_duplicate_traversal_symlink_and_budget(full_case,tmp_path):
    source,_=full_case
    symlink=zipfile.ZipInfo('evil-link');symlink.create_system=3;symlink.external_attr=(stat.S_IFLNK|0o777)<<16
    extras=[lambda z:z.writestr('../escape','x'),lambda z:z.writestr('ANALYSIS/report.json','{}'),
            lambda z:z.writestr(symlink,'elsewhere'),lambda z:z.writestr('analysis/extra.json','{}')]
    for i,extra in enumerate(extras):
        bad=altered_zip(source,tmp_path/f'path{i}.zip',lambda *_:None,extra=extra)
        with pytest.raises(RouteError):T.verify_transfer(bad,maximum_MiB=256)
    with pytest.raises(RouteError):T.verify_transfer(source,maximum_MiB=.001)


def test_atomic_budget_abort_stale_preview_and_no_clobber(case,tmp_path):
    run=case['run'];v=make_selection(run);dest=tmp_path/'new.zip'
    with pytest.raises(RouteError):
        T.export_transfer(run,v['id'],dest,maximum_MiB=.001)
    assert not dest.exists()
    with patch('czi_route.analysis_maria_transfer_archive.shutil.disk_usage',return_value=type('Disk',(),{'free':1})()):
        with pytest.raises(RouteError) as err:T.export_transfer(run,v['id'],dest,maximum_MiB=256)
        assert err.value.code=='MARIA_PACKAGE_DISK'
    with pytest.raises(RouteError) as err:T.export_transfer(run,v['id'],dest,maximum_MiB=256,expected_manifest_id='0'*64)
    assert err.value.code=='AQ03_STALE_PREVIEW'
    stopped=False
    def progress(**kw):
        nonlocal stopped
        if kw.get('stage')=='COPY':stopped=True
    def boundary():
        if stopped:raise Cancelled()
    with pytest.raises(Cancelled):T.export_transfer(run,v['id'],dest,maximum_MiB=256,boundary=boundary,progress=progress)
    assert not dest.exists() and not list(tmp_path.glob('.maria-aq03-building-*'))
    dest.write_bytes(b'owner existing file')
    with pytest.raises(RouteError):T.export_transfer(run,v['id'],dest,maximum_MiB=256)
    assert dest.read_bytes()==b'owner existing file'
    plan=A.plan(run);mask=Path(next(u['labels']['path'] for u in plan['units'] if u['target']==v['target']))
    data=mask.read_bytes();mask.write_bytes(data[:-1]+bytes([data[-1]^1]))
    try:
        with pytest.raises(RouteError):T.preflight(run,v['id'],maximum_MiB=256)
    finally:mask.write_bytes(data)


def test_missing_report_is_created_explicitly_from_measurements(case,tmp_path):
    run=A.create_analysis(case['project'],[case['descriptor']],resources=RESOURCES);A.execute_analysis(run)
    report=run/read(run/'latest-report.json')['path']
    # This is an invented fixture only; keep the original files, don't alter
    # any committed measurement, then simulate an absent report for this run.
    shutil.move(report.parent,tmp_path/'saved-report');shutil.move(run/'latest-report.json',tmp_path/'saved-pointer.json')
    v=make_selection(run);assert v['baseline']['report']['state']==T.WAIT_REPORT
    before={str(p.relative_to(run)):file_hash(p) for p in (run/'units').rglob('*') if p.is_file()}
    r=T.preflight(run,v['id'],maximum_MiB=256);assert r['state']==T.WAIT_REPORT and r['can_create_report']
    with patch('czi_route.analysis._compute_unit',side_effect=AssertionError('no new measurements')):
        new=T.create_baseline_report(run,v['id'])
    assert new['created'] and new['baseline_report']['attachment']=='ATTACHED_TO_EXACT_LEDGER'
    assert not (run/'latest-report.json').exists()
    assert R.read_selection(run,v['id'],fresh=True)==v
    out=tmp_path/'new-report-package.zip'
    assert T.export_transfer(run,v['id'],out,maximum_MiB=256)['state']==T.FULL_OK
    assert before=={str(p.relative_to(run)):file_hash(p) for p in (run/'units').rglob('*') if p.is_file()}


def test_technical_gate_and_external_binary_evidence(case,tmp_path):
    from czi_route.analysis_scene_review import review_packet,save_review
    from czi_route.analysis_report import create_analysis_report
    run=A.create_analysis(case['project'],[case['descriptor']],resources=RESOURCES,review_required=True)
    initial=read(run/'active-cohort.json')['cohort_id'];packet_=review_packet(run,initial)
    # Use the real old AF488 review operation, including RAW and mask bindings.
    rows=packet_['cohort']['scene_rows'];first=rows[0]['scene_id']
    decisions={r['scene_id']:dict(r,decision='EXCLUDE' if r['scene_id']==first else 'INCLUDE',reviewed=True,
        reviewed_at='2026-01-01T00:00:00Z',reason='SYN technical QC') for r in rows}
    review=save_review(run,packet_,decisions,actor=ACTOR,confirm=True);cid=review['confirmed_cohort_id']
    assert A.execute_analysis(run)['state']=='COMPLETE'
    create_analysis_report(run,initial)
    v=make_selection(run,'DAPI_nucleus',cohort=cid,exclude_index=1,empty=True);assert v['valid_empty']
    out=tmp_path/'technical.zip';r=T.export_transfer(run,v['id'],out,maximum_MiB=256)
    m=r['manifest'];assert m['qc_comparison']['schema']=='compass.analysis-qc-comparison/2'
    assert m['qc_comparison']['priority_target']=='488_soma' and m['anatomical_selection']['diagnostic_target']=='DAPI_nucleus'
    assert sum(x['analysis_included'] for x in m['units'])==3 and all(x['anatomical_included'] is False for x in m['units'])
    assert r['selection']['valid_empty'] and r['summary']['anatomical_excluded_scenes']==v['summary']['anatomical_excluded_scenes']
    assert any(x['media_type']=='application/x-npy' and x['state']=='EXTERNAL_REFERENCE' for x in r['bindings']['rows'])
    with zipfile.ZipFile(out) as z:
        assert not any(n.startswith(('raw/','qc-evidence/')) or n.endswith(('.npy','.npz','.pt','.czi')) for n in z.namelist())
    # An explicit RAW option does not relabel synthetic NPY as a real CZI.
    other=tmp_path/'raw-request.zip';raw=T.export_transfer(run,v['id'],other,include_raw=True,maximum_MiB=256)
    assert raw['manifest']['raw_requested'] and not raw['manifest']['raw_included']


def test_peer_numeric_reconciliation_on_exact_mask(case,full_case):
    from czi_route.analysis_maria_transfer_base import base_context
    from czi_route.analysis_maria_transfer_geometry import verify_overlay_geometry
    from czi_route.analysis_maria_transfer_overlay import read_doc,SCHEMAS,EVIDENCE
    full,_=full_case
    with Archive(full,maximum_MiB=256) as store:
        m=store.verify();x=m['anatomical_selection'];docs=x['documents'];ctx=base_context(store,m)
        accounting=read_doc(store,docs['accounting'],SCHEMAS['accounting']);walk=read_doc(store,docs['crosswalk'],SCHEMAS['crosswalk'])
        ev={s:read_doc(store,r,EVIDENCE) for s,r in x['evidence'].items()}
        matched=next(r for r in accounting['rows'] if r['target']!='647_soma')
        matched['N']+=10
        with pytest.raises(RouteError) as err:verify_overlay_geometry(ctx,store,walk,sealed(accounting),ev,lambda:None)
        assert err.value.code=='AQ03_MASK_GEOMETRY'


@pytest.mark.parametrize("value",[b'{"x":1e400}',b'{"x":-1e400}',b'{"x":NaN}',b'{"x":1,"x":2}'])
def test_strict_nonfinite_and_duplicate_json(value):
    from czi_route.analysis_maria_transfer_archive import parse
    with pytest.raises(RouteError):parse(value)


def test_exact_committed_xy_diagnostics_and_profile_without_extra_arrays(case,tmp_path):
    from czi_route.analysis_qc import P16
    from czi_route.analysis_xy_qc_contracts import EVIDENCE,VARIANT_FIELDS,freeze_profile
    from czi_route.analysis_xy_qc_synthetic import diagnostic
    from czi_route.analysis_scene_review import review_packet,save_review
    from czi_route.analysis_report import create_analysis_report
    from czi_route.analysis_contracts import atomic_json
    d=deepcopy(case['descriptor'])
    # A declared synthetic TRAIN profile, not a biological or compatibility
    # admission of the analytical PROJECT fixture.
    training=[]
    for i in range(2):
        p=tmp_path/f'train-fixture-{i}.npy';np.save(p,np.ones((3,4,4),dtype=np.uint32))
        training.append(file_binding(p))
    proof=sealed(dict(schema=EVIDENCE,project_id=d['project_id'],state='VERIFIED',
        role='TRAIN',scenes=['SYN_TRAIN_A','SYN_TRAIN_B'],source_bindings=training,
        compatibility=[{k:'a'*64 for k in VARIANT_FIELDS}],thresholds=P16,
        CHECK_arrays_read=0,qualification='ENGINEERING_NOT_ACCURACY'))
    proof_path=tmp_path/'training-proof.json';atomic_json(proof_path,proof)
    profile=freeze_profile(d['project_id'],[file_binding(proof_path)])
    for i,u in enumerate(d['units']):
        if u['target']!='488_soma':continue
        g=u['grid'];shape=(len(g['context_source_z']),*g['shape_yx'])
        u['qc_diagnostics']=diagnostic(u,tmp_path/f'diagnostic-{i}',np.ones(shape,dtype=np.float32))
    d=sealed(d)
    run=A.create_analysis(case['project'],[d],dict(route_qc=profile),resources=RESOURCES,review_required=True)
    initial=read(run/'active-cohort.json')['cohort_id'];review=review_packet(run,initial)
    decisions={r['scene_id']:dict(r,decision='INCLUDE',reviewed=True,reviewed_at='2026-01-01T00:00:00Z',
                                 reason='SYN engineering review') for r in review['cohort']['scene_rows']}
    selected=save_review(run,review,decisions,actor=ACTOR,confirm=True)['confirmed_cohort_id']
    assert A.execute_analysis(run)['state']=='COMPLETE'
    create_analysis_report(run,initial)
    v=make_selection(run,'647_soma',cohort=selected)
    report=Path(R.read_selection(run,v['id'])['baseline']['report']['binding']['path'])
    full=tmp_path/'diagnostics-full.zip';legacy=tmp_path/'diagnostics-legacy.zip';delta=tmp_path/'diagnostics-delta.zip'
    lp=T.legacy_preflight(report,legacy,maximum_MiB=256);export_package(report,legacy,maximum_MiB=256)
    assert lp['manifest_id']==verify_package(legacy)['id']
    result=T.export_transfer(run,v['id'],full,maximum_MiB=256)
    m=result['manifest'];assert result['state']==T.FULL_OK and m['qc_comparison']['profile']['file']=='analysis/qc_diagnostics/profile.json'
    with zipfile.ZipFile(full) as z:
        arrays=[n for n in z.namelist() if n.endswith('.npy')]
        assert len(arrays)==4 and all(n.startswith(('analysis/qc_diagnostics/','baseline-analysis/qc_diagnostics/')) and n.endswith('/cellprob.npy') for n in arrays)
        assert all(z.read(n)==(report.parent/Path(n).relative_to('analysis')).read_bytes() for n in arrays if n.startswith('analysis/'))
        assert not any(n.startswith(('raw/','qc-evidence/')) for n in z.namelist())
    assert T.export_transfer(run,v['id'],delta,mode='DELTA',base_path=legacy,base_accepted=True,maximum_MiB=256)['state']==T.DELTA_OK
    assert T.verify_transfer(delta,base_path=legacy,maximum_MiB=256)['state']==T.DELTA_OK


@pytest.mark.parametrize("prefix",["analysis","baseline-analysis"])
@pytest.mark.parametrize("defect",[None,"shape","dtype","unknown_inner","unexpected_npz","unbound_model","foreign_commit"])
def test_aq06_only_report_bound_cluster_arrays_are_portable(tmp_path,prefix,defect):
    from czi_route.analysis_maria_transfer_archive import Entries,cluster_npz_member
    from czi_route.analysis_maria_transfer_base import committed_cluster_arrays
    arrays=dict(means=np.ones((2,3),float),covariances=np.ones((2,3),float),
                weights=np.full(2,.5),scale_center=np.ones(3),scale_MAD=np.ones(3),
                PCA_components=np.ones((2,3)),PCA_center=np.ones(3),PCA_variance=np.full(2,.5))
    if defect=="shape":arrays["means"]=np.ones((2,4),float)
    if defect=="dtype":arrays["weights"]=np.ones(2,np.int64)
    if defect=="unknown_inner":arrays["unrelated"]=np.ones(1)
    p=tmp_path/"model.npz";np.savez(p,**arrays)
    binding=dict(recipe=dict(K_max=6,features_max=12))
    model=sealed(dict(schema="compass.analysis-cluster/1",state="FITTED",target="488_soma",
                      feature_mode="MORPHOLOGY",K=2,selected_features=[{"name":f"f{i}"} for i in range(3)],
                      PCA_explained_variance=[.5,.5],binding=binding,scientific_qualification=False,
                      arrays=dict(file="model-arrays.npz",sha256=file_hash(p))))
    mid=model["id"];folder=f"{prefix}/models/{mid}";name=folder+"/model-arrays.npz"
    assert cluster_npz_member(name)
    e=Entries();role="COMMITTED_ANALYSIS" if prefix=="analysis" else "BASELINE_COMMITTED_ANALYSIS"
    e.add(name,p,role);e.add_json(folder+"/cluster-model.json",model,role)
    b=binding if defect!="foreign_commit" else {"recipe":{"K_max":5,"features_max":12}}
    nested=sealed(dict(schema="compass.analysis-commit/1",kind="CLUSTER",binding=b,
                       files={"model-arrays.npz":file_hash(p),"cluster-model.json":e.files[folder+"/cluster-model.json"]["sha256"]}))
    e.add_json(folder+"/commit.json",nested,role)
    row=dict(model=f"models/{mid}/cluster-model.json",model_id=mid,state="FITTED",target="488_soma",mode="MORPHOLOGY",K=2)
    if defect=="unexpected_npz":e.add(prefix+"/model-arrays.npz",p,role)
    report=dict(cluster_results=[] if defect=="unbound_model" else [row])
    manifest=dict(schema=FULL,files=e.files,raw_sources=[],raw_included=False,raw_requested=False)
    if defect is None:
        T._payload_policy(manifest)
        committed_cluster_arrays(e,prefix,report,set(e.files))
    else:
        with pytest.raises(RouteError):
            T._payload_policy(manifest)
            committed_cluster_arrays(e,prefix,report,set(e.files))
