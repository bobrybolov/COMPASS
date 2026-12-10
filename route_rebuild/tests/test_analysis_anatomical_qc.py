"""Analytical AQ01 fixtures; no real CZI, weights, or GT payload in Git."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import math
import random

import numpy as np
import pytest

from czi_route.core import Cancelled, RouteError, identity, file_hash
from czi_route.analysis_contracts import read, sealed, atomic_json
from czi_route.analysis_anatomical_qc_contracts import (
    DEFAULTS, make_profile, make_scope, validate_profile, threshold_voxels, volume_voxels,
)
from czi_route.analysis_anatomical_qc import (
    evidence, unavailable_evidence, validate_evidence, build_queue, compare_queues,
    source_address, object_record, photometry,
)
from czi_route.analysis_anatomical_qc_inputs import lattice_rows

TARGETS=('488_soma','647_soma','DAPI_nucleus')
SRC='f'*64
SOURCE=source_address(SRC,{'S':0},kind='SYNTHETIC')


def grid(*,pitch=(2.5,.2,.2),shape=(200,200),z=tuple(range(9)),core=(2,3,4,5,6)):
    return dict(axes='ZYX',coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',
                spacing_zyx_um=list(pitch),origin_xyz_um=[0.,0.,0.],
                shape_yx=list(shape),context_source_z=list(z),core_source_z=list(core))


def profile(**kw):
    return make_profile(kw.pop('target',TARGETS[0]),grouping=kw.pop('grouping','PROJECT_REPLAY'),
                        values=dict(DEFAULTS,**kw))


def scope(scenes,pr,*,generation='a'*64,mode='LOCAL',unknown_release=False):
    return make_scope(project_id='SYN_AQ01',plan_id='e'*64,generation_id=generation,target=pr['target'],
        roster=[dict(scene_id=s,unit_key='UNIT-'+s) for s in scenes],
        release=dict(mode=mode,model_sha256=None if unknown_release else 'b'*64,
                     route=pr['route'],method='G0',assembly_profile_sha256='c'*64,
                     inference_profile_sha256='d'*64),
        environment_kind='SYNTHETIC',source_kind='SYNTHETIC_FIXTURE')


def photo(c=0.,*,ep=0.,mad=1.,observed=True,eligible=True,authority='VERIFIED_NATIVE_SOURCE',raw=True):
    b=100.
    return photometry(dict(median=b+c*1.4826*mad,q_raw_J_over_V=200.,
                      digital_endpoint_fraction=ep) if raw else None,
        dict(state='OBSERVED' if observed else 'UNSUPPORTED',median=b,MAD=mad),
        eligible_geometry=eligible,authority=authority,source_sha256=SRC,unit='ADU')


def obj(i,*,z=(3,4),n=20,nc=None,point=None,complete=True,anchor=True,p=None):
    return object_record(id=i,anchor_xyz_um=point or [float(i),1.,10.0],
        anchor_in_core=anchor,observed_complete=complete,context_voxels=n,
        core_voxels=n if nc is None else nc,occupied_source_z=z,photo=p)


def ev(sc,pr,s,objects,*,g=None,observed=None,family='MODE1',anatomy=None):
    g=g or grid()
    total=len(g['core_source_z'])*math.prod(g['shape_yx'])
    observed=total if observed is None else observed
    return evidence(sc,pr,scene_id=s,unit_key='UNIT-'+s,source=SOURCE,grid=g,
        geometry=dict(observed_voxels=observed,foreground_voxels=sum(o['core_voxels'] for o in objects),
                      support_profile=dict(kind='FULL_RECTANGULAR') if observed==total else
                         dict(kind='NONRECTANGULAR_EXACT',sha256='f'*64)),
        objects=objects,geometry_authority='ANALYTICAL',acquisition_family=family,anatomical_stratum=anatomy)


def val(e,k):return e['features'][k]['value']


def queue_for(rows,pr=None,**kw):
    pr=pr or profile();s=scope([f'S{i:02d}' for i in range(len(rows))],pr)
    return build_queue(s,pr,[ev(s,pr,r['scene_id'],o,**kw) for r,o in zip(s['roster'],rows,strict=True)])


def test_profile_is_channel_specific_and_rank_contract_is_frozen():
    p=[make_profile(t) for t in TARGETS]
    assert len({v['id'] for v in p})==3
    assert p[0]['basis']=='TH_EXPLORATORY_START'
    assert p[1]['basis']=='TH_TEMPLATE_COPIED_PROVISIONAL'
    assert all(v['scientific_qualification'] is False and v['CHECK_used'] is False for v in p)
    with pytest.raises(RouteError):make_profile(TARGETS[0],z_step_um=1.)
    with pytest.raises(RouteError):make_profile(TARGETS[0],values=dict(DEFAULTS,p=float('nan')))
    with pytest.raises(RouteError):make_profile(TARGETS[0],values=dict(DEFAULTS,G_max=True))
    with pytest.raises(RouteError):make_profile(TARGETS[0],values=dict(DEFAULTS,p=.6))
    with pytest.raises(RouteError):validate_profile(sealed(dict(p[0],CHECK_used=True)))
    sc=scope(['S'],p[0])
    with pytest.raises(RouteError):ev(sc,p[1],'S',[])
    with pytest.raises(RouteError):ev(sc,p[0],'S',[],g=grid(pitch=(1.,.2,.2)))


def test_physical_threshold_and_sparse_uint32_id_are_exact():
    pr=profile();sc=scope(['S'],pr)
    o=[obj(2**32-1,n=1000,z=(2,3,4),point=[10.,10.,8.75]),
       obj(3,n=999,z=(2,3,4),point=[1.,2.,8.75]),
       obj(8,n=999,z=(2,4),point=[2.,2.,8.75]),
       obj(11,n=1000,z=(2,4),point=[5.,2.,8.75])]
    e=ev(sc,pr,'S',o)
    assert threshold_voxels(grid(),100)==1000
    assert volume_voxels(100,grid(),maximum=9999)==1000
    assert val(e,'G')==1 and val(e,'S')==.25
    details={r['id']:r for r in e['object_diagnostics']}
    assert details[8]['occupied_planes']==2
    assert details[8]['occupied_depth_um']==5.
    assert details[8]['axial_span_um']==7.5
    assert details[2**32-1]['representative']
    assert val(e,'N_anchor')==4
    assert val(e,'V_mask_core_um3')==pytest.approx(399.8)
    assert val(e,'U')==3998/(5*200*200)


def test_dimensions_empty_halo_anchor_support_and_invalid_grid():
    g=grid(shape=(12,12));shape=(9,12,12)
    labels=np.zeros(shape,np.uint32);support=np.ones(shape,np.uint8)
    rows,geo=lattice_rows(labels,support,g)
    assert not rows and geo['foreground_voxels']==0
    # Same ID only in the two halo planes, with its bbox anchor in CORE.
    labels[1,3,3]=np.uint32(2**32-1);labels[7,3,3]=np.uint32(2**32-1)
    rows,geo=lattice_rows(labels,support,g)
    assert len(rows)==1 and rows[0]['id']==2**32-1
    assert rows[0]['core']['voxel_count']==0 and rows[0]['anchor_in_core'] is True
    assert rows[0]['observed_complete'] is True and geo['foreground_voxels']==0
    # Add intersecting mask whose bbox anchor is outside CORE: must still
    # contribute to CORE occupancy, but not N.
    labels[:3,4,5]=2
    rows,geo=lattice_rows(labels,support,g)
    assert geo['foreground_voxels']==1 and next(r for r in rows if r['id']==2)['anchor_in_core'] is False
    # Exact observed support is nonrectangular; a bbox anchor in a hole is not counted.
    labels[:]=0;labels[3,5,4]=7;labels[3,5,6]=7;support[3,5,5]=0
    rows,geo=lattice_rows(labels,support,g)
    assert rows[0]['anchor_in_core'] is False and not rows[0]['observed_complete']
    assert geo['support_profile']['kind']=='NONRECTANGULAR_EXACT'
    assert geo['observed_voxels']==5*12*12-1
    with pytest.raises(RouteError):lattice_rows(labels,np.zeros(shape,np.uint8),g)
    with pytest.raises(RouteError):lattice_rows(labels.astype(np.float32),support,g)
    invalid=deepcopy(g);invalid['context_source_z'][3]=9
    with pytest.raises(RouteError):lattice_rows(labels,support,invalid)
    invalid=deepcopy(g);invalid['axes']='XYZ'
    with pytest.raises(RouteError):lattice_rows(labels,support,invalid)


def test_valid_empty_and_masks_without_anchors_are_distinct():
    pr=profile();sc=scope(['a','b','c'],pr)
    a=ev(sc,pr,'a',[])
    assert a['state']=='VALID_EMPTY' and val(a,'N_anchor')==0 and val(a,'S') is None
    assert val(a,'F') is None and val(a,'L') is None and val(a,'G')==0
    b=ev(sc,pr,'b',[obj(1,z=(1,2),n=10,nc=1,point=[1.,1.,4.9],anchor=False)])
    assert b['state']=='OBSERVED' and val(b,'N_anchor')==0 and val(b,'N_intersect')==1
    assert 'MASKS_WITHOUT_CORE_ANCHORS' in b['flags']
    c=ev(sc,pr,'c',[obj(1,z=(1,7),n=2,nc=0,point=[1.,1.,11.25])])
    assert c['state']=='VALID_EMPTY' and val(c,'N_anchor_only')==1 and val(c,'N_anchor')==1
    q=build_queue(sc,pr,[a,b,c])
    assert len(q['candidates'])==3 and all(r['decision']=='NOT_REVIEWED' for r in q['rows'])


def test_core_contact_is_not_context_truncation_and_support_gap_is():
    g=grid(shape=(15,15));l=np.zeros((9,15,15),np.uint32);s=np.ones_like(l,np.uint8)
    l[2:4,4:6,4:6]=1;l[3:5,0:2,9:11]=2;l[3:5,8:10,5:7]=3;s[3,8,7]=0
    rows,_=lattice_rows(l,s,g);d={r['id']:r for r in rows}
    assert d[1]['observed_complete'] and not d[2]['observed_complete'] and not d[3]['observed_complete']
    assert 'CORE_BOUNDARY_CONTACT_NOT_CONTEXT_TRUNCATION' in d[1]['flags']


def test_crowding_uses_physical_xyz_and_different_ids_at_exact_radius():
    pr=profile();sc=scope(['S'],pr)
    o=[obj(1,point=[2.,2.,11.25]),obj(2,point=[8.,2.,11.25]),
       obj(3,z=(5,6),point=[2.,2.,16.25]), # closer in Z (5 um)
       obj(4,point=[26.,2.,11.25]),obj(5,point=[32.0000001,2.,11.25]),
       obj(6,n=1200,z=(2,3,4),point=[3.,2.,8.75])]
    e=ev(sc,pr,'S',o)
    assert val(e,'S')==5/6 and val(e,'F')==3/6
    d={r['id']:r for r in e['object_diagnostics']}
    assert d[1]['nearest_small_id']==3
    assert d[2]['nearest_small_distance_um']==6.
    assert not d[4]['crowded']
    for r in d.values():
        if r['short_small']:
            i=r['id'];x=next(o['anchor_xyz_um'] for o in o if o['id']==i)
            expected=min((math.dist(x,k['anchor_xyz_um']),k['id']) for k in o if k['id']!=i and k['id']!=6)
            assert r['nearest_small_id']==expected[1]
            assert r['nearest_small_distance_um']==pytest.approx(expected[0])
    same=ev(sc,pr,'S',list(reversed(o)))
    assert e['id']==same['id']
    with pytest.raises(RouteError):ev(sc,pr,'S',[o[0],o[0]])


def test_single_small_fragment_not_assigned_to_itself_and_ties_are_stable():
    pr=profile();sc=scope(['S'],pr)
    a=ev(sc,pr,'S',[obj(1)])
    assert val(a,'F')==0 and a['object_diagnostics'][0]['nearest_small_id'] is None
    b=ev(sc,pr,'S',[obj(10,point=[2.,2.,11.25]),obj(7,point=[2.,2.,11.25]),
                      obj(3,point=[2.,2.,11.25])])
    d={r['id']:r for r in b['object_diagnostics']}
    assert d[10]['nearest_small_id']==3 and d[7]['nearest_small_id']==3
    assert d[3]['nearest_small_id']==7 and val(b,'F')==1


@pytest.mark.parametrize('bad',[{'ep':.001},{'ep':None},{'mad':0.},{'observed':False},
                                  {'raw':False},{'authority':None},{'eligible':False}])
def test_invalid_native_contrast_is_not_zero(bad):
    p=photo(**bad);assert p['C'] is None and p['state']=='NOT_AVAILABLE' and p['reason']


def test_native_contrast_denominators_negative_and_boundary():
    pr=profile();sc=scope(['s'],pr)
    photos=[photo(-2),photo(0),photometry(dict(median=1.4826,digital_endpoint_fraction=0),
        dict(state='OBSERVED',median=0.,MAD=1.),eligible_geometry=True,authority='VERIFIED_NATIVE_SOURCE',
        source_sha256=SRC,unit='ADU'),
        photo(2),photo(3),photo(9,ep=.001)]
    es=ev(sc,pr,'s',[obj(i+1,p=p) for i,p in enumerate(photos)])
    assert val(es,'K')==5 and val(es,'coverage_complete')==5/6
    assert val(es,'L')==2/5 and val(es,'C_median')==1.
    assert es['objects'][0]['photometry']['C']==pytest.approx(-2.)
    assert set(es['limits']['contrast_unavailable_reasons'])=={'RAW_OBJECT_DIGITAL_ENDPOINT_OR_UNKNOWN'}
    q=photometry(dict(median=float('nan'),digital_endpoint_fraction=0),
        dict(state='OBSERVED',median=0.,MAD=1.),eligible_geometry=True,authority='VERIFIED_NATIVE_SOURCE',
        source_sha256=SRC,unit='ADU')
    assert q['C'] is None and q['mask_median'] is None
    # A scalar from an arbitrary flag or W cannot substitute for native formula.
    assert photometry(dict(digital_endpoint_fraction=0),dict(state='OBSERVED',median=1,MAD=2),
        eligible_geometry=True,authority='VERIFIED_NATIVE_SOURCE',source_sha256=SRC,archived_contrast=.5,unit='ADU')['C'] is None
    assert photometry(dict(digital_endpoint_fraction=0),dict(state='OBSERVED',median=1),
        eligible_geometry=True,authority='VERIFIED_ARCHIVED_NATIVE_FORMULA',source_sha256=SRC,
        archived_contrast=.5,unit='ADU')['C'] is None


def test_rank_exact_ties_full_roster_and_reopen_order():
    pr=profile();sc=scope([f'{i:02d}' for i in range(20)],pr)
    # Same low occupancy for the first two; ranks (1+2)/(2*20)=.075.
    values=[1,1,*range(2,20)]
    es=[ev(sc,pr,s['scene_id'],[obj(1,n=50,nc=v,z=(3,),point=[1.,1.,8.75])]) for s,v in zip(sc['roster'],values,strict=True)]
    # Every row has one object; distinct occupancy values are integer counts.
    a=build_queue(sc,pr,es)
    assert a['groups'][0]['valid_count']==20
    rows={r['scene_id']:r for r in a['rows']}
    assert rows['00']['rank']['value']==.075
    assert rows['01']['rank']['value']==.075
    assert rows['02']['rank']['value']==.15
    assert 'SPARSE_SUPPORT' in rows['00']['reasons'] and 'SPARSE_SUPPORT' not in rows['02']['reasons']
    random.Random(12).shuffle(es)
    assert a==build_queue(sc,pr,es)
    with pytest.raises(RouteError):build_queue(sc,pr,es[:-1])
    with pytest.raises(RouteError):build_queue(sc,pr,es+[es[0]])
    equal=[ev(sc,pr,s['scene_id'],[obj(1,n=50,nc=1,z=(3,),point=[1.,1.,8.75])]) for s in sc['roster']]
    assert all('SPARSE_SUPPORT' not in r['reasons'] and r['rank']['value']==.525
               for r in build_queue(sc,pr,equal)['rows'])


def test_small_group_invalid_missing_and_candidate_flags():
    pr=profile();sc=scope([str(i) for i in range(20)],pr)
    es=[ev(sc,pr,s['scene_id'],[obj(1,n=10)]) for s in sc['roster'][:-1]]
    last=sc['roster'][-1]
    es.append(unavailable_evidence(sc,pr,scene_id=last['scene_id'],unit_key=last['unit_key'],
                                   state='MISSING_CHANNEL',reason='MASK_NOT_RETURNED'))
    q=build_queue(sc,pr,es,manual=[last['scene_id']])
    assert q['blocked']==[last['scene_id']] and len(q['required'])==19
    assert q['rows'][0]['state']=='MISSING_CHANNEL' and val(q['rows'][0],'N_anchor') is None
    assert q['groups'][0]['valid_count']==19
    assert all(r['rank']['value'] is None for r in q['rows'])


def test_stratification_and_different_generation_do_not_mix():
    pr=profile(grouping='ACQUISITION_STRATIFIED')
    sc=scope([f'{i:02d}' for i in range(40)],pr)
    es=[ev(sc,pr,s['scene_id'],[obj(1,n=50,nc=i+1,z=(3,),point=[1.,1.,8.75])],family='A' if i<20 else 'B')
        for i,s in enumerate(sc['roster'])]
    q=build_queue(sc,pr,es);assert sorted(g['valid_count'] for g in q['groups'])==[20,20]
    sc2=scope([r['scene_id'] for r in sc['roster']],pr,generation='c'*64)
    with pytest.raises(RouteError):build_queue(sc2,pr,es)
    es[0]=ev(sc,pr,'00',[obj(1,n=50,nc=1,z=(3,),point=[1.,1.,8.75])],family=None)
    q=build_queue(sc,pr,es)
    assert next(r for r in q['rows'] if r['scene_id']=='00')['group_reason']=='ACQUISITION_FAMILY_UNREGISTERED'
    assert next(r for r in q['rows'] if r['scene_id']=='01')['rank']['value'] is None


def test_four_candidate_branches_and_boundaries():
    pr=profile();sc=scope([f'{i:02d}' for i in range(20)],pr)
    # Five complete objects, four short-small, one large on only two Z;
    # by volume and spacing exactly 75%/25% are tested separately below.
    frag=[obj(i,point=[1.+i,1.,10.]) for i in range(1,5)]+[obj(5,n=1500)]
    weak=[obj(i,p=photo(-1 if i<=3 else 2)) for i in range(1,6)]
    scarce=[obj(i,n=50) for i in range(1,6)]
    keep=[obj(i,n=1500,z=(2,3,4),point=[float(i),4.,8.75]) for i in range(1,6)]
    # Low occupancy: weak (~100), few (~80), scarce (~250); high
    # occupancy of fragmentation still independently flags it.
    items=[weak,[obj(i) for i in range(1,5)],scarce,frag]+[keep]*16
    q=build_queue(sc,pr,[ev(sc,pr,r['scene_id'],o) for r,o in zip(sc['roster'],items,strict=True)])
    r={x['scene_id']:x for x in q['rows']}
    assert r['01']['features']['N_anchor']['value']==4 and 'FEW_CORE_ANCHORS' in r['01']['reasons']
    assert r['00']['features']['N_anchor']['value']==5 and 'FEW_CORE_ANCHORS' not in r['00']['reasons']
    assert 'WEAK_NATIVE_SIGNAL' in r['00']['reasons']
    assert 'CROWDED_SHORT_SMALL' in r['03']['reasons']
    assert not r['04']['candidate'] and all(x['decision']=='NOT_REVIEWED' for x in q['rows'])
    # Exactly S=.75 and F=.25 with 8 complete, six short-small (2 crowded).
    points=[(1,1),(7,1),(1,12),(12,12),(22,12),(32,12)]
    frag=[obj(i+1,point=[float(x),float(y),10.]) for i,(x,y) in enumerate(points)]
    frag.extend([obj(7,n=1500),obj(8,n=1500)])
    e=ev(sc,pr,'03',frag);assert val(e,'S')==.75 and val(e,'F')==.25
    items[3]=frag
    q2=build_queue(sc,pr,[ev(sc,pr,r['scene_id'],o) for r,o in zip(sc['roster'],items)])
    assert 'CROWDED_SHORT_SMALL' in next(r for r in q2['rows'] if r['scene_id']=='03')['reasons']


def test_candidate_c_fraction_count_and_coverage_boundaries():
    pr=profile();sc=scope([f'{i:02d}' for i in range(20)],pr)
    # 10 complete, exactly 8 measurements, exactly 4 low C.
    def scene(k):
        return [obj(i+1,p=photo(-1 if i<k//2 else 2) if i<k else photo(0,ep=.1))
                for i in range(10)]
    strong=[obj(1,n=2000,z=(2,3,4),point=[1.,2.,8.75])]
    records=[ev(sc,pr,s['scene_id'],scene(8) if i==0 else scene(7) if i==1 else strong)
             for i,s in enumerate(sc['roster'])]
    q=build_queue(sc,pr,records)
    rr={r['scene_id']:r for r in q['rows']}
    assert rr['00']['features']['coverage_complete']['value']==.8
    assert 'WEAK_NATIVE_SIGNAL' in rr['00']['reasons']
    assert rr['01']['branches']['WEAK_NATIVE_SIGNAL']['state']=='NOT_AVAILABLE'
    # Exactly five vs four valid measurements with complete coverage.
    def mk(k):
        return [obj(i+1,p=photo(-1)) for i in range(k)]
    es=[ev(sc,pr,s['scene_id'],mk(5 if i==0 else 4) if i<2 else strong)
        for i,s in enumerate(sc['roster'])]
    r={r['scene_id']:r for r in build_queue(sc,pr,es)['rows']}
    assert 'WEAK_NATIVE_SIGNAL' in r['00']['reasons']
    assert r['01']['branches']['WEAK_NATIVE_SIGNAL']['state']=='NOT_AVAILABLE'


def test_resigning_semantically_changed_evidence_does_not_allow_other_roster():
    pr=profile();sc=scope(['S'],pr);e=ev(sc,pr,'S',[obj(1)])
    x=deepcopy(e);x['features']['N_anchor']['value']=5
    with pytest.raises(RouteError):validate_evidence(sealed(x),sc,pr)
    x=deepcopy(e);x['objects'][0]['observed_complete']=None
    with pytest.raises(RouteError):validate_evidence(sealed(x),sc,pr)
    with pytest.raises(RouteError):validate_evidence(e,scope(['S'],pr,generation='c'*64),pr)


def test_models_comparison_is_separate_and_checks_scope():
    pr=profile();sc=scope(['S'],pr);other=scope(['S'],pr,generation='b'*64,mode='BASE')
    a=build_queue(sc,pr,[ev(sc,pr,'S',[])])
    b=build_queue(other,pr,[ev(other,pr,'S',[])])
    assert compare_queues(a,b)['both']==1
    assert a['rows'][0]['decision']=='NOT_REVIEWED'
    c=build_queue(other,pr,[ev(other,pr,'S',[],g=grid(shape=(199,200)))])
    with pytest.raises(RouteError):compare_queues(a,c)


def test_legacy_measurement_pins_ignore_independent_qc_operators():
    from czi_route.analysis_reuse import measurement_code
    original={'analysis_geometry.py':'a','analysis_native.py':'b'}
    current=dict(original,**{'analysis_anatomical_qc.py':'c','analysis_anatomical_qc_inputs.py':'d'})
    assert measurement_code(original)==measurement_code(current)
    assert measurement_code(original)!=measurement_code(dict(current,**{'analysis_native.py':'changed'}))



def test_committed_bbox_and_completeness_rechecked_against_actual_support():
    g=grid(shape=(20,20));labels=np.zeros((9,20,20),np.uint32);support=np.ones_like(labels,np.uint8)
    labels[3:5,8:10,8:10]=2**32-1
    from czi_route.analysis_geometry import measure
    objects,geometry=measure(labels,support,g,max_mesh_voxels=0)
    for field in ('anchor','complete','count'):
        rows=deepcopy(objects);gg=deepcopy(geometry)
        if field=='anchor':rows[0]['context']['anchor_xyz_um'][0]+=1.
        elif field=='complete':rows[0]['observed_complete']=False
        else:gg['N_anchor']=0
        with pytest.raises(RouteError):lattice_rows(labels,support,g,rows=rows,geometry=gg)
    _,base=lattice_rows(labels,support,g)
    support[0,0,0]=0
    _,partial=lattice_rows(labels,support,g)
    assert base['support_profile']=={'kind':'FULL_RECTANGULAR'}
    assert partial['support_profile']['kind']=='FULL_RECTANGULAR'
    assert partial['support_profile']['context_sha256']


def test_forced_rectangular_anchor_or_unproved_native_range_rejected():
    pr=profile();sc=scope(['S'],pr)
    row=obj(1,anchor=False)
    with pytest.raises(RouteError):ev(sc,pr,'S',[row])
    row=obj(1,z=(3,4),nc=1)
    with pytest.raises(RouteError):ev(sc,pr,'S',[row])
    e=ev(sc,pr,'S',[obj(1)])
    fields=('scene_id','unit_key','source','grid','geometry','objects','bindings',
            'acquisition_family','anatomical_stratum','geometry_authority','raw_authority')
    kw={k:e[k] for k in fields}
    bad=dict(P10=1.,P95=10.,unit='ADU')
    with pytest.raises(RouteError):evidence(sc,pr,**kw,raw_range=bad)
    proof=dict(bad,source_sha256=SRC,authority='VERIFIED_NATIVE_SOURCE')
    assert val(evidence(sc,pr,**kw,raw_range=proof),'RAW_range')==9.


def test_acquired_anchor_roundoff_and_anatomical_strata():
    from czi_route.analysis_anatomical_qc_contracts import lattice_index
    assert lattice_index(.7,.1,.2)==3 # mathematical voxel edge, half-open
    assert lattice_index(.6999999,.1,.2)==2
    with pytest.raises(RouteError):source_address(SRC,{'S':0,'Z':3})
    pr=profile(grouping='ACQUISITION_ANATOMY_STRATIFIED')
    s=scope([f'S{i:02d}' for i in range(40)],pr)
    vals=[ev(s,pr,r['scene_id'],[obj(1,n=50,nc=i+1,z=(3,),point=[1.,1.,8.75])],
             family='A',anatomy='L' if i<20 else 'R') for i,r in enumerate(s['roster'])]
    q=build_queue(s,pr,vals)
    assert len(q['groups'])==2 and all(g['valid_count']==20 for g in q['groups'])
    vals[-1]=ev(s,pr,'S39',[obj(1)],family='A',anatomy=None)
    rows={r['scene_id']:r for r in build_queue(s,pr,vals)['rows']}
    assert rows['S39']['rank']['value'] is None
    assert rows['S39']['group_reason']=='ANATOMICAL_STRATUM_UNREGISTERED'
    assert rows['S28']['rank']['value'] is None # remaining anatomical group 19


def test_historical_fixed_generation_with_unknown_inference_pin_is_not_mixed():
    # Older accepted packet can have exact weights/assembly but no retained
    # inference-profile manifest. The plan requires those exact release pins,
    # and permits within-generation ranks without inventing the missing hash.
    pr=profile();sc=scope([f'S{i:02d}' for i in range(20)],pr)
    r=dict(sc['release'],inference_profile_sha256=None)
    scoped=make_scope(project_id=sc['project_id'],plan_id=sc['plan_id'],generation_id=sc['generation_id'],
        target=pr['target'],roster=sc['roster'],release=r,environment_kind='SYNTHETIC',source_kind='SYNTHETIC_FIXTURE')
    vals=[ev(scoped,pr,row['scene_id'],[obj(1,n=50,nc=i+1,z=(3,),point=[1.,1.,8.75])])
          for i,row in enumerate(scoped['roster'])]
    q=build_queue(scoped,pr,vals)
    assert q['groups'][0]['group']['inference_profile_state']=='NOT_REGISTERED_IN_FROZEN_RELEASE'
    assert q['groups'][0]['valid_count']==20
    assert all(row['rank']['value'] is not None for row in q['rows'])
    with pytest.raises(RouteError):build_queue(sc,pr,vals)
