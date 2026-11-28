import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
import tifffile

from czi_route.analysis_field_geometry import Channel
from czi_route.article_domain_geometry import measure, paired, regions, depth, weights
from czi_route.article_domain_math import row, Exposure, check_partition
from czi_route.article_domain_sources import tissue_map
from czi_route.core import TARGETS, identity, RouteError


def inputs():
    g=dict(axes='ZYX',shape_yx=[4,6],context_source_z=[0,1,2,3,4],core_source_z=[1,2,3],
           spacing_zyx_um=[2.5,1.,1.],origin_xyz_um=[0.,0.,0.],
           coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF')
    shape=(5,4,6)
    d={}
    for t in TARGETS:
        d[t]=Channel(dict(target=t,grid=g),np.ones(shape,bool),np.zeros(shape,np.uint32))
    a,b,c=(d[t].labels for t in TARGETS)
    a[1:3,1,1:3]=7
    a[2,1,4]=4000000000
    a[3,0,0]=88
    b[2,1,2:4]=55
    b[1,1,1]=23
    c[1:3,1,2]=32
    frames={t:dict(lower_xyz_um=[v,0,3.75],upper_xyz_um=[4.5,4,8.75],empty=False)
            for t,v in zip(TARGETS,(.5,1.5,1.))}
    return g,d,frames


class FieldDomains(unittest.TestCase):
    def test_fractional_core_anchors_and_centroids(self):
        g,d,fr=inputs()
        a=TARGETS[0]
        d[a].labels[1,1,2]=0
        rows,objects,_=measure(d,fr,{},depth_model=True)
        get=lambda z:rows[a,z,'GEOMETRY']
        self.assertEqual(get('D')['N'],3)
        self.assertEqual(get('D')['complete'],2)
        self.assertEqual(get('D')['V'],180)
        self.assertEqual(get('I')['V'],60)
        self.assertEqual(get('E')['V'],120)
        self.assertEqual(get('I')['ids'],[7])
        self.assertEqual(get('IC')['V'],80)
        self.assertEqual(get('I')['k'],40/7.5)
        self.assertEqual(get('I_FRAME')['V40'],480)
        self.assertEqual(get('I_FRAME')['k'],8)
        o=objects[a][0]
        self.assertEqual(o['anchor'],[2,1.5,5])
        np.testing.assert_allclose(o['centroid'],[11/6,1.5,65/12])
        self.assertNotEqual(o['centroid'],o['anchor'])
        self.assertEqual(rows[a,'D','DONOR_UNION']['ids'],[7])
        check_partition(rows)
        self.assertEqual(depth(dict(g,core_source_z=list(range(9)))),22.5)

    def test_tissue_and_zero_are_distinct(self):
        g,d,fr=inputs()
        a,b=TARGETS[:2]
        tissue=np.zeros(d[a].labels.shape,bool)
        tissue[:,:,2]=True
        d[b].labels.fill(0)
        rows,_,_=measure(d,fr,{},tissue=tissue,depth_model=False)
        self.assertEqual((rows[a,'D','TISSUE']['N'],rows[a,'D','TISSUE']['V']),(1,30))
        self.assertEqual(rows[a,'D','TISSUE_MATCHED_GEOMETRY']['V'],180)
        self.assertIsNone(rows[a,'D','TISSUE']['N40'])
        self.assertIsNotNone(rows[a,'D','GEOMETRY']['N40'])
        union=rows[a,'D','DONOR_UNION']
        self.assertEqual((union['N'],union['V'],union['density_mm3']),(0,0,None))
        self.assertEqual(rows[b,'D','GEOMETRY']['density_mm3'],0.)
        absent=measure(d,fr,{})[0][a,'D','TISSUE']
        self.assertIsNone(absent['V'])
        self.assertIsNone(absent['N'])

    def test_pair_union_and_directed_degrees(self):
        a=np.array([1,1,1,2,3,0,0],np.uint32)
        b=np.array([5,5,9,5,0,9,17],np.uint32)
        p=paired(a,b,np.array([.5,1.,1.,1.,1.,1.,1.]),2.,'a','b','I')
        by={(r['a'],r['b']):r for r in p['rows']}
        self.assertEqual(set(by),{(1,5),(1,9),(2,5)})
        self.assertEqual(p['intersection'],7)
        self.assertEqual([p['target'][k] for k in ('zero','one','multiple','linked')],[1,1,1,2])
        self.assertEqual(p['donor']['volume'],11)
        self.assertAlmostEqual(by[1,5]['IoU'],3/7)
        self.assertAlmostEqual(by[1,9]['a_fraction'],2/5)
        self.assertAlmostEqual(by[1,9]['b_fraction'],2/4)
        _,ds,frames=inputs()
        _,_,all_pairs=measure(ds,frames,{})
        self.assertEqual(len(all_pairs),9)

    def test_missing_p10_and_disconnected_acquired_z(self):
        g,d,fr=inputs()
        rows,_,_=measure(d,{t:None for t in d},{})
        self.assertIsNone(rows[TARGETS[0],'I','GEOMETRY']['N'])
        self.assertEqual(rows[TARGETS[0],'D','GEOMETRY']['N'],3)
        gap=dict(g,core_source_z=[1,3])
        w=weights(gap,(5,4,6),regions(gap,fr,TARGETS[0])['D'],'D')
        self.assertEqual(w[:,0,0].tolist(),[0,1,0,1,0])
        self.assertEqual(depth(gap),5)

    def test_duplicate_and_overbooked_object_intersections_are_rejected(self):
        from czi_route.article_domain_geometry import pair_result
        for pairs in ([(7,1,1.),(7,1,1.)],[(7,1,2.),(7,2,1.)],[(7,1,1.5),(8,1,1.)]):
            with self.subTest(pairs=pairs), self.assertRaises(RouteError):
                pair_result('A','B','D',{7:2.,8:2.},{1:2.,2:2.},pairs)

    def test_project_associations_pool_volumes_and_degrees_on_observed_fields(self):
        from czi_route.article_domain_geometry import pair_result
        e=Exposure()
        for av,bv,links in (({1:2.,2:4.},{1:1.,2:3.},[(2,1,1.),(2,2,2.)]),
                            ({1:6.},{1:1.},[])):
            e.add(dict(rows=[],pairs=[pair_result('A','B','D',av,bv,links)]))
        e.add(dict(rows=[],pairs=[dict(a='A',b='B',region='D',rows=None)]))
        p,=e.pairs(3)
        self.assertEqual((p['fields'],p['expected'],p['intersection']),(2,3,3.))
        self.assertEqual((p['target']['zero'],p['target']['multiple'],p['target']['fraction']),(2,1,3/12))
        self.assertEqual((p['donor']['linked'],p['donor']['fraction']),(2,3/5))

    def test_pool_scaling_is_paired_per_field(self):
        a=TARGETS[0];e=Exposure()
        for n,v,h in ((1,2.,10.),(3,12.,20.),(None,None,5.)):
            r=row(a,'D','GEOMETRY',n,v,n,h,source='test')
            e.add(dict(rows=[r]))
        k=e.finish(3)[0]
        self.assertEqual(k['N']['fields'],2)
        self.assertEqual((k['N']['n'],k['N']['v']),(4,14))
        self.assertEqual((k['N40']['n'],k['N40']['v']),(10,32))
        self.assertEqual(k['N40']['density_mm3'],1e9*10/32)
        self.assertNotEqual(k['N']['density_mm3'],k['N40']['density_mm3'])
        self.assertEqual(k['biological_n'],1)

    def test_tissue_registration_before_plane_projection(self):
        g,_,_=inputs()
        u=dict(project_id='p',scene='s',source_sha='a',selector={'H':0,'S':0,'T':0},grid=g)
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'t.tif'
            tifffile.imwrite(p,np.ones((4,6),np.uint8),metadata={'axes':'YX'})
            entry=dict(kind='CONTOUR_YX',project_id='p',scene='s',source_sha='a',selector=u['selector'],
                       grid_sha256=identity(g),_path=p,sha256=hashlib.sha256(p.read_bytes()).hexdigest())
            with self.assertRaises(RouteError):
                tissue_map(entry,u)
            entry.update(transfer='CONSTANT_REGISTERED_CONTOUR',z_evidence='registered planes',source_z=g['context_source_z'])
            self.assertEqual(tissue_map(entry,u).shape,(5,4,6))
            with self.assertRaises(RouteError):
                tissue_map(dict(entry,source_sha='foreign'),u)

    def test_half_open_upper_face_and_no_foreground_is_not_lost(self):
        g,d,fr=inputs()
        fr={t:dict(lower_xyz_um=[0,0,0],upper_xyz_um=[2,4,12.5],empty=False) for t in d}
        rows,_,_=measure(d,fr,{})
        self.assertNotIn(7,rows[TARGETS[0],'I','GEOMETRY']['ids'])
        self.assertIn(7,rows[TARGETS[0],'E','GEOMETRY']['ids'])
        d[TARGETS[1]].labels=None
        rows,_,pairs=measure(d,fr,{})
        self.assertIsNone(rows[TARGETS[0],'D','DONOR_UNION']['N'])
        self.assertIsNone(pairs[0]['rows'])

    def test_saturated_donor_leaves_undefined_historical_denominator(self):
        _,d,fr=inputs()
        d[TARGETS[1]].labels.fill(1)
        rows,_,_=measure(d,fr,{})
        v=rows[TARGETS[0],'D','HISTORICAL_RESIDUAL']
        self.assertEqual((v['N'],v['V'],v['density_mm3']),(3,0,None))

    def test_archive_partial_coverage_requires_common_support_for_channel_margins(self):
        from czi_route.article_domain_field import _shared_core, _record_rows
        g,ds,frames=inputs()
        a,b=TARGETS[:2]
        ds[a].observed[:,:,:3]=False
        ds[b].observed[:,:,3:]=False
        units={t:dict(support=None) for t in TARGETS}
        def channel():
            return dict(volumes=dict(whole=dict(volume_um3=90.,mask_um3={'7':10.}),
                                     inner=dict(volume_um3=30.,mask_um3={'7':3.})),objects=[])
        record=dict(channels={t:channel() for t in TARGETS},frames={'whole':{'volume_um3':180.}})
        record['channels'][a]['objects']=[dict(id=7,point=[2.,1.5,5.],core=True,complete=None,at_anchor={})]
        self.assertFalse(_shared_core(a,b,units,ds,{},record,g))
        old=_record_rows(record,g,a,frames,True,shared_donor=False)
        self.assertNotIn((a,'D','DONOR_UNION'),old)
        self.assertIsNone(old[a,'D','GEOMETRY']['complete'])
        ds[b].observed=ds[a].observed.copy()
        self.assertTrue(_shared_core(a,b,units,ds,{},record,g))
        old=_record_rows(record,g,a,frames,True,shared_donor=True)
        unknown=old[a,'D','DONOR_UNION']
        self.assertEqual((unknown['N'],unknown['V'],unknown['density_mm3']),(None,10.,None))
        original=record['channels'][a]['objects'][0]
        for value in (None,'absent'):
            if value is None:
                original['at_anchor']=None
            else:
                del original['at_anchor']
            rows=_record_rows(record,g,a,frames,True,shared_donor=True)
            self.assertEqual(rows[a,'D','GEOMETRY']['ids'],[7])
            self.assertEqual((rows[a,'D','DONOR_UNION']['ids'],rows[a,'D','DONOR_UNION']['V']),(None,10.))

    def test_registered_footprints_only_mark_physical_intersections(self):
        from czi_route.article_domain_sources import sampling
        g,_,_=inputs()
        def field(s):
            return dict(project_id='p',scene=s,source_sha='src',selector={'S':s},grid=g)
        units={('p',s):{'t':field(s)} for s in ('a','b','c')}
        def footprint(s,x):
            return dict(project_id='p',scene=s,source_sha='src',selector={'S':s},grid_sha256=identity(g),
                section='1',frame_id='registered',authority='calibrated',bounds_xy_um=[[x,0],[x+6,4]])
        result=sampling(units,[footprint('a',0),footprint('b',4)])
        self.assertEqual(result['p','a']['overlaps'],[dict(scene='b',area_um2=8)])
        self.assertEqual(result['p','c']['status'],'SPATIAL_PLACEMENT_UNKNOWN')
        with self.assertRaises(RouteError):
            sampling(units,[dict(footprint('a',0),grid_sha256='other')])

    def test_common_frame_uses_native_pitch_and_coordinate_error(self):
        from czi_route.article_domain_geometry import acquisition_frame
        g,d,_=inputs()
        t=TARGETS[0]
        u=dict(grid=g,registration='VERIFIED_SAME_SOURCE_SCENE_AXES', native_pitch=[2.5,.5,.5],
               uncertainty=[.25,0,0],target=t)
        guard=dict(D95_xyz_um={t:[1,1,2]})
        self.assertEqual(acquisition_frame(u,guard)['lower_xyz_um'],[1.25,1,2.5])
        self.assertIsNone(acquisition_frame(dict(u,uncertainty=None),guard))

    def test_registration_cancel_offline_repeat_and_corruption(self):
        from czi_route import article_domains as A
        from test_article_intake import Intake
        case=Intake('test_native_offline_idempotent_and_tampered_cache')
        case.setUp()
        self.addCleanup(case.doCleanups)
        parent,data=case.register()
        def stopped(n,total,address):
            raise RuntimeError('stop')
        with self.assertRaises(RuntimeError):
            A.register(case.root,parent,expected=case.rev(),progress=stopped)
        old=case.rev()
        ref,v=A.register(case.root,parent,expected=old)
        with self.assertRaises(RouteError):
            A.register(case.root,parent,expected=old)
        case.inc.rename(case.inc.with_name('offline-source'))
        again=A.register(case.root,parent,expected=case.rev())[0]
        self.assertEqual(ref,again)
        r=A.Reader(case.root,A.open_result(case.root,ref))
        f=r.field('mouse','scene')
        self.assertEqual(len(f['rows']),93)
        self.assertEqual(r.result['fields'],1)
        self.assertIsNone(next(v for v in f['rows'] if v['domain']=='TISSUE')['V'])
        self.assertFalse(r.result['scientific_qualification'])
        (case.root/v['files']['fields.zip']['file']).write_bytes(b'changed')
        with self.assertRaises(RouteError):
            A.open_result(case.root,ref)

    def test_registered_tissue_remains_bound_to_one_project(self):
        from czi_route.article_domain_sources import native_tissue
        from czi_route.analysis_domains import register_tissue
        g,_,_=inputs()
        u=dict(project_id='p',animal='mouse',scene='s',source_sha='a',selector={'S':0},grid=g)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'ledger').write_text(json.dumps([u]))
            result=dict(ledger='ledger',files={'ledger':{'file':'ledger'}},
                        projects={'mouse':dict(project_id='p',source_project_id='historic')})
            profile=register_tissue('historic',authority='reviewed',uncertainty='measured')
            rows=native_tissue(profile,result,root)
            self.assertTrue(tissue_map(rows['p','s'],u).all())
            with self.assertRaises(RouteError):
                native_tissue(register_tissue('another',authority='test',uncertainty=0),result,root)

    def test_historical_catalog_rejects_an_unrelated_frozen_guard(self):
        from czi_route.article_intake_evidence import field_records
        from czi_route.article_intake_io import Store
        from czi_route.article_intake_tables import LEGACY
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(RouteError):
            root=Path(tmp)
            field_records(root,Store(root),{},dict(guard='a'*64),{},{},LEGACY['catalog'],lambda *_:None)

    def test_portable_export_carries_the_field_book_and_preserves_its_parent(self):
        from zipfile import ZipFile
        from czi_route import article_domains as A, article_intake, experiment_comparison as E
        from czi_route import experiment_manager as M, experiment_portable as P
        from czi_route.analysis_contracts import sealed
        from czi_route.article_intake_io import Store
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            exp=folder/'experiment'
            M.create(exp,'portability',managed=True)
            base,cmp=E.inspection_context(exp)
            parent=sealed(dict(schema=article_intake.SCHEMA,experiment_id=base['experiment_id'],files={},projects={}))
            recipe=dict(supplement=parent['id'])
            store=Store(exp)
            with ZipFile(folder/'fields.zip','w') as book:
                for name,data in (('index.json',[]),('projects.json',{}),('project-pairs.json',{})):
                    A.write_entry(book,name,data)
            store.add(folder,'fields.zip')
            value=sealed(dict(schema=A.SCHEMA,experiment_id=base['experiment_id'],supplement=parent['id'],
                              recipe=recipe,fields=0,files=store.files))
            def attach(_,draft):
                draft.setdefault('article_supplements',{})[parent['id']]=E.store(exp,article_intake.FOLDER,parent)
                ref=dict(E.store(exp,A.FOLDER,value),supplement=parent['id'],recipe=identity(recipe))
                draft.setdefault('article_domain_results',{})[value['id']]=ref
                draft.setdefault('article_domain_heads',{})[parent['id']]=value['id']
            cmp=E.update(exp,E.revisions(base,cmp),attach)
            ref=cmp['article_domain_results'][value['id']]
            book_name=value['files']['fields.zip']['file']
            self.assertNotIn(book_name,P.preview(exp,'metadata-only')['files'])
            self.assertIn(book_name,P.preview(exp,'analysis-portable')['files'])
            out,dst=folder/'portable.zip',folder/'restored'
            P.export(exp,out,scope='analysis-portable')
            P.intake(out,dst)
            restored=A.open_result(dst,ref)
            self.assertEqual(restored['supplement'],parent['id'])
            self.assertEqual(A.Reader(dst,restored).pairs,{})

            from czi_route import article_photometry as Q
            store=Store(exp)
            with ZipFile(folder/'photometry.zip','w') as book:
                A.write_entry(book,'index.json',[])
                A.write_entry(book,'references.json',[])
            obj=store.add(folder,'photometry.zip')
            item=sealed(dict(schema=Q.SCHEMA,experiment_id=base['experiment_id'],supplement=parent['id'],
                             geometry=value['id'],fields=0,recipe={'geometry':value['id']},files=store.files,
                             cohorts={},calibrations=[],counts={},excluded_check_czi=[]))
            qref,_=Q.publish(exp,item,ref,E.revisions(*E.inspection_context(exp)))
            self.assertNotIn(obj['file'],P.preview(exp,'metadata-only')['files'])
            second=folder/'photometry-portable.zip'
            P.export(exp,second,scope='analysis-portable')
            offline=P.intake(second,folder/'restored-photometry')
            self.assertEqual(Q.Reader(offline,Q.open_result(offline,qref)).index,[])
            (offline/obj['file']).write_bytes(b'changed')
            with self.assertRaises(RouteError):
                Q.open_result(offline,qref)


if __name__=='__main__':
    unittest.main()
