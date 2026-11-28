import copy,tempfile,unittest
from pathlib import Path
import numpy as np

from czi_route.core import RouteError
from czi_route.synthetic_3d import phantom,normalized_core,instance_metrics,select_dose
from czi_route.synthetic_route import create_route


class SyntheticGeometryAndMetrics(unittest.TestCase):
    def test_phantom_is_deterministic_3D_and_different_sources_differ(self):
        a=phantom(42);b=phantom(42);c=phantom(143)
        np.testing.assert_array_equal(a['W'],b['W']);self.assertFalse(np.array_equal(a['W'],c['W']))
        self.assertEqual(a['labels'].dtype,np.uint32)
        self.assertEqual(set(np.unique(a['labels'])),{0,1,2})
        self.assertGreater(sum((a['labels'][z]==1).any() for z in range(13)),1)
        self.assertTrue(a['support'].all())

    def test_core_halo_bounds_are_per_stack_global_and_clip_is_explicit(self):
        volume=phantom(42);before=volume['W'].copy()
        a,profile=normalized_core(volume,True);b,other=normalized_core(volume,False)
        self.assertEqual(a.shape,(9,32,32));self.assertTrue(np.all((a>=0)&(a<=1)))
        lo,hi=np.percentile(before.astype(np.float64),[1,99.8],method='linear')
        np.testing.assert_allclose(b,((before.astype(np.float64)-lo)/(hi-lo))[2:11],rtol=1e-7,atol=1e-7)
        self.assertNotEqual(lo,normalized_core(phantom(143),True)[1]['P1'])
        self.assertEqual(profile['observed_normalization_source_z'],list(range(13)))
        self.assertFalse(other['clip']);np.testing.assert_array_equal(before,volume['W'])

    def test_perfect_sparse_ids_and_3D_split_are_instance_metrics(self):
        truth=phantom(42)['labels'][2:11];support=np.ones(truth.shape,np.uint8)
        pred=truth.astype(np.uint64)*1000000000
        perfect=instance_metrics(truth,pred,support)
        self.assertEqual(perfect['AP50'],1);self.assertEqual(perfect['AP75'],1)
        # Two fragments separated only in Z must not masquerade as two correct objects.
        pred=truth.copy();pred[4:][pred[4:]==1]=3
        r=instance_metrics(truth,pred,support)
        self.assertLess(r['AP50'],1);self.assertEqual(r['predicted_instances'],3)

    def test_merge_missing_prediction_and_valid_empty_have_distinct_denominators(self):
        truth=phantom(42)['labels'][2:11];support=np.ones(truth.shape,np.uint8)
        empty=np.zeros_like(truth)
        miss=instance_metrics(truth,empty,support)
        self.assertEqual(miss['AP50'],0);self.assertEqual(miss['counts']['AP50']['FN'],2)
        valid_empty=instance_metrics(empty,empty,support)
        self.assertIsNone(valid_empty['AP50']);self.assertEqual(valid_empty['state'],'VALID_EMPTY')
        false_positive=instance_metrics(empty,truth,support)
        self.assertEqual(false_positive['AP50'],0);self.assertEqual(false_positive['counts']['AP50']['FP'],2)
        merged=instance_metrics(truth,(truth>0).astype(np.uint32),support)
        self.assertLess(merged['AP50'],1)

    def test_unknown_2D_negative_and_empty_domain_are_rejected(self):
        t=np.ones((2,3,4),np.uint32);s=np.ones(t.shape,np.uint8);s[0,0,0]=0
        with self.assertRaises(RouteError) as e:instance_metrics(t,t,s)
        self.assertEqual(e.exception.code,'UNSUPPORTED_SUPPORT_POLICY')
        for a in [np.ones((3,4),np.uint32),np.zeros((0,3,4),np.uint32),-np.ones((2,3,4),np.int32)]:
            with self.assertRaises(RouteError):instance_metrics(a,a,np.ones_like(a))

    def test_bounded_selection_uses_both_heldout_3D_metrics_and_not_loss(self):
        baseline={s:{'AP50':0.,'AP75':0.} for s in ('SYNTH_A','SYNTH_B')}
        events=[]
        for cycle,score in enumerate([.5,.504,.5],1):
            events.append({'id':str(cycle),'cycle':cycle,'updates':32*cycle,'score':score,'space':'ACQUIRED_CORE_3D',
                'folds':{f:{'role':'DEMO_TRAIN','validation_source':v,'AP50':score,'AP75':score,'positive_instances':2}
                         for f,v in [('A_to_B','SYNTH_B'),('B_to_A','SYNTH_A')]}})
        selected=select_dose(events,baseline)
        self.assertEqual(selected['cycle'],1);self.assertEqual(selected['state'],'INNER_GAIN')
        self.assertFalse(selected['APPLY_used_for_selection']);self.assertFalse(selected['scientific_model_C_allowed'])
        events[0]['folds']['A_to_B']['role']='CHECK'
        with self.assertRaises(RouteError):select_dose(events,baseline)

    def test_explicit_no_gain_keeps_final_rehearsal_separate_from_scientific_C(self):
        baseline={s:{'AP50':1.,'AP75':1.} for s in ('SYNTH_A','SYNTH_B')}
        event={'id':'1','cycle':1,'updates':32,'score':1.,'space':'ACQUIRED_CORE_3D',
               'folds':{f:{'role':'DEMO_TRAIN','validation_source':v,'AP50':1.,'AP75':1.,'positive_instances':2}
                         for f,v in [('A_to_B','SYNTH_B'),('B_to_A','SYNTH_A')]}}
        result=select_dose([event],baseline)
        self.assertEqual(result['state'],'NO_INNER_GAIN');self.assertEqual(result['final_purpose'],'ENGINEERING_REHEARSAL')

    def test_create_route_requires_no_sample_or_human_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=create_route(Path(tmp),clip=False);b=create_route(Path(tmp),clip=True)
            self.assertNotEqual(a,b);self.assertTrue((a/'control.json').exists())
            with self.assertRaises(RouteError):create_route(Path(tmp),clip=None)


class SyntheticGuiBoundary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app=QApplication.instance() or QApplication([])

    def test_empty_project_can_offer_synthetic_route_and_switch_clears_report(self):
        from czi_route.project import Project
        from czi_route.finetune_ui import FinetunePage
        with tempfile.TemporaryDirectory() as tmp:
            with Project(Path(tmp)/'one',title='Synthetic QA') as p,Project(Path(tmp)/'two',title='Empty') as q:
                page=FinetunePage({'488_soma':'AF488'});page.set_project(p)
                self.assertTrue(page.synthetic.start.isEnabled());self.assertIsNone(page.plan)
                page.synthetic.report.setHtml('OLD_SYNTHETIC_RESULT');page.synthetic.summary.setText('OLD')
                page.synthetic.table.setRowCount(3);page.set_project(q)
                self.assertNotIn('OLD',page.synthetic.report.toPlainText());self.assertEqual(page.synthetic.table.rowCount(),0)
                page.set_project(None);self.assertFalse(page.synthetic.start.isEnabled());page.deleteLater()

    def test_polling_does_not_reset_detail_scroll_and_new_run_clears_old_report(self):
        from czi_route.project import Project
        from czi_route.synthetic_ui import SyntheticRoutePage
        with tempfile.TemporaryDirectory() as tmp:
            with Project(Path(tmp)/'project',title='Synthetic QA') as p:
                a=create_route(p.directory);b=create_route(p.directory)
                p.put('synthetic_route',a.name,{'id':a.name,'path':str(a.relative_to(p.directory)),'created_at':'1'})
                page=SyntheticRoutePage(lambda:{'seed':42,'microbatch':1,'threads':1});page.set_project(p)
                page.resize(900,600);page.detail.setMaximumHeight(65);page.show();self.app.processEvents()
                bar=page.detail.verticalScrollBar();bar.setValue(bar.maximum());old=bar.value()
                self.assertGreater(old,0);page.refresh();self.assertEqual(bar.value(),old)
                page.report.setHtml('OLD_MODEL_RESULT')
                p.put('synthetic_route',b.name,{'id':b.name,'path':str(b.relative_to(p.directory)),'created_at':'2'})
                page.active_run=str(b.relative_to(p.directory));page.refresh_runs()
                self.assertNotIn('OLD_MODEL_RESULT',page.report.toPlainText());page.close();page.deleteLater()
