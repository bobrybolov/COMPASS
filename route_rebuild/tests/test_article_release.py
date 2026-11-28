import io
from types import SimpleNamespace

import pytest

from czi_route import article_release_measurements as M, article_release_render as R
from czi_route.article_domain_math import Exposure, row
from czi_route.article_release_panels import Rows
from czi_route.article_release_sources import copy_checked
from czi_route.core import RouteError


def test_measured_and_modelled_exposures_use_paired_fields():
    def field(name, n, volume, depth):
        return dict(scene=name,source='czi',rows=[row('488_soma','D','GEOMETRY',n,volume,n,depth,source='test')])
    inputs=[field('a',2,10,20),field('b',1,30,10)]
    ex=Exposure()
    for f in inputs:
        ex.add(f)
    geo=SimpleNamespace(projects={'mouse':ex.finish(2)},field=lambda a,k:{f['scene']:f for f in inputs}[k])
    rd=SimpleNamespace(result={'cohorts':{'mouse':{'all':['a','b'],'selected':['b']}}})
    out=Rows()
    M.field_panels(out,geo,rd,lambda:None)
    density={r['cohort']:r for r in out.families['density']}
    assert density['ALL']['value']==75_000_000
    assert density['QC']['numerator']==1
    depth={(r['cohort'],r['metric']):r for r in out.families['depth']}
    assert depth['ALL','N40']['value']==8
    assert depth['ALL','N40']['denominator']==140
    assert depth['ALL','N']['value']==3
    rd.result['cohorts']['mouse']['selected']=None
    out=Rows()
    M.field_panels(out,geo,rd,lambda:None)
    missing=next(r for r in out.families['density'] if r['cohort']=='QC')
    assert missing['value'] is None and missing['status']=='WAIT_QC_REVIEW'


@pytest.mark.parametrize('ref,state,status,ratio',[(1,'COMMON_OPERATOR',None,3),(0,'COMMON_OPERATOR','ZERO_REFERENCE',None),
        (1,'WAIT_COMMON_BASE_W_G0_P10','WAIT_COMMON_BASE_W_G0_P10',None)])
def test_named_contrast_and_zero_reference(ref,state,status,ratio):
    common={'t':{'state':state,'operator':'id'}}
    pool={(a,'ALL','t','D','GEOMETRY'):(v,'OBSERVED',2,2) for a,v in [('x',ref),('y',3)]}
    out=Rows()
    M.contrasts(out,pool,common,['x','y'])
    delta,result=out.families['comparison']
    assert (result['animal'],result['series'],result['value'],result['status'])==('x','y',ratio,status or 'OBSERVED')
    assert delta['value']==(3-ref if state=='COMMON_OPERATOR' else None)


def test_matched_native_modes_carry_the_same_field_denominator():
    out=Rows()
    narrow={'x':(100,10,2,2,{'D|GEOMETRY':(3,40,2,2)})}
    wide={**narrow,'y':(10000,10,1,1,{})}
    M.matched_modes(out,{('a','ALL','488_soma'):wide,('b','ALL','488_soma'):narrow},['a','b'])
    same=[r for r in out.families['matched'] if r['target']=='488_soma' and r['cohort']=='ALL']
    assert next(r for r in same if r['metric']=='SHARED_MODES')['value']==1
    assert {r['mode'] for r in same if r['metric']!='SHARED_MODES'}=={'x'}
    assert next(r for r in same if r['metric']=='RIGHT_DENSITY')['value']==75_000_000


def test_filters_are_validated_without_reassigning_project_rows():
    snap={'order':['a','b','c','d']}
    assert R.settings(snap,{'animals':['d','a']})['animals']==['a','d']
    with pytest.raises(RouteError):
        R.settings(snap,{'animals':['a','a']})
    rows=[{'animal':'a','series':'b'},{'animal':'c','series':'a'},{'animal':'a','series':'d'}]
    assert R.scope_rows(rows,'comparison','EXPERIMENT',['a','c'])==[rows[1]]


def test_wrong_bytes_and_duplicate_scientific_address_rejected():
    with pytest.raises(RouteError):
        copy_checked(io.BytesIO(b'changed'),io.BytesIO(),'0'*64,lambda:None)
    r=Rows()
    r.add('raw','q',0,'ADU',animal='a',target='t')
    with pytest.raises(RouteError):
        r.add('raw','q',2,'ADU',animal='a',target='t')
    assert not R.chart([dict(value='0',unit='ADU')])


def test_project_link_checks_numeric_generation_owner_and_qc():
    from czi_route.article_release_project import match_project
    project=dict(numeric_id='n',source_project_id='old-id',generation='g',cohort_id='q')
    snapshot=dict(projects={'mouse':project})
    ds=dict(id='n',project_id='old-id',generation_id='g',cohort_id='q')
    assert match_project(snapshot,ds)=='mouse'
    for field in ds:
        with pytest.raises(RouteError):
            match_project(snapshot,{**ds,field:'changed'})


def test_common_filter_preserves_immutable_local_row():
    row=dict(animal='x',target='488_soma',region='D',domain='GEOMETRY',cohort='QC',value='1',metric='DENSITY')
    common={'488_soma':{'state':'WAIT_COMMON_BASE_W_G0_P10'}}
    o={**R.DEFAULTS,'branch':'COMMON','animals':['x','y']}
    assert R.spotlight('density',[row],'EXPERIMENT',o,common)==[]
    assert row['value']=='1'


def test_unknown_mode_inventory_is_distinct_from_disjoint_known_modes():
    out=Rows()
    M.matched_modes(out,{('a','QC','488_soma'):'WAIT_QC_REVIEW',('b','QC','488_soma'):{'y':()},
                         ('a','ALL','488_soma'):{'x':()},('b','ALL','488_soma'):{'y':()}},['a','b'])
    observed,pending=[r for r in out.families['matched'] if r['target']=='488_soma']
    assert observed['value']==0
    assert pending['value'] is None and pending['status']=='LEFT: WAIT_QC_REVIEW'


def test_field_graph_keeps_all_identities_and_hides_a_single_point():
    from czi_route.article_release_graphics import field_variation
    data=[dict(row_id=str(i),animal='a',target='488_soma',value=str(v),address='field-'+str(i),metric=m)
          for i,(m,v) in enumerate([('FIELD_DENSITY',2),('FIELD_DENSITY',0),('CZI_DENSITY',1)])]
    assert field_variation(data[:1])==''
    svg=field_variation(data)
    assert all('data-row-id="'+r['row_id']+'"' in svg for r in data)
    assert 'objects/mm³' in svg


def test_all_four_doses_follow_the_release_roster_when_base_only_uses_two():
    from czi_route.article_release_projections import technical
    f=dict(windows=[],training={'summaries':[]},factorial=[],stitching={'choices':[],'checks':[]},extents=[],transfer=[])
    c=dict(pool=[{'animal':'c'},{'animal':'d'}],project_contrasts=[],
           points=[dict(model='B',target='488_soma',card='frozen',dose_basis='RECORDED',
                        current_by_animal={k:900 for k in 'abcd'},inherited_by_animal={'c':20,'d':30})])
    out=Rows()
    technical(out,f,c,list('abcd'))
    got={(r['animal'],r['metric']):r['value'] for r in out.families['dose']}
    assert len(got)==8 and sum(v for (k,m),v in got.items() if m=='CURRENT')==3600
    assert got['a','INHERITED']==0 and got['d','INHERITED']==30


def test_pdf_view_can_close_repeatedly_without_destroying_a_live_reader(tmp_path):
    import os
    import subprocess
    import sys
    from textwrap import dedent
    pytest.importorskip('PySide6.QtPdfWidgets')
    code = dedent('''
        from PySide6.QtCore import QCoreApplication, QEvent, QUrl
        from PySide6.QtGui import QPdfWriter, QPainter
        from PySide6.QtWidgets import QApplication, QDialog
        from czi_route.article_release_viewer import open_document
        from pathlib import Path
        import sys
        app = QApplication([])
        parent = QDialog()
        path = Path(sys.argv[1])/'example.pdf'
        writer = QPdfWriter(str(path))
        painter = QPainter(writer)
        painter.drawText(20, 30, 'F08')
        painter.end()
        del painter, writer
        for _ in range(4):
            viewer = open_document(parent, QUrl.fromLocalFile(str(path)), 'pdf', 'Project')
            assert viewer.document_view.document().pageCount() == 1
            app.processEvents()
            viewer.reject()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            app.processEvents()
    ''')
    subprocess.run([sys.executable,'-c',code,str(tmp_path)],check=True,timeout=30,
                   env={**os.environ,'QT_QPA_PLATFORM':'offscreen','XDG_CONFIG_HOME':str(tmp_path)})


def test_open_saved_release_by_manifest_directory_browse_and_cancel(tmp_path, monkeypatch):
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QPushButton
    from czi_route import article_release_viewer as viewer
    app = QApplication.instance() or QApplication([])
    parent = QDialog()
    folder = tmp_path / 'offline edition'
    browse_calls = []
    def browse(*args):
        browse_calls.append(args)
        return str(folder)
    monkeypatch.setattr(viewer, 'directory', browse)
    def enter(text):
        dialog = app.activeModalWidget()
        edit = dialog.findChild(QLineEdit, 'articleEditionLocation')
        edit.setText(str(text))
        QTest.keyClick(edit, Qt.Key_Return)
    for value in (folder, folder / 'publication.json'):
        QTimer.singleShot(0, lambda value=value: enter(value))
        assert viewer.choose_edition(parent) == folder
    def browse_dialog():
        dialog = app.activeModalWidget()
        dialog.findChild(QPushButton, 'browseArticleEdition').click()
    QTimer.singleShot(0, browse_dialog)
    assert viewer.choose_edition(parent) == folder and len(browse_calls) == 1
    QTimer.singleShot(0, lambda: app.activeModalWidget().reject())
    assert viewer.choose_edition(parent, folder) is None


def test_release_cluster_denominators_use_original_eligible_ids_and_paired_volume():
    from czi_route.article_release_projections import features
    from czi_route.article_profile_sources import SPACES
    from czi_route.article_release_panels import TARGETS
    refs={t:{s:{'result':{'model':{'components':2}}} for s in SPACES} for t in TARGETS}
    def obj(component,eligible):
        return dict(flags=0,regions=['D'],values={'acquired_Z':3},assignments={
            s:dict(component=component,eligible=eligible) for s in SPACES})
    def field(scene,volume,objects):
        return dict(animal='one',scene=scene,source='raw',volumes={'D':volume,'I':None,'E':None},
                    mode='m',rows=objects)
    fields=[field('1',10,[obj(0,True),obj(None,True),obj(None,False)]),
            field('2',30,[]),field('3',None,[obj(1,True)])]
    reader=SimpleNamespace(result={'cohorts':{'one':{'all':['1','2','3'],'selected':['2']}},'classifiers':refs},
                           channel=lambda t:fields)
    out=Rows()
    features(out,reader,lambda:None)
    def result(cohort,component,region='D'):
        return {r['metric']:r for r in out.families['clusters'] if r['series']==component and
                (r['cohort'],r['target'],r['region'],r['rule'],r['space'])==(cohort,TARGETS[0],region,'ALL',SPACES[0])}
    g=result('ALL','1')
    assert [g[k]['value'] for k in ('COMPONENT_COUNT','COMPONENT_SHARE','COMPONENT_PER_ELIGIBLE','COMPONENT_DENSITY')]==[1,1,.5,25e6]
    assert (g['COMPONENT_DENSITY']['covered'],g['COMPONENT_DENSITY']['expected'],g['COMPONENT_DENSITY']['status'])==(2,3,'PARTIAL')
    assert result('ALL','2')['COMPONENT_SHARE']['value']==0
    assert result('QC','1')['COMPONENT_SHARE']['status']=='NO_ASSIGNED_OBJECTS'
    assert result('QC','1')['COMPONENT_DENSITY']['value']==0
    assert result('ALL','1','I')['COMPONENT_COUNT']['value'] is None


def test_donor_mask_and_frozen_classifier_gate_are_bound_to_the_operator():
    from czi_route.article_release_panels import common_masks, TARGETS
    t,donor,_=TARGETS
    cond={t:dict(state='COMMON_OPERATOR',operator='a'),donor:dict(state='COMMON_OPERATOR',operator=None)}
    assert common_masks(cond,t,'GEOMETRY') and common_masks(cond,t,'DONOR_FRAME')
    for domain in (donor,'DONOR_UNION','HISTORICAL_RESIDUAL'):
        assert not common_masks(cond,t,domain)
    row={'target':t,'domain':'GEOMETRY'}
    assert R.common_reason('clusters',row,cond,{t:{'s':dict(state='COMMON_OPERATOR',operator='b')}},'s')=='WAIT_COMMON_CLASSIFIER'
    assert R.common_reason('clusters',row,cond,{t:{'s':cond[t]}},'s')==''
    assert R.scope_rows([{'animal':'A','series':'B'}],'matched','A',['A','B'])==[]


def test_transfer_orientation_selected_donors_signed_endpoints_and_field_links():
    from czi_route.article_release_graphics import transfer_matrices, TRANSFER_METRICS, atlas_link
    from czi_route.article_release_panels import TARGETS
    from urllib.parse import parse_qs,urlsplit
    import xml.etree.ElementTree as ET
    rows=[dict(row_id=f'{t}/{d}/{metric}',animal='B',series=d,target=t,metric=metric,
               value='-2' if metric=='P10_DELTA' else '' if metric=='P10_DENSITY' else '0.5',
               unit='objects',status='test') for t in TARGETS for d in ('BASE','A','X') for metric in TRANSFER_METRICS]
    chosen=R.scope_rows(rows,'transfer','EXPERIMENT',['A','B'])
    matrices=list(transfer_matrices(chosen,'en',['A','B']))
    assert len(matrices)==9
    for title,drawing in matrices:
        doc=ET.fromstring(drawing)
        cells=[g for g in doc.iter() if 'data-donor' in g.attrib]
        assert [(g.get('data-donor'),g.get('data-recipient')) for g in cells]==[('BASE','B'),('A','B')]
        assert 'Donor ↓ / recipient →' in ''.join(doc.itertext())
        if 'Count error' in title:
            assert '-2' in ''.join(doc.itertext())
        if 'Density error' in title:
            assert '—' in ''.join(doc.itertext())
    for metric,key in [('FIELD_DENSITY','scene'),('CZI_DENSITY','czi')]:
        row=dict(animal='A',target=TARGETS[1],metric=metric,address='object & field')
        link=urlsplit(atlas_link(row,'ru'))
        assert parse_qs(link.query)=={'animal':['A'],'target':[TARGETS[1]],key:['object & field']}


def test_matched_native_readings_survive_common_gate_without_local_densities():
    from czi_route.article_release_panels import FAMILIES, TARGETS
    out=Rows()
    for m in ('SHARED_MODES','LEFT','RIGHT','LEFT_DENSITY','RIGHT_DENSITY'):
        out.add('matched',m,10,'test',animal='a',series='b',target=TARGETS[0],
                region='D',domain='GEOMETRY',cohort='QC')
    by_family={f:[{k:'' if v is None else str(v) for k,v in r.items()} for r in out.families[f]] for f in FAMILIES}
    options=dict(R.DEFAULTS,branch='COMMON',animals=['a','b'])
    snap=dict(order=['a','b','c','d'],common={})
    panels={p['id']:p for p in R.compile_panels(snap,'EXPERIMENT',options,by_family)}
    assert {r['metric'] for r in panels['matched']['detail']}=={'LEFT','RIGHT'}
    assert len(panels['matched']['scoped_rows'])==5
    panels={p['id']:p for p in R.compile_panels(snap,'a',options,by_family)}
    assert panels['matched']['gate']=='EXPERIMENT_SCOPE' and not panels['matched']['detail']


def test_directional_pair_filter_follows_the_measured_marker():
    from czi_route.article_release_panels import TARGETS, FAMILIES
    th,neun,dapi=TARGETS
    out=Rows()
    for first,second in [(th,neun),(neun,dapi)]:
        for axis in ('target','donor'):
            out.add('pairs','INTERSECTION_FRACTION',.25,'fraction',animal='a',target=first,
                    domain=second,series=axis,cohort='QC',region='D',covered=1,expected=1)
    tables={k:[{key:'' if v is None else str(v) for key,v in row.items()} for row in out.families[k]] for k in FAMILIES}
    o=dict(R.DEFAULTS,target=neun,animals=['a','b'])
    pair=next(p for p in R.compile_panels(dict(order=['a','b','c','d'],common={}), 'EXPERIMENT',o,tables) if p['id']=='pairs')
    assert {(r['target'],r['domain'],r['series']) for r in pair['shown']}=={(th,neun,'donor'),(neun,dapi,'target')}
    assert all('NeuN' in line[0] for ids,line in R.detail_table('pairs',pair['detail'],'en')[1])


def test_closed_intake_is_bound_to_measurement_ancestry(tmp_path):
    from czi_route import article_release as A, article_intake as U, article_profiles as F, article_cumulative as C
    from czi_route.analysis_contracts import sealed
    from czi_route.article_release_panels import FAMILIES
    from czi_route.core import file_hash
    projects=dict.fromkeys('abcd',{})
    base=dict(experiment_id='experiment',files={})
    paths={}
    def write(code, schema, **context):
        doc=sealed(dict(base,schema=schema,**context))
        path=tmp_path/'sources'/code/'manifest.json'
        path.parent.mkdir(parents=True,exist_ok=True)
        A.write_json(path,doc)
        paths[path.relative_to(tmp_path).as_posix()]=file_hash(path)
        return doc
    u=write('F02',U.SCHEMA)
    g=write('F03',A.G.SCHEMA,supplement=u['id'],projects=projects)
    photo=write('F04',A.P.SCHEMA,supplement=u['id'],geometry=g['id'],cohorts={})
    profiles=write('F05',F.SCHEMA,supplement=u['id'],geometry=g['id'],photometry=photo['id'],
                   classifiers={},comparability={},cohorts={})
    tech=write('F06',A.T.SCHEMA,supplement=u['id'],geometry=g['id'],projects=projects)
    cum=write('F07',C.SCHEMA,technical=tech['id'],projects=projects)
    parents={f'F0{i}':dict(id=v['id'],manifest=f'sources/F0{i}/manifest.json',files={})
             for i,v in enumerate((g,photo,profiles,tech,cum),3)}
    panels={key:dict(path='tables/'+key+'.csv') for key in FAMILIES}
    paths.update({panel['path']:'a'*64 for panel in panels.values()})
    values=dict(schema=A.SCHEMA,panels=panels,files=paths,experiment='experiment',projects=projects,order=list(projects),
                classifier_common={},cohorts={},common={},sources=parents,supplement=u['id'])
    A.write_json(tmp_path/'snapshot.json',sealed(values))
    assert A.open_numeric(tmp_path,verify=False)['supplement']==u['id']
    foreign=write('F02',U.SCHEMA,other='sealed with a different identity')
    A.write_json(tmp_path/'snapshot.json',sealed({**values,'supplement':foreign['id']}))
    with pytest.raises(RouteError) as err:
        A.open_numeric(tmp_path,verify=False)
    assert err.value.code=='ARTICLE_RELEASE_LINEAGE'


def test_both_scene_cohorts_and_nonconsecutive_z_are_preserved_in_summary():
    out=Rows()
    for co,n in [('ALL',4),('QC',2)]:
        out.add('coverage','FIELDS',n,'fields',animal='a',cohort=co)
    tables={key:[{k:'' if v is None else str(v) for k,v in row.items()} for row in rows]
            for key,rows in out.families.items()}
    o=dict(R.DEFAULTS,animals=['a','b'])
    for scope in ('a','EXPERIMENT'):
        pane=R.compile_panels(dict(order=['a','b','c','d'],common={}),scope,o,tables)[0]
        assert {(r['cohort'],r['value']) for r in pane['shown']}=={('ALL','4'),('QC','2')}
    assert R.number(-296410)=='-296 410' and R.number(.25)=='0.25'
    assert R.planes_text([2,3,4])=='2–4' and R.planes_text([2,4])=='2,4' and R.planes_text(None)=='—'


def test_saved_open_reports_only_verified_files_and_rejects_changed_bytes(tmp_path,monkeypatch):
    from czi_route import article_release_worker as W
    from czi_route.core import file_hash
    edition=tmp_path/'edition'
    numeric=tmp_path/'numeric'
    edition.mkdir()
    numeric.mkdir()
    (numeric/'source').write_bytes(b'raw')
    (edition/'summary').write_bytes(b'report')
    pub=dict(id='release',snapshot='numeric',files={'summary':file_hash(edition/'summary')})
    snap=dict(files={'source':file_hash(numeric/'source')})
    monkeypatch.setattr(W.A,'open_edition',lambda *a,**kw:pub)
    monkeypatch.setattr(W.A,'open_numeric',lambda *a,**kw:snap)
    events=[]
    def update(*event):
        events.append(event)
    assert W.execute({'operation':'open','folder':str(edition)},lambda:None,update)==[str(edition),pub]
    assert [(n,total) for n,total,_ in events]==[(0,2),(1,2),(2,2)]
    (edition/'summary').write_bytes(b'changed')
    events.clear()
    with pytest.raises(RouteError) as exc:
        W.execute({'operation':'open','folder':str(edition)},lambda:None,update)
    assert exc.value.code=='ARTICLE_RELEASE_BYTES' and not any(n==2 for n,_,_ in events)
