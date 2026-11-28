"""Actual CPU synthetic whole-route qualification, with no real source arrays."""
import argparse,contextlib,copy,json,os,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch

parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text('{"state":"RUNNING"}')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import numpy as np
import torch
from czi_route.core import RouteError,file_hash,atomic_json
from czi_route.synthetic_route import (create_route,execute_route,miniature_model,predict_volume,
                                     tensor_identity,_json,code_hashes)
from czi_route.synthetic_3d import normalized_core
from czi_route.training_runtime import control_run,load_checkpoint

measurements={};torch.set_num_threads(1)
if torch.get_num_interop_threads()!=1:torch.set_num_interop_threads(1)

def nested_equal(test,a,b):
    if isinstance(a,torch.Tensor):test.assertTrue(torch.equal(a,b))
    elif isinstance(a,dict):
        test.assertEqual(set(a),set(b))
        for k in a:nested_equal(test,a[k],b[k])
    elif isinstance(a,(tuple,list)):
        test.assertEqual(len(a),len(b))
        for x,y in zip(a,b):nested_equal(test,x,y)
    else:test.assertEqual(a,b)

def saved(directory):
    status=_json(directory/'run.json');pointer=_json(directory/'latest.json')
    return load_checkpoint(directory,file_hash(directory/'plan.json'),pointer['runtime'])


class WholeRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory();cls.root=Path(cls.tmp.name)
        cls.full=create_route(cls.root,cycles=2,wall_seconds=1800)
        cls.full_result=execute_route({'run_directory':str(cls.full)})
        cls.report=_json(cls.full/'report.json')
        measurements['complete_run']={'state':cls.full_result['state'],'updates':cls.full_result['updates'],
                                     'selection':cls.report['selection'],'application':cls.report['application']}

    @classmethod
    def tearDownClass(cls):cls.tmp.cleanup()

    def test_actual_gradients_full_3D_pairs_and_saved_model_application(self):
        self.assertEqual(self.full_result['state'],'COMPLETE')
        r=self.report;self.assertEqual(len(r['validation_events']),2)
        self.assertTrue(r['final_training']['weights_changed'])
        self.assertTrue(r['final_training']['base_loaded_from_saved_file'])
        self.assertEqual(r['final_training']['fresh_base_file_sha256'],file_hash(self.full/'base.pt'))
        self.assertEqual(r['final_training']['optimizer_initial_state_entries'],0)
        self.assertEqual(r['final_training']['fresh_base_tensor_sha256'],r['final_training']['initial_final_tensor_sha256'])
        self.assertNotEqual(r['final_training']['model_tensor_sha256'],r['final_training']['fresh_base_tensor_sha256'])
        self.assertTrue(r['application']['model_loaded_from_saved_file'])
        self.assertEqual(r['application']['model_tensor_sha256'],r['final_training']['model_tensor_sha256'])
        self.assertTrue(all(d['effective_batch']==(6 if d['model']=='FINAL' else 3) for d in r['diagnostics']))
        self.assertTrue(all(d['gradient_sources']==['SYNTH_A'] for d in r['diagnostics'] if d['model']=='A_to_B'))
        self.assertTrue(all(d['gradient_sources']==['SYNTH_B'] for d in r['diagnostics'] if d['model']=='B_to_A'))
        self.assertTrue(all(set(d['gradient_sources'])=={'SYNTH_A','SYNTH_B'} for d in r['diagnostics'] if d['model']=='FINAL'))
        for e in r['validation_events']:
            self.assertEqual(e['space'],'ACQUIRED_CORE_3D')
            for row in e['folds'].values():
                self.assertEqual(row['shape_zyx'],[9,32,32]);self.assertEqual(row['positive_instances'],2)
                self.assertNotEqual(row['gradient_source'],row['validation_source'])
        model=torch.load(self.full/'final_model.pt',map_location='cpu',weights_only=True)
        net=miniature_model();net.load_state_dict(model['model'])
        with np.load(self.full/'SYNTH_APPLY.npz',allow_pickle=False) as a:v={n:a[n] for n in a.files}
        logits,labels=predict_volume(net,normalized_core(v,True)[0])
        with np.load(self.full/'application.npz',allow_pickle=False) as a:
            np.testing.assert_array_equal(a['labels'],labels);np.testing.assert_array_equal(a['logits'],logits)
        for name,digest in r['artifacts'].items():self.assertEqual(file_hash(self.full/name),digest)
        self.assertFalse(r['scientific_model_C']);self.assertFalse(r['real_annotation_access'])

    def test_full_state_pause_resume_matches_uninterrupted_bitwise(self):
        resumed=create_route(self.root,cycles=2,wall_seconds=1800)
        stopped=False
        def pause(completed,total,message):
            nonlocal stopped
            if not stopped and message.startswith('FINAL:') and completed>=8:
                stopped=True;control_run(resumed,'PAUSE')
        r=execute_route({'run_directory':str(resumed)},pause)
        self.assertEqual(r['state'],'PAUSED');self.assertEqual(r['phase'],'FINAL')
        # A stale journal is not authoritative for model/counters or phase.
        journal=_json(resumed/'run.json');journal['updates']={'FINAL':999999};atomic_json(resumed/'run.json',journal)
        control_run(resumed,'RUN');done=execute_route({'run_directory':str(resumed)})
        self.assertEqual(done['state'],'COMPLETE')
        a=saved(self.full);b=saved(resumed)
        for field in ['models','optimizers','samplers','torch_rng']:nested_equal(self,a[field],b[field])
        for field in ['baseline','events','diagnostics','selection','final_training','application']:
            # Applied file SHA includes each plan's identity; tensor/metric equality is authoritative.
            if field=='application':
                aa=copy.deepcopy(a['workflow'][field]);bb=copy.deepcopy(b['workflow'][field])
                aa.pop('model_file_sha256');bb.pop('model_file_sha256');self.assertEqual(aa,bb)
            else:self.assertEqual(a['workflow'][field],b['workflow'][field])
        measurements['resume_bitwise_equal']=True

    def test_replaced_data_plus_manifest_cannot_override_checkpoint_identity(self):
        directory=create_route(self.root,cycles=1)
        def pause(c,t,m):
            if m.endswith('BASELINE'):control_run(directory,'PAUSE')
        self.assertEqual(execute_route({'run_directory':str(directory)},pause)['state'],'PAUSED')
        manifest=_json(directory/'dataset.json');path=directory/'SYNTH_A.npz';path.write_bytes(path.read_bytes()+b'replaced')
        manifest['sources']['SYNTH_A']['sha256']=file_hash(path);atomic_json(directory/'dataset.json',manifest)
        control_run(directory,'RUN')
        with self.assertRaises(RouteError) as e:execute_route({'run_directory':str(directory)})
        self.assertEqual(e.exception.code,'RECOVERY_BLOCKED')

    def test_checkpoint_corruption_is_blocked_before_tensor_load(self):
        directory=create_route(self.root,cycles=1);control_run(directory,'PAUSE')
        execute_route({'run_directory':str(directory)})
        path=directory/_json(directory/'latest.json')['path'];path.write_bytes(path.read_bytes()+b'corrupt')
        control_run(directory,'RUN')
        with self.assertRaises(RouteError) as e:execute_route({'run_directory':str(directory)})
        self.assertEqual(e.exception.code,'RECOVERY_BLOCKED')

    def test_base_artifact_is_bound_to_immutable_checkpoint(self):
        directory=create_route(self.root,cycles=1);control_run(directory,'PAUSE')
        execute_route({'run_directory':str(directory)})
        path=directory/'base.pt';path.write_bytes(path.read_bytes()+b'changed')
        control_run(directory,'RUN')
        with self.assertRaises(RouteError) as e:execute_route({'run_directory':str(directory)})
        self.assertEqual(e.exception.code,'RECOVERY_BLOCKED')

    def test_cancel_at_last_report_stage_cannot_become_success(self):
        directory=create_route(self.root,cycles=1)
        def cancel(c,t,m):
            if m.endswith('REPORT'):control_run(directory,'CANCEL')
        r=execute_route({'run_directory':str(directory)},cancel)
        self.assertEqual(r['state'],'CANCELLED')
        with self.assertRaises(RouteError):control_run(directory,'RUN')
        self.assertEqual(execute_route({'run_directory':str(directory)})['state'],'CANCELLED')

    def test_absolute_deadline_includes_pause(self):
        directory=create_route(self.root,cycles=1,wall_seconds=1)
        deadline=_json(directory/'plan.json')['deadline_unix']
        with patch('czi_route.synthetic_route.time.time',return_value=deadline+1):
            r=execute_route({'run_directory':str(directory)})
        self.assertEqual(r['state'],'LIMIT_WALL_TIME');self.assertFalse((directory/'SYNTH_A.npz').exists())


args.output.parent.mkdir(parents=True,exist_ok=True)
with args.output.with_suffix('.log').open('w') as stream,contextlib.redirect_stdout(stream),contextlib.redirect_stderr(stream):
    result=unittest.TextTestRunner(stream=stream,verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(WholeRoute))
receipt={'state':'COMPLETE','success':result.wasSuccessful(),'tests':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),
         'measurements':measurements,'code_sha256':code_hashes(),'scope':'SYNTHETIC_ENGINEERING_ONLY',
         'real_annotations_used':False,'actual_PyTorch_execution':True,'interactive_gui_acceptance':False,
         'scientific_model_C':False,'torch_version':torch.__version__}
args.output.write_text(json.dumps(receipt,indent=2));raise SystemExit(0 if result.wasSuccessful() else 1)
