import copy
from itertools import product
import unittest
from unittest.mock import patch

from czi_route import article_qc_math as M, article_qc_views as V
from czi_route.analysis_contracts import SCHEMAS, sealed
from czi_route.article_qc_cohort import replace_cohort
from czi_route.article_photometry import Reader
from czi_route.core import RouteError, TARGETS, identity


def obj(i, donor=0, flags=None, z=(1,2,3), j=6.,v=2.,core=True):
    return dict(id=i,key=str(i),z=z,rules=dict(zip(M.RULES,flags or ('FALSE',)*4)),
                at_anchor={TARGETS[1]:donor},core=core,complete=True,digital_endpoint_fraction=0,
                background={'state':'OBSERVED','median':2},q_raw=3.,q_net=1.,core_raw=dict(J_raw=j,V_um3=v))


def field():
    a,b=TARGETS[:2]
    objects=[obj(1,8),obj(2,12,('TRUE','FALSE','UNKNOWN','UNKNOWN')),obj(3,12,('FALSE','FALSE','FALSE','UNKNOWN'))]
    donor=[obj(8,0,('TRUE','FALSE','FALSE','FALSE'),core=False),obj(12)]
    support={'D|DONOR_UNION':dict(ids=[1,2,3],V=15.),'D|HISTORICAL_RESIDUAL':dict(ids=[1,2,3],V=30.),
             'D|GEOMETRY':dict(ids=[1,2,3],V=45.)}
    return dict(animal='mouse',scene='s',source='apply',channels={
        a:dict(objects=objects,domains=support,donor_volumes={'D':{'8':5.,'12':10.}},
               window=dict(J_raw=90.,V_um3=45.),acquisition={'fingerprint':'mode'}),
        b:dict(objects=donor)})


class ObjectQuality(unittest.TestCase):
    def test_all_ternary_patterns_and_individual_causes(self):
        for states in product(('TRUE','FALSE','UNKNOWN'),repeat=4):
            z={'TRUE':[1,1,3],'FALSE':[1,2,3],'UNKNOWN':None}[states[1]]
            mask=M.bits(obj(1,flags=states,z=z))
            self.assertEqual(mask[1],sum(2**j for j,x in enumerate(states) if x!='UNKNOWN'))
            self.assertEqual(mask[0],sum(2**j for j,x in enumerate(states) if x=='TRUE'))
            self.assertEqual(M.keep(mask,'UNION_4'),'TRUE' not in states)
            self.assertEqual(M.keep(mask,'COMPLETE_DIAGNOSTICS'),states==('FALSE',)*4)
            for j,rule in enumerate(M.RULES):
                self.assertEqual(M.keep(mask,rule),states[j]!='TRUE')
        o=obj(9,z=[1,1,3])
        self.assertEqual([M.keep(M.bits(o,z),'UNION_4') for z in [2,3,4]],[True,False,False])
        o=obj(4,flags=('FALSE','FALSE','FALSE','UNKNOWN'))
        self.assertTrue(M.keep(M.bits(o),'UNION_4'))
        o['direct_margin']={'state':'TRUE'}
        self.assertFalse(M.keep(M.bits(o,3,'DIRECT'),'UNION_4'))
        self.assertTrue(M.keep(M.bits(o),'UNION_4'))

    def test_factorial_residual_disjoint_donor_volumes_and_paired_fields(self):
        f=field()
        def get(target,donor):
            return M.measure(f,TARGETS[0],'D','DONOR_UNION',target,donor)
        all_ids=get('ALL','ALL')
        target=get('UNION_4','ALL')
        donor=get('ALL','UNION_4')
        both=get('UNION_4','UNION_4')
        self.assertEqual([(s['after'],s['V']) for s in [all_ids,target,donor,both]],
                         [([1,2,3],15.),([1,3],15.),([2,3],10.),([3],10.)])
        self.assertEqual(M.measure(f,TARGETS[0],'D','HISTORICAL_RESIDUAL','UNION_4','UNION_4')['V'],35.)
        bad=copy.deepcopy(f)
        bad['channels'][TARGETS[0]]['donor_volumes']={}
        stats=M.compare([f,bad],TARGETS[0],'D','DONOR_UNION','UNION_4','UNION_4')
        self.assertEqual((stats['measured'],stats['expected']),(1,2))
        self.assertEqual(stats['delta'],[-2,-5.,-1e8])
        self.assertEqual((stats['unknown'],stats['unknown_any']),(1,2))
        self.assertEqual(sum(stats['combinations'].values()),3)
        self.assertIn('DONOR_ID_VOLUMES_MISSING',stats['reasons'])

    def test_valid_zero_unknown_and_digital_limit(self):
        c=field()['channels'][TARGETS[0]]
        c['window']={'J_raw':0.,'V_um3':45.}
        c['objects']=[obj(1,j=0.,v=5.)]
        p=M.photons(c)
        self.assertEqual((p['q_window'],p['q_mask'],p['mask_contribution']),(0.,0.,0.))
        self.assertIsNone(M.photons(c,set())['q_mask'])
        self.assertEqual(M.photons(c,set())['mask_contribution'],0.)
        c['raw_state']='MISSING'
        self.assertIsNone(M.photons(c,set())['J_mask'])
        self.assertIsNone(M.photons(c,set())['q_window'])
        self.assertIsNone(M.photons(dict(window={},objects=[]),set())['J_mask'])
        f=field()
        r=M.measure(f,TARGETS[0],'D','TISSUE')
        self.assertIsNone(r['after'])
        f['channels'][TARGETS[0]]['domains']['D|TISSUE']={'ids':[],'V':0.}
        stats=M.compare([f],TARGETS[0],'D','TISSUE')
        self.assertEqual(stats['after'],[0,0.,None])
        f['channels'][TARGETS[0]]['objects'][0]['digital_endpoint_fraction']=.01
        self.assertFalse(M.eligible(f['channels'][TARGETS[0]]['objects'][0]))

    def test_rank_thresholds_ties_independent_sources_and_no_imputation(self):
        self.assertEqual(M.split_sources(['c','e','d','c','a','b'],['d']),['a','b'])
        samples=[(str(i%3),i//2) for i in range(50)]
        good=M.rank_reference(samples)
        self.assertTrue(good['qualified'])
        self.assertEqual([M.percentile(x,good) for x in [-1,0,24,25]],[0.,2.,98.,100.])
        for bad in [samples[:49],[('a' if i%2 else 'b',v) for i,(_,v) in enumerate(samples)]]:
            self.assertIsNone(M.percentile(2,M.rank_reference(bad)))
        self.assertEqual(M.percentile(5,good),M.percentile(25,M.rank_reference([(s,3*v+10) for s,v in samples])))
        f=field()
        o=f['channels'][TARGETS[0]]['objects'][0]
        reader=type('Reference',(),{'references':{('mouse',TARGETS[0],'mode'):dict(good,fit=['train'])},
                 'result':{'excluded_check_czi':['apply']}})()
        self.assertEqual(V.rank_value(reader,f,TARGETS[0],o)[1],'APPLY')
        f['source']='train'
        self.assertEqual(V.rank_value(reader,f,TARGETS[0],o)[1],'FIT')
        self.assertEqual(V.rank_value(reader,f,TARGETS[0],dict(o,complete=False))[1],'FIT_SOURCE_ONLY')
        for endpoint in (1.,None):
            self.assertIsNone(V.rank_value(reader,f,TARGETS[0],dict(o,digital_endpoint_fraction=endpoint))[0])
        self.assertIsNone(V.rank_value(reader,f,TARGETS[0],dict(o,background={'state':'UNSUPPORTED'}))[0])
        reader.result['excluded_check_czi']=None
        self.assertIsNone(V.rank_value(reader,f,TARGETS[0],o)[0])

    def test_operator_revision_changes_all_channels_and_reuses_photons(self):
        scenes=['s','x']
        group=dict(all=scenes,selected=scenes,cohort_id='old',evidence={'plan_id':'plan'})
        groups={'mouse':group}
        rows=[dict(scene_id=s,decision=d,included=d=='INCLUDE',reason='visible',reviewed=True,evidence_id=s) for
              s,d in zip(scenes,['INCLUDE','EXCLUDE'])]
        basis=dict(plan_id='plan',actor='operator',confirmed_at='stamp',roster_sha256=identity(scenes),
                   evidence_sha256=identity(scenes),valid_empty=False)
        v=sealed(dict(schema=SCHEMAS['cohort'],kind='QC_SELECTED',plan_id='plan',supersedes='old',
                      decision_scope='TH_SCENE_SET_APPLIED_TO_ALL_CHANNELS',priority_target='488_soma',
                      review_kind='OPERATOR_SCENE_REVIEW',owner_acceptance=True,scene_review=basis,scene_rows=rows,
                      included_scenes=['s']))
        for change in [dict(supersedes='stale'),dict(owner_acceptance=False),dict(plan_id='foreign'),
                       dict(included_scenes=scenes),dict(scene_rows=[rows[0],rows[0]])]:
            with self.assertRaises(RouteError):
                replace_cohort(groups,'mouse',sealed(dict(v,**change)))
        fake=object.__new__(Reader)
        fake.result={'cohorts':replace_cohort(groups,'mouse',v)}
        unconfirmed={'mouse':dict(group,plan_id='plan',selected=None,evidence={})}
        self.assertEqual(replace_cohort(unconfirmed,'mouse',v)['mouse']['selected'],['s'])
        fields=[dict(field(),scene=x) for x in scenes]
        fake.project=lambda _:fields
        with patch('czi_route.article_qc_math.photons',side_effect=AssertionError):
            self.assertEqual(fake.fields('mouse','QC'),fields[:1])
            self.assertEqual(fake.fields('mouse','ALL'),fields)
        self.assertEqual(group['selected'],scenes)
        self.assertIs(fake.fields('mouse','QC')[0]['channels'],fields[0]['channels'])


def test_registered_affine_receipt_requires_same_project_field_channel_and_core(tmp_path):
    from czi_route import experiment_fluorometry_registry as C, experiment_fluorometry as F
    from czi_route import experiment_fluorometry_protocol as P, experiment_raw_inventory as I
    from czi_route.article_photometry import calibration_reports
    from fluorometry_fixtures import fixture, protocols, T
    exp,inv,projects,images=fixture(tmp_path)
    direct,plan=protocols(inv,T)
    I.publish(exp,inv,expected=C.context(exp)[1])
    for doc in (direct,plan):
        C.publish(exp,doc,expected=C.context(exp)[1])
    reader=lambda row,z:images[row['id']]
    bridge=F.select_repeat(inv,plan,direct,reader)
    C.publish(exp,bridge,expected=C.context(exp)[1],computed=True)
    q=P.question(inv,T,'SYNTHETIC',scale='AFFINE',eligible_depth_um=1.,range_adu=[0,200])
    report=C.run(exp,q,fixture=reader,recompute=True)
    state,_=C.context(exp)
    source={'projects':{pid:{'project_id':pid} for pid in projects}}
    groups={p:{'environment':'SYNTHETIC'} for p in projects}
    units={}
    for r in inv['rows']:
        if r['target']==T and r['native']:
            native=r['native']
            units[r['project_id'],r['scene_id'],T]=dict(animal=r['project_id'],source_sha=native['sha256'],
                selector=native['selectors'],capture={'channel_map':{T:native['channel_index']}},
                grid={'core_source_z':r['core_z']})
    accepted,profiles=calibration_reports(exp,state,source,units,groups)
    mapped=[r for r in accepted if r['evidence']=='VERIFIED_REPEAT_TRANSFER' and r['value'] is not None]
    assert mapped and {v['report'] for v in mapped}=={report['id']}
    fit=profiles[mapped[0]['profile']]['fit']
    assert abs(fit['a']-2.)<1e-6 and abs(fit['b']-3.)<1e-6
    assert profiles[mapped[0]['profile']]['limits_adu']=={k:plan[k] for k in ('maximum_abs_bias_adu','maximum_p95_residual_adu')}
    assert any(c['kind']=='CHECK' and c['metrics']['p95']>=0 for c in fit['checks'])
    for u in units.values():
        u['grid']['core_source_z']=[998]
    assert calibration_reports(exp,state,source,units,groups)==([],{})


def test_digest_validates_the_same_compressed_bytes_that_are_read(tmp_path):
    import gzip
    import hashlib
    import pytest
    from czi_route.article_qc_sources import field_document
    path=tmp_path/'field.gz'
    path.write_bytes(gzip.compress(b'{"native":0}'))
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    assert field_document(path,digest)=={'native':0}
    path.write_bytes(gzip.compress(b'{"native":2}'))
    with pytest.raises(RouteError):
        field_document(path,digest)


def test_native_shard_evidence_preserves_recovery_and_detects_foreign_input(tmp_path):
    import hashlib
    import json
    from zipfile import ZipFile
    import pytest
    from czi_route.article_qc_native import archive_rows, enrich

    address=('animal','s','488_soma')
    background={'state':'OBSERVED','median':0.,'inner_um':1.,'outer_um':3.,'usable_um3':7.}
    raw=dict(source_identity='native',background=background,context={'q_raw_J_over_V':2.})
    row=dict(scene_id='s',target='488_soma',id=5,object_key='same',snapshot_id='basis',source_unit_key='unit',
             fluorescence=raw)
    data=json.dumps(row).encode()+b'\n'
    digest=hashlib.sha256(data).hexdigest()
    prefix='datasets/numeric/'
    folder=tmp_path/prefix
    folder.mkdir(parents=True)
    name='objects-1.jsonl'
    table=dict(file=name,bytes=len(data),rows=1,sha256=digest)
    snapshot=json.dumps(dict(id='numeric',snapshot_id='basis',tables={'OBJECTS':{'shards':[table]}})).encode()
    (folder/'snapshot.json').write_bytes(snapshot)
    src=dict(projects={'animal':dict(numeric_id='numeric',project_id='p',id='r')},
             files={prefix+'snapshot.json':{'file':prefix+'snapshot.json','sha256':hashlib.sha256(snapshot).hexdigest()}})
    args=(tmp_path,tmp_path,src,{}, {address:dict(unit='unit',source_sha='native')},lambda:None)
    def put(payload):
        with ZipFile(folder/'objects.zip','w') as book:
            book.writestr('tables/'+name,payload)
    assert archive_rows(*args)==({},{})
    put(data)
    records,pins=archive_rows(*args)
    assert pins=={prefix+'tables/'+name:digest}
    evidence=records[(*address,5)]
    obj=dict(key='same',q_raw=2.,background={'state':'OBSERVED','median':0.})
    enrich(obj,evidence)
    assert obj['background']==dict(background,reason=None)
    recovered={'state':'OBSERVED','median':37.,'inner_um':4.}
    obj['background']=recovered.copy()
    enrich(obj,dict(evidence,background={'state':'UNSUPPORTED','reason':'MASK_MISSING'}))
    assert obj['background']==recovered
    with pytest.raises(RouteError):
        enrich(obj,evidence)
    with pytest.raises(RouteError):
        archive_rows(*args[:4],{address:dict(unit='other',source_sha='native')},args[-1])
    put(data.replace(b'same',b'fake'))
    with pytest.raises(RouteError):
        archive_rows(*args)


def test_english_object_details_chart_and_paired_table_keep_their_translations(monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace
    import sys
    import pytest
    if not sys.platform.startswith('linux'):
        pytest.skip('Ubuntu GUI')
    monkeypatch.setenv('QT_QPA_PLATFORM','offscreen')
    from PySide6.QtCore import QTranslator
    from PySide6.QtWidgets import QApplication
    from czi_route import article_photometry_ui as U
    from czi_route.experiment_qt import table
    from czi_route.qt_text import QPlainTextEdit
    from czi_route.ui_language import application_language
    from czi_route.ui_text import ui
    app=QApplication.instance() or QApplication([])
    application_language()
    translator=QTranslator()
    assert translator.load(str(Path(U.__file__).parent/'translations/compass_en.qm'))
    assert app.installTranslator(translator)
    try:
        o=dict(obj(7),contrast=0.)
        view=SimpleNamespace(objects=SimpleNamespace(currentRow=lambda:0),details=QPlainTextEdit(),update_object_controls=lambda r:None,
                             object_rows=[dict(object=o,flags=(0,15),rank=25.,rank_status='APPLY')])
        U.PhotometryDialog.show_object(view)
        caption=view.details.toPlainText()
        assert 'Background' in caption and 'Applied to an independent CZI' in caption and 'Фон' not in caption
        chart=U.ChangeChart()
        chart.show_values([(ui('Без очистки'),{'delta':[0]})],0,'')
        assert 'Без очистки' not in chart.toolTip() and U.display(chart.values[0][0]) in chart.toolTip()
        grid=table([ui('Состав')])
        U.fill(grid,[(ui('Все поля'),)])
        assert grid.item(0,0).text()==U.display(ui('Все поля'))!='Все поля'
    finally:
        app.removeTranslator(translator)


def test_missing_historical_offer_does_not_block_the_manager_or_hide_corruption(tmp_path):
    import pytest
    from czi_route import experiment_comparison as comparison, project_analysis_handoff as handoff
    from czi_route.project_analysis_index import capabilities,stamps
    offer=sealed(dict(schema=handoff.SCHEMA,generation='gen',coverage=dict(expected_scenes=12)))
    ref=comparison.store(tmp_path,'analysis-offers',offer)
    state={'analysis_offers':{'p':[ref]}}
    path=comparison.root_path(tmp_path)/ref['file']
    data=path.read_bytes()
    present=stamps(state,tmp_path)
    path.unlink()
    cap=capabilities(tmp_path,'p',state)['NUMERIC']
    assert cap['state']=='WAIT_INPUT' and cap['verified'] is None and cap['evidence'][0]['id']==ref['id']
    assert present!=stamps(state,tmp_path)
    path.write_bytes(data)
    assert capabilities(tmp_path,'p',state)['NUMERIC']['expected']==12
    path.write_bytes(b'{}')
    with pytest.raises(RouteError):
        capabilities(tmp_path,'p',state)


def test_factorial_uses_one_roster_and_preserves_independent_diagnostic_coverage():
    target=TARGETS[0]
    full=field()
    partial=copy.deepcopy(full)
    partial['scene']='partial'
    partial['channels'][target]['donor_volumes']={}
    reader=object.__new__(Reader)
    reader.result={'cohorts':{'mouse':{'all':['s','partial'],'selected':['s','partial']}}}
    reader.project=lambda _: [full,partial]
    params=(target,'D','DONOR_UNION','UNION_4','UNION_4',3,'ARCHIVED')
    runs=V.factorial(reader,'mouse','ALL',*params)
    assert len(runs)==4
    for _,_,r in runs:
        assert r['fields']==['s'] and (r['measured'],r['expected'])==(1,2)
        assert r['before']==[3,15.,2e8] and r['reasons']=={'DONOR_ID_VOLUMES_MISSING':1}
    assert [r['after'][:2] for _,_,r in runs]==[[3,15.],[2,15.],[2,10.],[1,10.]]
    pop=V.summary(reader,'mouse',*params)['ALL']
    diag=pop['diagnostics']
    assert (diag['fields'],diag['anchors'],sum(diag['combinations'].values()))==(2,6,6)
    assert diag['rules'][M.RULES[0]]==(2,4,0)
    assert diag['rules'][M.RULES[3]]==(0,2,4)
    assert all(sum(values)==6 for values in diag['rules'].values())
    assert diag['examples'][M.RULES[0]]['TRUE']==('partial',2)
    assert 'UNKNOWN' not in diag['examples'][M.RULES[1]]
    reader.project=lambda _: [partial,full]
    assert V.summary(reader,'mouse',*params)['ALL']['diagnostics']['examples']==diag['examples']
    reader.result['cohorts']['mouse']['selected']=None
    assert V.summary(reader,'mouse',*params)['QC']['status']=='WAIT_QC_REVIEW'
    reader.result['cohorts']['mouse']['selected']=[]
    assert V.summary(reader,'mouse',*params)['QC']['status']=='CONFIRMED_EMPTY'
    full['channels'][target]['objects'][1]['at_anchor']=None
    assert M.measure(full,*params)['after']==[3]
    assert M.measure(full,target,'D','DONOR_UNION','ALL','UNION_4')['reason']=='DONOR_ANCHOR_UNKNOWN'


def test_filtered_union_keeps_volume_when_a_surviving_target_has_no_valid_donor_id():
    target,donor=TARGETS[:2]
    f=field()
    obj=f['channels'][target]['objects'][0]
    for label,reason in [(None,'DONOR_ANCHOR_UNKNOWN'),(0,'DONOR_ANCHOR_CONFLICT'),
                         (True,'DONOR_ANCHOR_CONFLICT'),(8.,'DONOR_ANCHOR_CONFLICT'),
                         (401,'DONOR_ANCHOR_CONFLICT'),(-1,'DONOR_ANCHOR_CONFLICT')]:
        obj['at_anchor'][donor]=label
        row=M.measure(f,target,'D','DONOR_UNION','ALL','UNION_4')
        assert (row['before'],row['after'],row['V'],row['reason'])==([1,2,3],None,10.,reason)
    obj['at_anchor'][donor]=8
    obj['donor_evidence']='OUTSIDE_SHARED_SUPPORT'
    assert M.measure(f,target,'D','DONOR_UNION','ALL','UNION_4')['reason']=='DONOR_ANCHOR_UNKNOWN'
    assert M.measure(f,target,'D','HISTORICAL_RESIDUAL','ALL','UNION_4')['after']==[1,2,3]
    reader=object.__new__(Reader)
    reader.references={}
    reader.result={'excluded_check_czi':[]}
    details=V.object_evidence(reader,f,target,'D','DONOR_UNION','UNION_4','UNION_4',3,'ARCHIVED')
    assert [r['after'] for r in details]==[None,False,True]
    assert [r['donor']['state'] for r in details]==['UNKNOWN','DONOR','DONOR']


def test_donor_labels_resolve_on_joint_acquired_planes_only():
    import numpy as np
    import pytest
    from czi_route.article_qc_sources import verify_donor_anchors
    donor=TARGETS[1]
    grid=dict(origin_xyz_um=[1.,2.,0.],spacing_zyx_um=[2.,1.,.5],shape_yx=[2,4],
              core_source_z=[1,3],context_source_z=[1,3])
    masks=np.zeros((2,2,4),dtype=np.uint32)
    masks[1,0,2]=812
    shared=np.ones_like(masks,dtype=bool)
    shared[0,0,0]=False
    points=[[2.,2.,6.],[2.,2.,6.],[2.,2.,2.],[1.,2.,2.],[2.,2.,4.]]
    objects=[dict(id=i+1,core=True,point=p,at_anchor={donor:v}) for i,(p,v) in enumerate(zip(points,[812,None,0,None,None]))]
    verify_donor_anchors(objects,donor,{812},grid,(masks,shared),'field')
    assert [o['donor_evidence'] for o in objects]==['REGISTERED_MASK','RECOVERED_FROM_MASK','REGISTERED_MASK',
                                                   'OUTSIDE_SHARED_SUPPORT','OUTSIDE_SHARED_SUPPORT']
    assert objects[1]['at_anchor'][donor]==812
    assert objects[3]['at_anchor'][donor] is None
    assert V.donor_link(objects[2],donor,{812:False},False)['state']=='BACKGROUND'
    assert V.donor_link(objects[2],donor,{812:False},True)['state']=='CONFLICT'
    assert V.donor_link(objects[0],donor,{812:False},True)['kept'] is False
    objects[0]['at_anchor'][donor]=0
    with pytest.raises(RouteError) as error:
        verify_donor_anchors(objects,donor,{812},grid,(masks,shared),'field')
    assert error.value.code=='ARTICLE_DONOR_ANCHOR_BINDING'
    objects[0]['at_anchor'][donor]=812
    with pytest.raises(RouteError) as error:
        verify_donor_anchors(objects,donor,{5},grid,(masks,shared),'field')
    assert error.value.code=='ARTICLE_DONOR_ANCHOR_BINDING'


def test_rule_and_combination_addresses_cover_only_the_selected_domain_in_all_fields():
    target=TARGETS[0]
    first,second=field(),field()
    first['scene'],second['scene']='A','B'
    second['channels'][target]['domains']['D|DONOR_UNION']['ids']=[2,3]
    second['channels'][target]['donor_volumes']={}
    diag=M.compare([second,first],target,'D','DONOR_UNION','ALL','UNION_4')['diagnostics']
    for j,rule in enumerate(M.RULES):
        for state,count in zip(('TRUE','FALSE','UNKNOWN'),diag['rules'][rule]):
            selected=V.diagnostic_addresses(diag,(rule,state))
            assert len(selected)==count and selected==sorted(set(selected))
            assert ('B',1) not in selected
            if selected:
                assert selected[0]==diag['examples'][rule][state]
    assert V.diagnostic_addresses(diag,(M.RULES[3],'UNKNOWN'))==[('A',2),('A',3),('B',2),('B',3)]
    assert V.diagnostic_addresses(diag,(0,7))==[('A',3),('B',3)]
    assert sum(len(V.diagnostic_addresses(diag,pattern)) for pattern in diag['combinations'])==5


def test_modes_pool_each_photometric_estimand_on_its_observed_fields():
    target=TARGETS[0]
    mixed,window,mask,unknown=[field() for _ in range(4)]
    window['channels'][target].update(window=dict(J_raw=900.,V_um3=90.))
    window['channels'][target]['objects'][0]['core_raw']={'J_raw':None,'V_um3':2.}
    mask['channels'][target]['window']={'V_um3':100.}
    unknown['channels'][target]['acquisition']=None
    r=object.__new__(Reader)
    r.fields=lambda *_:[mixed,window,mask,unknown]
    r.references={}
    values={p['mode']:p for p in V.by_mode(r,'mouse','ALL',target,'ALL',3,'ARCHIVED')}
    a=values['mode']
    assert (a['window_fields'],a['mask_fields'],a['contribution_fields'],a['expected'])==(2,2,2,3)
    assert a['q_window']==990./135 and a['q_mask']==36./12 and a['contribution']==36./145
    assert a['measured']==1
    assert all(values[None][k] is None for k in ('q_window','q_mask','contribution'))
    assert values[None]['window_fields']==1
    assert M.photons(window['channels'][target])['measured']==2
    broken=mixed['channels'][target]
    broken['objects'][0]['core_raw']={'J_raw':12.,'V_um3':0.}
    assert M.photons(broken)['J_mask'] is None
    broken['window']['V_um3']=float('nan')
    assert M.photons(broken)['V_window'] is None
    empty=M.photons(dict(window={'J_raw':0.,'V_um3':0.},objects=[]))
    assert empty['V_window']==empty['J_window']==empty['J_mask']==0
    assert empty['q_window'] is None and empty['mask_contribution'] is None


def test_direct_margin_requires_a_matching_complete_object_and_finite_signed_measurement(tmp_path):
    import csv
    import gzip
    import json
    from czi_route import article_qc_sources as sources
    from czi_route.core import file_hash
    folder=tmp_path/'margin-sensitivity'
    folder.mkdir()
    data=folder/'objects.csv.gz'
    source={'files':{'article-tables/field-domains.csv.gz':{'sha256':'domain'}}}
    def read(raw, state, complete='True'):
        row=dict(animal='a',scene='s',target='t',key='object',mask_id=1,archived_LOW_MARGIN='UNKNOWN',
                 logit_minus_threshold_median=raw,direct_LOW_MARGIN=state,complete=complete,origin='original')
        with gzip.open(data,'wt',newline='') as out:
            writer=csv.DictWriter(out,fieldnames=row.keys())
            writer.writeheader()
            writer.writerow(row)
        receipt=dict(state='COMPLETE',operator='2ad1b4bf7cb690d3c9d509d5e1546dd469757567a59b68c63fdd829ad7b30b45',
                     input_domains='domain',files={'objects.csv.gz':file_hash(data)},definition='signed',
                     canonical_p16_train_readback='profile')
        (folder/'receipt.json').write_text(json.dumps(receipt))
        return sources.margins(tmp_path,source)[0]['a','s','t'][1]
    assert read('-0.125','TRUE')['value']==-.125
    assert read('0','FALSE')['value']==0
    assert read('','UNKNOWN','False')['value'] is None
    for value,state,complete in [('-1','FALSE','True'),('nan','FALSE','True'),('','TRUE','True'),('-1','TRUE','False'),
                                 ('0','TRUE','True'),('x','UNKNOWN','True')]:
        with unittest.TestCase().assertRaises(RouteError):
            read(value,state,complete)


def test_native_field_rejects_interpolated_source_planes():
    from czi_route.article_qc_sources import normalize
    t=TARGETS[0]
    geo=dict(animal='a',scene='s',source='sha',project='p',selectors={},grid={},units={t:'u'},rows=[],mask_targets=[])
    for flag in ('raw_interpolated','source_Z_interpolated'):
        raw={'source_identity':'sha',flag:True}
        record=dict(schema='compass.article-local-field/1',animal='a',scene='s',source_sha256='sha',
                    selectors={},grid={},channels={t:{'unit':'u','raw':raw}})
        try:
            normalize(record,geo,{}, {})
        except RouteError as exc:
            assert exc.code=='ARTICLE_PHOTOMETRY_BINDING'
        else:
            raise AssertionError('Interpolated RAW treated as acquired')


def test_selected_source_link_explains_how_to_open_the_physical_folder(tmp_path,monkeypatch):
    import pytest
    import sys
    from types import SimpleNamespace
    if not sys.platform.startswith('linux'):
        pytest.skip('Ubuntu GUI')
    from czi_route import article_photometry_ui as U
    source=tmp_path/'input'
    source.mkdir()
    link=tmp_path/'shortcut'
    link.symlink_to(source,target_is_directory=True)
    notes=[]
    view=SimpleNamespace(directory=None,notice=SimpleNamespace(setText=notes.append),set_busy=lambda _:None)
    for selection in (source,link):
        monkeypatch.setattr(U.QFileDialog,'getExistingDirectory',lambda *_:str(selection))
        U.PhotometryDialog.choose(view)
    assert view.directory is None and 'ссылка' in str(notes[-1])


def test_cancelled_projection_and_empty_object_lists_preserve_the_displayed_scope(tmp_path,monkeypatch):
    import sys
    import pytest
    from types import SimpleNamespace
    if not sys.platform.startswith('linux'):
        pytest.skip('Ubuntu GUI')
    monkeypatch.setenv('QT_QPA_PLATFORM','offscreen')
    from PySide6.QtWidgets import QApplication
    from czi_route import article_photometry_ui as U
    app=QApplication.instance() or QApplication([])
    owner=SimpleNamespace(state={})
    view=U.PhotometryDialog(tmp_path,{'id':'geometry'},owner,None)
    reader=SimpleNamespace(result={'id':'published','cohorts':{'A':{},'B':{}}})
    owner.state[U.P.SLOT]={'published':{'geometry':'geometry','id':'published'}}
    view.animal.addItem('B','B')
    view.displayed=(reader,tuple(c.currentData() for c in view.controls))
    view.target.setCurrentIndex(2)
    view.animal.clear()
    view.restore_displayed()
    assert view.reader is reader and view.target.currentData()==TARGETS[0]
    assert view.animal.currentData()=='B' and view.history.currentData()['id']=='published'
    view.params=(TARGETS[0],'D','GEOMETRY','UNION_4','ALL',3,'ARCHIVED')
    for n,expected in ((0,'нет исходных ID'),(1,'0 объектов')):
        view.diagnostics={'addresses':{},'fields':n}
        view.open_matches((M.RULES[0],'UNKNOWN'))
        assert expected in view.match_label.text() and view.objects.rowCount()==0
        assert not view.back_match.isEnabled() and not view.next_match.isEnabled()
        view.show_scene()
        assert view.match_key is None and view.match_bar.isHidden()
    view.close()
    assert app is not None


def test_mask_viewer_returns_to_sampled_voxel_on_the_original_acquired_z(monkeypatch):
    import sys
    import numpy as np
    import pytest
    if not sys.platform.startswith('linux'):
        pytest.skip('Ubuntu GUI')
    monkeypatch.setenv('QT_QPA_PLATFORM','offscreen')
    from PySide6.QtWidgets import QApplication,QPushButton
    from czi_route.article_domain_mask_ui import MaskDialog
    app=QApplication.instance() or QApplication([])
    grid=dict(origin_xyz_um=[0.,0.,0.],spacing_zyx_um=[2.,1.,1.],shape_yx=[4,4],
              core_source_z=[2,4],context_source_z=[2,4])
    labels=np.zeros((2,4,4),dtype=np.uint32)
    labels[1,2,1]=921
    view=MaskDialog((labels,grid),{'objects':{}},TARGETS[1],921,None,initial_point=[1.5,2.5,8.5])
    view.z.setValue(2)
    view.choose('XY',0,0)
    assert view.selected is None and (view.x.value(),view.y.value(),view.z.value())==(0,0,2)
    view.findChild(QPushButton,'restoreMaskAnchor').click()
    assert (view.selected,view.x.value(),view.y.value(),view.z.value())==(921,1,2,4)
    assert all(canvas.camera==tuple(v+.5 for v in canvas.crosshair) for canvas in view.sets.values())
    view.close()
    assert app is not None


def test_recovered_rectangle_for_donor_weights_requires_the_registered_field_and_grid():
    from czi_route.article_domain_sources import verified_rectangle
    g=dict(context_source_z=[9,10],origin_xyz_um=[0,0,0],shape_yx=[2,3],spacing_zyx_um=[2.,1.,1.])
    u=dict(scene='s',grid=g,authority='EXACT_SHA_RECOVERED_NATIVE_RECTANGLE',support=None)
    native=dict(registration='VERIFIED_SAME_SOURCE_SCENE_AXES',scene={'id':'s','shape_yx':[4,6]},
                origin_xyz_um=[0,0,0],source_z=[9,10],spacing_zyx_um=[2.,.5,.5])
    assert verified_rectangle(u,native)
    assert not verified_rectangle(dict(u,support={'sha256':'expected map'}),native)
    assert not verified_rectangle(dict(u,authority='UNKNOWN'),native)
    assert not verified_rectangle(u,None)
    assert not verified_rectangle(u,dict(native,source_z=[10]))
    assert not verified_rectangle(u,dict(native,scene={'id':'foreign','shape_yx':[4,6]}))
    assert not verified_rectangle(u,dict(native,origin_xyz_um=[0,0,.01]))
    for key in ('origin_xyz_um','source_z','spacing_zyx_um','scene'):
        assert not verified_rectangle(u,{k:v for k,v in native.items() if k!=key})
    assert not verified_rectangle(u,dict(native,origin_xyz_um=['unknown',0,0]))
