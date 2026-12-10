"""AQ02 scene-level decisions on invented, fully addressed data only."""
from copy import deepcopy
from pathlib import Path
import pytest

from czi_route import analysis as A
from czi_route import analysis_anatomical_review as R
from czi_route.analysis_anatomical_review_sources import inspection,scene_record,stable_geometry
from czi_route.analysis_anatomical_qc_contracts import make_profile,DEFAULTS,TARGETS
from czi_route.analysis_contracts import atomic_json,read,sealed
from czi_route.analysis_synthetic import create_fixture
from czi_route.analysis_sources import resolve_segmentation
from czi_route.project import Project
from czi_route.core import RouteError,Cancelled,file_hash

ACTOR='AUTOMATED_AQ02_TEST'


def fixture(tmp_path,*,scenes=3,missing=False,review_required=False):
    path,profiles=create_fixture(tmp_path/'source',scenes=scenes,objects_per_scene=3,missing_channel=missing)
    p=Project(tmp_path/'workspace',title='SYN AQ02',specimen='SYN')
    run=A.create_analysis(p,[resolve_segmentation(path)],profiles,review_required=review_required)
    return p,run


def old_files(root):
    return {str(p.relative_to(root)):file_hash(p) for p in root.rglob('*') if p.is_file() and 'anatomical_qc' not in p.relative_to(root).parts}


def ready(run,target='488_soma',*,cohort=None,parent=None,preview=False,**thresholds):
    cat=R.catalogue(run);o=next(r for r in cat['options'] if r['target']==target)
    p=make_profile(target,z_step_um=o['z_step_um'],route=o['route'],values=dict(DEFAULTS,**thresholds))
    return R.prepare_review(run,p,generation_id=o['generation_id'],variant=o['variant'],cohort_id=cohort or next(b['id'] for b in cat['baselines'] if b['kind']=='ALL_EXPECTED'),parent_selection_id=parent,preview=preview)


def viewed(run,b,row,decision='INCLUDE',reason=None,**kw):
    scene=row['scene_id'];q=b['queue'];data=inspection(run,q['id'],scene);e=data['anatomical_evidence']
    assert data['unit']['target']==q['target'] and data['unit']['scene_id']==scene
    v=R.attest_view(q,e,data['anatomical_inspection'],actor=ACTOR,source_z=e['grid']['core_source_z'][0],raw_display_state='NATIVE_RAW_DISPLAYED' if data['anatomical_inspection']['raw_available'] else 'MASK_ONLY')
    return R.edit_decision(dict(row,view=v),decision,actor=ACTOR,reason=reason,**kw)


@pytest.mark.parametrize('target',TARGETS)
def test_channel_draft_confirm_and_reopen_without_writes_to_legacy(tmp_path,target):
    p,run=fixture(tmp_path)
    try:
        before=old_files(run);b=ready(run,target);q=b['queue'];d=b['draft'];rows=d['rows'];assert len(q['candidates'])==3
        assert b['summary']['effective_included_scenes']==sorted(q['candidates'])
        assert all(r['baseline']['N']==9 and r['baseline']['measured']==3 for r in b['summary']['channels'])
        with pytest.raises(RouteError,match='') as err:R.save_draft(run,d,rows,d['navigation'],actor=ACTOR,confirm=True)
        assert err.value.code=='AQ02_PENDING'
        with pytest.raises(RouteError):R.edit_decision(rows[0],'EXCLUDE',actor=ACTOR,reason=R.EXCLUDE_REASONS[0])
        rows=[viewed(run,b,r,'EXCLUDE',R.EXCLUDE_REASONS[0],request_geometry_exclusion=True) if i==0 else viewed(run,b,r) for i,r in enumerate(rows)]
        nav=dict(d['navigation'],filter='ALL',scene_id=rows[1]['scene_id'],source_z=rows[1]['view']['source_z'],label_id=None,x=5,y=6)
        saved=R.save_draft(run,d,rows,nav);reopened=R.open_draft(run,target,q['profile_id'],d['draft_id']);assert reopened['draft']==saved['draft'] and reopened['draft']['navigation']==nav
        with pytest.raises(RouteError) as err:R.save_draft(run,d,rows,nav)
        assert err.value.code=='AQ02_CONFLICT'
        v=R.save_draft(run,saved['draft'],rows,nav,actor=ACTOR,confirm=True)['selection'];assert v['target']==target and v['decision_scope']=='SCENE_SET_APPLIED_TO_ALL_CHANNELS'
        assert not v['owner_acceptance'] and v['anatomy']=='ANATOMY_UNVERIFIED' and not v['scientific_qualification']
        assert v['effective_included_scenes']==[r['scene_id'] for r in rows[1:]] and v['geometry_requested_scenes']==[rows[0]['scene_id']]
        for x in v['summary']['channels']:
            assert x['anatomical_selected']['N']==6 and x['anatomical_selected']['V_um3']==pytest.approx(x['baseline']['V_um3']*2/3)
            assert x['baseline']['rho_per_mm3']==pytest.approx(x['anatomical_selected']['rho_per_mm3'])
        assert R.read_selection(run,v['id'],fresh=True)==v
        assert old_files(run)==before
        assert not (run/'latest-report.json').exists()
    finally:p.close()


def test_source_technical_B_and_parent_never_restore_excluded_scene(tmp_path):
    from czi_route.analysis_scene_review import review_packet,save_review,require_review
    p,run=fixture(tmp_path,review_required=True)
    try:
        cid=read(run/'active-cohort.json')['cohort_id'];packet=review_packet(run,cid);scenes=[r['scene_id'] for r in packet['cohort']['scene_rows']];first=scenes[0]
        decisions={r['scene_id']:dict(r,decision='EXCLUDE' if r['scene_id']==first else 'INCLUDE',reviewed=True,reviewed_at='2026-01-01T12:00:00Z',reason='Synthetic technical test') for r in packet['cohort']['scene_rows']}
        with pytest.raises(RouteError):require_review(run,A.plan(run),cohort_id=cid)
        state=save_review(run,packet,decisions,actor=ACTOR,confirm=True);tech=state['confirmed_cohort_id'];before=old_files(run)
        b=ready(run,'647_soma',cohort=tech);d=b['draft'];assert set(d['baseline']['included_scenes'])==set(scenes)-{first}
        second=next(s for s in scenes if s!=first)
        rows=[viewed(run,b,r,'EXCLUDE',R.EXCLUDE_REASONS[1]) if r['scene_id']==second else viewed(run,b,r) for r in d['rows']]
        v=R.save_draft(run,d,rows,d['navigation'],actor=ACTOR,confirm=True)['selection'];assert set(v['effective_excluded_scenes'])=={first,second};assert v['baseline']['rows'][0]['reason']
        parent=ready(run,'647_soma',cohort=tech,parent=v['id']);assert parent['draft']['parent_selection_id']==v['id'];assert parent['draft']['rows']==v['rows']
        # A different profile or baseline cannot silently import those decisions.
        with pytest.raises(RouteError):ready(run,'647_soma',cohort=tech,parent=v['id'],n_min=1)
        with pytest.raises(RouteError):ready(run,'647_soma',cohort=cid,parent=v['id'])
        assert old_files(run)==before and require_review(run,A.plan(run),cohort_id=tech)['id']==tech
    finally:p.close()


def test_manual_review_group_scope_empty_and_technical_intent(tmp_path):
    p,run=fixture(tmp_path,scenes=1)
    try:
        b=ready(run,n_min=1);d=b['draft'];row=d['rows'][0];assert not b['queue']['required'] and row['decision']=='INCLUDE'
        manual=R.edit_decision(row,'REVIEW',actor=ACTOR);assert manual['manual']
        with pytest.raises(RouteError):R.save_draft(run,d,[manual],d['navigation'],actor=ACTOR,confirm=True)
        saved=R.save_draft(run,d,[manual],d['navigation']);d=saved['draft']
        with pytest.raises(RouteError) as err:R.save_draft(run,d,[row],d['navigation'])
        assert err.value.code=='AQ02_DECISION'
        with pytest.raises(RouteError):viewed(run,b,manual,'EXCLUDE','TECHNICAL_SEGMENTATION_DEFECT',request_geometry_exclusion=True)
        with pytest.raises(RouteError):viewed(run,b,manual,'EXCLUDE','OTHER_JUSTIFIED_EXCLUSION')
        row=viewed(run,b,manual,'EXCLUDE','TECHNICAL_SEGMENTATION_DEFECT',request_geometry_exclusion=True,geometry_reason='Synthetic geometry intent')
        with pytest.raises(RouteError) as err:R.save_draft(run,d,[row],d['navigation'],actor=ACTOR,confirm=True)
        assert err.value.code=='AQ02_EMPTY'
        v=R.save_draft(run,d,[row],d['navigation'],actor=ACTOR,confirm=True,empty_confirmed=True)['selection'];assert v['valid_empty'] and v['effective_included_scenes']==[]
        for x in v['summary']['channels']:assert x['anatomical_selected']['state']=='EMPTY_SELECTION' and x['anatomical_selected']['N']==0 and x['anatomical_selected']['rho_per_mm3'] is None
    finally:p.close()


def test_missing_peer_is_unknown_and_selected_missing_blocks(tmp_path):
    p,run=fixture(tmp_path,scenes=2,missing=True)
    try:
        b=ready(run,'488_soma');d=b['draft'];by={r['target']:r for r in b['summary']['channels']};x=by['DAPI_nucleus']['baseline'];assert x['expected']==2 and x['measured']==1 and x['missing']==1 and x['state']=='PARTIAL'
        blocked=ready(run,'DAPI_nucleus');assert len(blocked['queue']['blocked'])==1
        with pytest.raises(RouteError) as err:R.save_draft(run,blocked['draft'],blocked['draft']['rows'],blocked['draft']['navigation'],actor=ACTOR,confirm=True)
        assert err.value.code=='AQ02_BLOCKED'
    finally:p.close()


def test_stale_or_wrong_evidence_concurrent_edit_and_orphan(tmp_path,monkeypatch):
    p,run=fixture(tmp_path,scenes=2)
    try:
        b=ready(run);d=b['draft'];rows=[viewed(run,b,r) for r in d['rows']];forged=deepcopy(rows);forged[0]['view']=forged[1]['view']
        with pytest.raises(RouteError):R.save_draft(run,d,forged,d['navigation'])
        bad_view=deepcopy(rows)
        bad_view[0]['view']=sealed(dict(bad_view[0]['view'],source_z=float(bad_view[0]['view']['source_z'])))
        with pytest.raises(RouteError):R.save_draft(run,d,bad_view,d['navigation'])
        bad=deepcopy(rows);bad[0]['evidence_id']='0'*64
        with pytest.raises(RouteError):R.save_draft(run,d,bad,d['navigation'])
        # Fault injection after the immutable selection exists but before its
        # draft marker is atomically replaced: no accepted selection appears.
        save=R.atomic_json
        def fail(path,value):
            if value.get('schema')==R.DRAFT and value.get('state')=='CONFIRMED':raise OSError('SYN interrupted marker')
            return save(path,value)
        monkeypatch.setattr(R,'atomic_json',fail)
        with pytest.raises(OSError):R.save_draft(run,d,rows,d['navigation'],actor=ACTOR,confirm=True)
        files=list((run/'anatomical_qc/selections').glob('*.json'));assert len(files)==1
        with pytest.raises(RouteError):R.read_selection(run,files[0].stem)
        assert R.open_draft(run,d['target'],d['profile_id'],d['draft_id'])['draft']==d
        monkeypatch.setattr(R,'atomic_json',save)
        saved=R.save_draft(run,d,rows,d['navigation']);plan=A.plan(run);unit=next(u for u in plan['units'] if u['key']==b['queue']['rows'][0]['unit_key']);mask=Path(unit['labels']['path']);old=mask.read_bytes();mask.write_bytes(b'corrupt')
        with pytest.raises((RouteError,OSError)):R.save_draft(run,saved['draft'],rows,d['navigation'],actor=ACTOR,confirm=True)
        hist=R.open_draft(run,d['target'],d['profile_id'],d['draft_id'],fresh=False);assert hist['draft']==saved['draft'] and not hist['fresh'];mask.write_bytes(old)
    finally:p.close()


def test_accounting_reseal_cannot_replace_peer_count_and_no_overview_access(tmp_path,monkeypatch):
    p,run=fixture(tmp_path,scenes=1)
    try:
        from czi_route import analysis_anatomical_review_sources as S
        b=ready(run,'647_soma');d=b['draft'];rows=[viewed(run,b,d['rows'][0])]
        # Both envelope and geometry are validated independently of the hash.
        a=deepcopy(b['accounting']);a['rows'][0]['N']+=7;a=sealed(a)
        with pytest.raises(RouteError):S.validate_accounting(dict(a,id='f'*64),b['queue'],b['scope'])
        # Simulate a corrupted/resealed new accounting identity and its draft.
        header=R._draft_header(b['queue'],d['baseline'],a,None);forged=sealed(dict(d,**{k:v for k,v in header.items() if k!='schema'}));R._put(run/'anatomical_qc/accounting',a,R.ACCOUNTING);atomic_json(R._path(run,forged['target'],forged['profile_id'],forged['draft_id']),forged)
        with pytest.raises(RouteError) as err:R.save_draft(run,forged,rows,d['navigation'],actor=ACTOR,confirm=True)
        assert err.value.code=='AQ02_ACCOUNTING'
        # The fixture has no overview file; all accepted view inputs were
        # explicitly selected mask/support/native files of this one scene.
        assert all('overview' not in v['path'].lower() for r in b['accounting']['rows'] for v in r['bindings'])
    finally:p.close()


def test_pause_preparation_and_legacy_gate_not_bypassed(tmp_path):
    p,run=fixture(tmp_path,review_required=True)
    try:
        from czi_route.analysis_scene_review import require_review
        cat=R.catalogue(run);o=cat['options'][0];profile=make_profile(o['target'],z_step_um=o['z_step_um'],values=DEFAULTS,route=o['route']);cid=cat['baselines'][0]['id'];before=old_files(run)
        def stop(**v):
            if v['stage']=='FEATURES' and v['completed']==1:raise Cancelled()
        with pytest.raises(Cancelled):R.prepare_review(run,profile,generation_id=o['generation_id'],variant=o['variant'],cohort_id=cid,progress=stop)
        assert not R.catalogue(run)['drafts'];b=ready(run);assert len(b['queue']['rows'])==3
        with pytest.raises(RouteError):require_review(run,A.plan(run),cohort_id=cid)
        assert old_files(run)==before
    finally:p.close()


def test_committed_native_mask_only_when_raw_offline(tmp_path):
    p,run=fixture(tmp_path,scenes=1)
    try:
        assert A.execute_analysis(run)['state']=='COMPLETE'
        # Build the queue while native is offline; the committed geometry and
        # contrast remain available, and the view explicitly marks mask-only.
        plan=A.plan(run);u=next(u for u in plan['units'] if u['target']=='DAPI_nucleus');path=Path(u['native']['file']['path']);path.rename(path.with_suffix('.offline'))
        b=ready(run,'DAPI_nucleus');d=b['draft']
        assert d['baseline']['report']['state']=='COMMITTED'
        assert R._baseline_report(run,plan['id'],d['baseline']['cohort_id'],'0'*64)['state']=='WAIT_BASELINE_REPORT'
        r=viewed(run,b,d['rows'][0]);assert r['view']['raw_display_state']=='MASK_ONLY'
        assert R.save_draft(run,d,[r],d['navigation'],actor=ACTOR,confirm=True)['selection']['summary']['channels'][2]['baseline']['N']==3
    finally:p.close()
