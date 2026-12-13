import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

import numpy as np
import tifffile

from czi_route.annotation import Annotation
from czi_route.core import RouteError, Cancelled, identity, TARGETS, file_hash
from czi_route.datasets import load_reference, export_dataset, Dataset, export_pair, training_coverage
from czi_route.geometry import physical_grid
from czi_route.project import Project
from czi_route.sections import (SectionGeometry, extract_section, component_labels, section_index,
                                section_support, tile_boxes, tile_section, validate_volumes)


def fixture(directory, depth=2):
    project = Project(directory, 'Synthetic TRAIN section contract')
    with project.db:
        project._set_meta('validation_scope', 'ENGINEERING_GUI_TEST')
    shape = (depth, 512, 512)
    source_z = list(range(2, depth+2))
    z, y, x = np.indices(shape)
    image = (700 + z*10 + y/512 + x/256).astype(np.float32)
    pm = {'geometry': physical_grid((512, 512), (.2, .2)), 'source_z': source_z,
          'core_source_z': source_z, 'spacing_z_um': 2.5, 'source_sha256': 'a'*64}
    artifact = project.save_arrays({'W_488_soma': image, 'V_488_soma': np.ones(shape, np.float32)*.3}, pm)
    task = {'id':'task', 'scene_key':'scene_a', 'name':'Synthetic TRAIN A', 'target':'488_soma',
            'role':'TRAIN_DEVELOPMENT', 'source_sha256':'a'*64, 'source_z':source_z, 'sample_id':'sample',
            'data_kind':'SYNTHETIC_DEMONSTRATION', 'prepared':{'artifact':artifact, 'manifest':pm}}
    project.put('annotation_task', 'task', task)
    project.put('prepared', 'scene_a', task['prepared'])
    members = []
    for i in range(6):
        members.append({'scene_key': 'scene_a' if i==0 else f'scene_{i}', 'source_sha256': ('a' if i==0 else str(i))*64,
                        'role': 'TRAIN_DEVELOPMENT' if i<2 else 'CHECK_DEVELOPMENT', 'core_source_z':source_z,
                        'slot':i+1, 'quantile_target':.35, 'H':dict.fromkeys(TARGETS, 1)})
    project.put('sample','current',{'state':'SELECTION_PLAN_READY', 'frozen':True, 'freeze_id':'sample', 'selected':members})
    lineage = {'working_sha256':identity({'artifact':artifact['sha256'], 'array':'W_488_soma', 'core':list(range(depth))}),
               'display_sha256':identity({'artifact':artifact['sha256'], 'array':'V_488_soma', 'core':list(range(depth))}),
               'source_sha256':'a'*64, 'source_z':source_z, 'target':'488_soma',
               'spacing_zyx_um':[2.5,.2,.2], 'geometry_hash':identity(pm['geometry']), 'geometry':pm['geometry'],
               'role':task['role'], 'sample_id':'sample', 'scene_key':'scene_a',
               'preparation_manifest_hash':identity(pm), 'data_kind':'SYNTHETIC_DEMONSTRATION',
               'source_annotation_scope':'ENGINEERING_OR_FROZEN_SAMPLE_SCOPE'}
    ann = Annotation(project, 'task', shape, lineage)
    ann.labels[:,50:65,60:75] = 11
    ann.labels[:,70:78,60:75] = 11  # Disconnected components with one global identity.
    ann.next_id = 12  # This manually constructed fixture also needs a valid ID cursor.
    for zi in range(depth):ann.mark_reviewed(zi)
    ref = ann.export_reference()
    return project, ref


class SectionGeometryContract(unittest.TestCase):
    def setUp(self):
        self.g = SectionGeometry((3,4,5), (3.,1.,1.), (7,8,9))
        z,y,x = np.indices(self.g.shape)
        self.image = (10*z+2*y+x).astype(np.float32)
        self.labels = np.zeros(self.g.shape,np.uint32)
        self.labels[0,1,1] = 2**32-1
        self.labels[2,1,1] = 2**32-1
        self.support = np.ones(self.g.shape,np.uint8)

    def test_axes_are_sections_not_projections_and_uint32_is_preserved(self):
        yx=extract_section(self.image,self.labels,self.support,self.g,'YX',0)
        np.testing.assert_array_equal(yx.image,self.image[0])
        self.assertEqual(yx.global_labels[1,1],2**32-1)
        self.assertEqual(yx.metadata['source_z'],7)
        zx=extract_section(self.image,self.labels,self.support,self.g,'ZX',1)
        zy=extract_section(self.image,self.labels,self.support,self.g,'ZY',1)
        self.assertEqual(zx.image.shape,(9,5));self.assertEqual(zy.image.shape,(9,4))
        expected=10*self.g.z_coordinates[:,None]+2+np.arange(5)[None,:]
        np.testing.assert_allclose(zx.image,expected,rtol=0,atol=2e-6)
        np.testing.assert_array_equal(zx.global_labels,self.labels[self.g.nearest_z,1,:])
        self.assertEqual(self.g.manifest()['authoritative_GT_grid'],'ACQUIRED_ZYX')

    def test_realized_spacing_and_pixel_center_boundaries(self):
        g=SectionGeometry((9,512,512),(2.5,.1980716765873016,.1980716765873016),tuple(range(2,11)))
        self.assertEqual(g.virtual_depth,113)
        self.assertAlmostEqual(g.section_spacing('ZX')[0],22.5/113)
        self.assertEqual(g.nearest_z[0],0);self.assertEqual(g.nearest_z[-1],8)
        self.assertEqual(sum(g.count(o) for o in ['YX','ZX','ZY']),1033)

    def test_single_acquired_plane_stays_one_yx_with_virtual_representation(self):
        g=SectionGeometry((1,4,5),(2.5,.2,.2),(10,))
        image=np.full(g.shape,12.,np.float32);labels=np.full(g.shape,77,np.uint32);support=np.ones(g.shape,np.uint8)
        zx=extract_section(image,labels,support,g,'ZX',1)
        self.assertEqual(g.virtual_depth,12);self.assertTrue(np.all(zx.image==12))
        self.assertTrue(np.all(zx.global_labels==77));self.assertTrue(zx.support.all())

    def test_unknown_support_requires_every_actual_linear_contributor(self):
        self.support[1,1,1]=0
        zx=extract_section(self.image,self.labels,self.support,self.g,'ZX',1)
        expected=np.array([1,1,0,0,0,0,0,1,1],np.uint8)
        np.testing.assert_array_equal(zx.support[:,1],expected)
        self.assertEqual(int(zx.global_labels[0,1]),2**32-1)
        self.assertEqual(self.labels[0,1,1],2**32-1)

    def test_component_connectivity_is_explicit_and_global_ids_do_not_change(self):
        labels=np.array([[9,0,9],[0,9,0],[0,0,0]],np.uint32);original=labels.copy()
        local,mapping=component_labels(labels)
        self.assertEqual(len(mapping),3);self.assertEqual({m['global_id'] for m in mapping},{9})
        np.testing.assert_array_equal(labels,original)
        self.assertEqual(set(local.ravel()),{0,1,2,3})

    def test_tiles_cover_without_gaps_and_padding_is_invalid_not_background(self):
        for shape in [(113,512),(513,513),(1,1)]:
            count=np.zeros(shape,np.uint8)
            for y0,x0,y1,x1 in tile_boxes(shape):count[y0:y1,x0:x1]+=1
            self.assertTrue(np.all(count==1))
        s=extract_section(self.image,self.labels,self.support,self.g,'ZX',1)
        tile=tile_section(s,0)
        self.assertEqual(tile.image.shape,(256,256));self.assertTrue(np.all(tile.support[9:]==0))
        self.assertEqual(tile.metadata['artificial_padding_pixels'],256**2-9*5)
        self.assertEqual(tile.metadata['flow_targets'],'MUST_COMPUTE_ON_FULL_SECTION_BEFORE_CROP')

    def test_background_sections_are_retained_all_invalid_are_ledger_entries(self):
        index=section_index(self.g,np.ones(self.g.shape,np.uint8))
        self.assertEqual(index['section_count'],12)
        self.assertEqual(sum(x['eligible_tiles'] for x in index['orientations'].values()),12)
        empty=section_index(self.g,np.zeros(self.g.shape,np.uint8))
        self.assertEqual(empty['section_count'],12)
        self.assertEqual(sum(x['eligible_tiles'] for x in empty['orientations'].values()),0)
        self.assertTrue(all(t['state']=='ALL_INVALID' for s in empty['sections'] for t in s['tiles']))

    def test_nonuniform_z_unequal_xy_invalid_support_and_bad_ids_are_not_fixed(self):
        for args in [((3,4,5),(3.,1.,2.),(1,2,3)),((3,4,5),(3.,1.,1.),(1,3,4)),((3,4,5),(0.,1.,1.),(1,2,3))]:
            with self.assertRaises(RouteError):SectionGeometry(*args)
        invalid=self.labels.astype(np.int64);invalid[0,0,0]=-1
        with self.assertRaises(RouteError):validate_volumes(self.image,invalid,self.support,self.g)
        with self.assertRaises(RouteError):extract_section(self.image,self.labels,self.support,self.g,'ZX',5)

    def test_cancelled_index_has_no_completed_success(self):
        cancel=Event();cancel.set()
        with self.assertRaises(Cancelled):section_index(self.g,self.support,cancel)


class DatasetContract(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)/'project'
        self.project,self.ref=fixture(self.root)

    def tearDown(self):
        self.project.close();self.temp.cleanup()

    def test_check_denied_before_any_array_or_file_access(self):
        check=dict(self.project.get('reference',self.ref['id']))
        check['lineage']=dict(check['lineage'],role='CHECK_DEVELOPMENT')
        self.project.put('reference',self.ref['id'],check)
        with patch('czi_route.datasets.file_hash',side_effect=AssertionError('must not read CHECK')),patch('numpy.load',side_effect=AssertionError('must not open CHECK')):
            with self.assertRaises(RouteError) as error:load_reference(self.project,self.ref['id'])
        self.assertEqual(error.exception.code,'CHECK_TRAINING_FORBIDDEN')

    def test_frozen_input_integrity_and_current_sample_firewall(self):
        sample=self.project.get('sample','current');sample['selected'][0]['role']='CHECK_DEVELOPMENT';self.project.put('sample','current',sample)
        with patch('czi_route.datasets.file_hash',side_effect=AssertionError('metadata rejection first')):
            with self.assertRaises(RouteError):load_reference(self.project,self.ref['id'])
        sample['selected'][0]['role']='TRAIN_DEVELOPMENT';self.project.put('sample','current',sample)
        directory=self.root/'references'/'task'/self.ref['id']
        with (directory/'labels.ome.tif').open('ab') as f:f.write(b'corruption')
        with self.assertRaises(RouteError) as error:load_reference(self.project,self.ref['id'])
        self.assertEqual(error.exception.code,'FROZEN_REFERENCE_CHANGED')

    def test_real_io_roundtrip_uses_w_and_preserves_gt_and_history(self):
        before=self.project.db.execute('SELECT state,history,cursor FROM annotation_states WHERE id=?',('task',)).fetchone()
        c=load_reference(self.project,self.ref['id']);self.assertGreater(c.working.min(),699)
        self.assertTrue(c.engineering);self.assertFalse(c.labels.flags.writeable)
        frozen=export_dataset(c,self.root);d=Dataset(self.root/frozen['path'])
        self.assertEqual(frozen['section_count'],1026)
        self.assertEqual(frozen['training_readiness'],'BLOCKED_NORMALIZATION_PROFILE')
        for orientation in ['YX','ZX','ZY']:
            expected=c.section(orientation,1);actual=d.section(orientation,1)
            for k in ['image','labels','global_labels','support']:np.testing.assert_array_equal(getattr(expected,k),getattr(actual,k))
            self.assertEqual(expected.mapping,actual.mapping)
        again=export_dataset(c,self.root);self.assertEqual(again['id'],frozen['id'])
        self.assertEqual(len(list((self.root/'datasets/sections').glob('[!.]*'))),1)
        after=self.project.db.execute('SELECT state,history,cursor FROM annotation_states WHERE id=?',('task',)).fetchone()
        self.assertEqual(before,after)
        pair=c.section('ZX',60,0);dest=Path(self.temp.name)/'pair'
        result=export_pair(pair,dest,engineering_only=True)
        self.assertTrue(result['engineering_only']);self.assertIsNone(result['source_z'])
        np.testing.assert_array_equal(tifffile.imread(dest/'labels_local.ome.tif'),pair.labels)
        self.assertTrue(all(file_hash(dest/n)==h for n,h in result['files'].items()))
        with self.assertRaises(RouteError):export_pair(pair,dest,engineering_only=True)

    def test_cancel_during_export_never_publishes_dataset(self):
        c=load_reference(self.project,self.ref['id']);cancel=Event()
        def progress(n,total,message):cancel.set()
        with self.assertRaises(Cancelled):export_dataset(c,self.root,cancel,progress)
        root=self.root/'datasets/sections'
        self.assertFalse(any((p/'dataset_manifest.json').is_file() for p in root.glob('[!.]*')))
        states=[json.loads((p/'write_state.json').read_text()) for p in root.glob('.writing-*')]
        self.assertEqual(states[0]['state'],'CANCELLED')

    def test_dataset_corruption_and_stale_task_do_not_silently_reuse(self):
        c=load_reference(self.project,self.ref['id']);m=export_dataset(c,self.root)
        with (self.root/m['path']/'valid_support_core.ome.tif').open('ab') as f:f.write(b'broken')
        with self.assertRaises(RouteError):export_dataset(c,self.root)
        task=self.project.get('annotation_task','task');task['stale']=True;self.project.put('annotation_task','task',task)
        with self.assertRaises(RouteError):load_reference(self.project,self.ref['id'])

    def test_single_z_tiff_restores_named_acquired_axis(self):
        with tempfile.TemporaryDirectory() as tmp:
            project,ref=fixture(Path(tmp)/'single',depth=1)
            try:
                c=load_reference(project,ref['id']);self.assertEqual(c.labels.shape,(1,512,512))
                m=export_dataset(c,project.directory);d=Dataset(project.directory/m['path'])
                self.assertEqual(d.section('YX',0).image.shape,(512,512))
            finally:project.close()

    def test_training_inventory_preserves_two_by_three_denominator(self):
        v=training_coverage(self.project)
        self.assertEqual(v['expected_units'],6);self.assertEqual(v['expected_train_sources'],2)
        self.assertEqual(sum(r['state']=='ENGINEERING_REFERENCE_ONLY' for r in v['rows']),1)
        self.assertEqual(sum(r['state']=='MISSING_FROZEN_REFERENCE' for r in v['rows']),5)
        self.assertEqual(v['CHECK_array_access'],'FORBIDDEN')


class SectionDesktopContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        from czi_route.gui import RouteWindow
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)/'project'
        p,self.ref=fixture(self.path);p.close()
        self.window=RouteWindow();self.errors=[];self.window.show_error=self.errors.append
        self.window.set_project(self.path);self.window.show();self.window.tabs.setCurrentIndex(6)
        self.app.processEvents();self.page=self.window.training_page

    def tearDown(self):
        if self.window.worker:
            self.window.cancel_work();self.finish()
        self.window.close();self.app.processEvents();self.temp.cleanup()

    def finish(self):
        from PySide6.QtCore import QEventLoop, QTimer, Qt
        worker = self.window.worker
        if worker is None:
            return
        # Run the real Qt dispatcher. Repeated QTest.qWait calls can starve
        # the Python export thread on a busy runner. The window registered its
        # own completion slot before starting the worker.
        loop = QEventLoop()
        deadline = QTimer(loop)
        deadline.setTimerType(Qt.PreciseTimer)
        deadline.setSingleShot(True)
        deadline.timeout.connect(loop.quit)
        worker.finished.connect(loop.quit, Qt.QueuedConnection)
        deadline.start(10_000)
        # Deliver an already queued completion if the worker finished before
        # we connected. A later completion is handled by the nested loop.
        self.app.processEvents()
        if self.window.worker is not None and deadline.isActive():
            loop.exec()
        deadline.stop()
        self.assertIsNone(self.window.worker, self.window.status.text())

    def test_orientation_and_tile_controls_show_actual_mappings_without_editing(self):
        from PySide6.QtCore import Qt, QPointF
        from PySide6.QtTest import QTest
        self.assertEqual(self.window.tabs.count(),13);self.assertIsNotNone(self.page.context)
        before=self.page.context.labels.copy()
        self.page.orientation.setCurrentText('ZY');self.page.index.setValue(61);self.app.processEvents()
        self.assertEqual(len(self.page.current_section.mapping),2)
        self.assertEqual({m['global_id'] for m in self.page.current_section.mapping},{11})
        point=self.page.view.mapFromScene(QPointF(55,10))
        QTest.mouseClick(self.page.view.viewport(),Qt.LeftButton,pos=point)
        self.page.tile.setCurrentIndex(1);self.app.processEvents()
        self.assertEqual(self.page.current_section.image.shape,(256,256))
        self.assertTrue(np.all(self.page.current_section.support[25:]==0))
        np.testing.assert_array_equal(self.page.context.labels,before)
        self.assertEqual(self.errors,[])

    def test_export_button_commits_real_dataset_and_repeat_preserves_identity(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        def export():
            self.assertTrue(self.page.dataset_button.isEnabled())
            QTest.mouseClick(self.page.dataset_button, Qt.LeftButton)
            self.finish()
            self.assertEqual(self.errors, [])
            records = self.window.project.list('section_dataset')
            self.assertEqual(len(records), 1)
            record = records[0]
            self.assertTrue(record['engineering_only'])
            self.assertEqual(record['section_count'], 1026)
            self.assertIn('1026', self.page.saved.text())
            saved = Dataset(self.path / record['path'])
            self.assertEqual(saved.manifest['id'], record['id'])
            self.assertEqual(saved.manifest['files'], record['files'])
            return record

        first = export()
        self.assertEqual(export(), first)
        jobs = [job for job in self.window.project.list('job')
                if job['operation'] == 'EXPORT_TRAIN_SECTIONS']
        self.assertEqual([job['state'] for job in jobs], ['COMPLETE', 'COMPLETE'])

    def test_empty_project_and_reopen_cannot_retain_an_old_training_image(self):
        other=Path(self.temp.name)/'empty'
        with Project(other,'Empty section test'):pass
        def switch(path):
            previous = self.window
            target = previous.set_project(path)
            self.assertIs(previous.workspace_router.current, target)
            self.assertIsNot(target, previous)
            self.assertIsNone(previous.training_page.context)
            self.assertTrue(previous.training_page.view.image_item.pixmap().isNull())
            self.window = target
            self.page = target.training_page
            self.assertEqual(self.window.project.directory, path.resolve())
            self.window.tabs.setCurrentIndex(6)
            self.app.processEvents()

        switch(other)
        self.assertIsNone(self.page.context);self.assertTrue(self.page.view.image_item.pixmap().isNull())
        self.assertEqual(self.page.references.count(),0);self.assertFalse(self.page.dataset_button.isEnabled())
        self.page.readiness_button.click();self.app.processEvents()
        self.assertNotIn('None',self.page.detail.toPlainText());self.assertIn('зафиксируйте выборку',self.page.detail.toPlainText())
        switch(self.path)
        self.assertIsNotNone(self.page.context);self.assertEqual(self.page.context.reference['id'],self.ref['id'])
        self.assertEqual(self.errors,[])

    def test_flow_overlay_uses_full_section_then_crop_and_clears_on_selection_change(self):
        page=self.page
        page.orientation.setCurrentText('ZY');page.index.setValue(61);self.app.processEvents()
        shape=page.context.geometry.section_shape('ZY')
        flow=np.zeros((2,*shape),np.float32);flow[0,4:20,50:65]=1
        artifact=Path(self.temp.name)/'flow.npz';np.savez(artifact,flow_rc=flow)
        selection={'reference_id':self.ref['id'],'orientation':'ZY','index':60}
        page.accept_flows({'id':'SYNTHETIC','artifact_path':str(artifact),'sha256':file_hash(artifact),'cache_reused':False},selection)
        self.assertTrue(page.view._flow_items)
        page.tile.setCurrentIndex(1);self.app.processEvents()
        cropped=page.flow_for_current();self.assertEqual(cropped.shape,(2,256,256))
        np.testing.assert_array_equal(cropped[:,:shape[0],:256],flow[:,:,:256])
        self.assertFalse(cropped[:,shape[0]:].any())
        page.index.setValue(62);self.app.processEvents()
        self.assertIsNone(page.flow_for_current());self.assertEqual(page.view._flow_items,[])
        page.set_project(None);self.assertIsNone(page.flow_data)
        self.assertEqual(self.errors,[])

    def test_flow_button_resolves_project_settings_before_entering_worker_thread(self):
        from unittest.mock import patch
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        import threading
        main_thread=threading.get_ident();calls=[]
        def compute(python,request,workspace,cancel,progress):
            self.assertNotEqual(threading.get_ident(),main_thread)
            calls.append((python,request))
            with np.load(request['input_path'],allow_pickle=False) as data:shape=data['labels'].shape
            artifact=Path(self.temp.name)/'flow-button.npz'
            np.savez(artifact,flow_rc=np.zeros((2,*shape),np.float32))
            return {'id':'SYNTHETIC_BUTTON_TEST','artifact_path':str(artifact),
                    'sha256':file_hash(artifact),'cache_reused':False}
        with patch('czi_route.process.execute_worker',compute):
            QTest.mouseClick(self.page.flow_button,Qt.LeftButton);self.finish()
        self.assertEqual(len(calls),1);self.assertEqual(calls[0][1]['operation'],'training_flow_targets')
        self.assertEqual(self.window.project.list('job')[-1]['state'],'COMPLETE')
        self.assertEqual(len(self.window.project.list('training_flow_cache')),1)
        self.assertIsNotNone(self.page.flow_data);self.assertEqual(self.errors,[])


class FlowTargetGuards(unittest.TestCase):
    def request(self,path):
        return {'role':'TRAIN_DEVELOPMENT','input_path':str(path),'input_sha256':file_hash(path),
                'lineage':{'role':'TRAIN_DEVELOPMENT','reference_id':'synthetic-fixture',
                           'orientation':'YX','geometry_hash':'synthetic-grid','target':'488_soma'},'engineering_only':True}

    def test_check_and_role_mismatch_are_denied_before_torch_or_array_access(self):
        from czi_route.flow_targets import compute_flow_targets
        for request in [{'role':'CHECK_DEVELOPMENT','lineage':{'role':'CHECK_DEVELOPMENT'}},
                        {'role':'TRAIN_DEVELOPMENT','lineage':{'role':'CHECK_DEVELOPMENT'}}]:
            with self.assertRaises(RouteError) as error:compute_flow_targets(request,Path('/unused'))
            self.assertEqual(error.exception.code,'CHECK_TRAINING_FORBIDDEN')

    def test_unknown_support_and_changed_input_cannot_generate_zero_flow_success(self):
        from czi_route.flow_targets import compute_flow_targets
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'input.npz';np.savez(p,labels=np.zeros((5,5),np.uint32),support=np.zeros((5,5),np.uint8))
            request=self.request(p)
            with self.assertRaises(RouteError) as error:compute_flow_targets(request,Path(tmp)/'worker')
            self.assertEqual(error.exception.code,'UNSUPPORTED_SUPPORT_POLICY')
            request['input_sha256']='bad'
            with self.assertRaises(RouteError) as error:compute_flow_targets(request,Path(tmp)/'worker')
            self.assertEqual(error.exception.code,'FLOW_TARGET_INPUT_CHANGED')

    def test_flow_tiff_pair_has_explicit_basis_scale_and_hashes(self):
        g=SectionGeometry((1,4,5),(2.,1.,1.),(3,))
        section=extract_section(np.ones(g.shape,np.float32),np.ones(g.shape,np.uint32),np.ones(g.shape,np.uint8),g,'YX',0)
        flows=np.zeros((2,4,5),np.float32);flows[0]=1
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'flow-pair';m=export_pair(section,p,engineering_only=True,flow=flows,flow_receipt={'id':'SYNTHETIC_TEST'})
            self.assertEqual(m['flow_basis'],['ROW','COLUMN']);self.assertEqual(m['loss_flow_multiplier'],5)
            np.testing.assert_array_equal(tifffile.imread(p/'flow_row.ome.tif'),flows[0])
            self.assertTrue(all(file_hash(p/n)==h for n,h in m['files'].items()))
