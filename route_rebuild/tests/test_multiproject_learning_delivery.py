"""D04 transport, exposure, missing references and actual Qt route controls."""
import tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
import test_multiproject_learning as helpers
T=helpers.T
from czi_route import experiment_manager as E,learning_run as R,learning_results as O,learning_protocol as P
from czi_route.remote_contracts import read_json,RemoteError,digest
from czi_route.core import atomic_json,file_hash


def settle_monitor(dialog):
    from PySide6.QtWidgets import QApplication
    app=QApplication.instance();deadline=time.monotonic()+20
    while dialog.metadata_task is not None:
        assert time.monotonic()<deadline,'monitor reader did not finish'
        app.processEvents();time.sleep(.01)
    app.processEvents()


class Delivery(unittest.TestCase):
    setUp=helpers.MultiLearning.setUp
    add=helpers.MultiLearning.add
    ids=helpers.MultiLearning.ids
    create=helpers.MultiLearning.create
    run_model=helpers.MultiLearning.run_model

    def test_four_prior_n_plus_new_pool_history_is_not_gradient_replay(self):
        old=[self.add(n,train=1,check=0) for n in range(4)]
        parent,models=self.run_model(old)
        new=self.add(4);root=self.create([new],initializations={T:[models[T]]},auto_check=False)
        p=R.plan(root);self.assertEqual({s['project_id'] for s in p['sources']},{new})
        self.assertEqual(set(p['initializations'][T][0]['ancestry']['biological_units']),{'N0','N1','N2','N3'})
        self.assertTrue(p['initializations'][T][0]['ancestry']['history_known']);self.assertEqual(p['dose'][T]['updates_per_epoch'],18)
        self.assertTrue(p['envelope_closure'][T]);R.execute(root)
        self.assertEqual(set(read_json(root/'targets'/T/'model-card.json')['trained_biological_units']),{'N0','N1','N2','N3','N4'})

    def test_unknown_history_holds_adaptive_and_whole_new_n_folds(self):
        a=self.add(1);b=self.add(2);c=self.add(3)
        v=E.read(self.exp);sources=[v['sources'][s] for s in self.ids([a,b,c])]
        known=dict(history_known=True,source_identities=[s['native_identity'] for s in sources if s['project_id']==a],biological_units=['N1'])
        folds=P.folds(sources,known)
        self.assertTrue(all(len({v['sources'][s]['biological_unit_id'] for s in f['validation']})==1 for f in folds))
        self.assertTrue(all(not set(f['validation'])&set(f['fit']) for f in folds))
        with self.assertRaises(RemoteError) as error:P.folds(sources,dict(known,history_known=False))
        self.assertEqual(error.exception.code,'WAIT_TRAIN_VALIDATION')

    def test_missing_project_CHECK_is_retained_and_new_generation_does_not_change_TRAIN(self):
        a=self.add(1,check=1);root=self.create([a]);R.execute(root);old=R.plan(root);head=read_json(root/'CHECK_HEAD.json')
        b=self.add(2,train=0,check=0)
        O.add_check(root,self.exp,None,project_ids=[a,b]);v=O.collect_checks(root)
        self.assertIsNone(v['expected_rows']);self.assertTrue(v['unknown_rosters']);self.assertFalse(v['numeric_complete'])
        self.assertEqual(R.plan(root),old);self.assertTrue((root/head['file']).is_file())
        from czi_route.learning_jobs import launch_check
        with patch('czi_route.learning_jobs.launch'):
            launch_check(root);deadline=read_json(root/'check-budget.json')['deadline'];launch_check(root)
        self.assertEqual(read_json(root/'check-budget.json')['deadline'],deadline)

    def test_save_failure_preserves_committed_checkpoint_and_exact_resume(self):
        a=self.add(1);root=self.create([a],auto_check=False);stopped={'x':False}
        def progress(**v):
            if v.get('stage')=='FINAL' and v.get('update')==11:stopped['x']=True
        R.execute(root,external_progress=progress,external_intent=lambda:'PAUSED' if stopped['x'] else None)
        path=root/'targets'/T/'state.json';before=read_json(path)
        from czi_route.learning_backend import SyntheticBackend
        with patch.object(SyntheticBackend,'save_checkpoint',side_effect=OSError('injected disk failure')):
            R.control(root,'RUN')
            with self.assertRaises(OSError):R.execute(root)
        self.assertEqual(read_json(path)['stages']['FINAL'],before['stages']['FINAL'])
        R.control(root,'RUN');R.execute(root);self.assertEqual(read_json(root/'targets'/T/'model-card.json')['updates'],1800)

    def test_v2_server_train_XY_CPU3D_lost_reply_and_no_duplicate_jobs(self):
        import test_gpu_next_transfer as network
        from czi_route import learning_remote as S
        a=self.add(1,check=1);b=self.add(2,train=1,check=1);root=self.create([a,b]);anchor=sorted([a,b])[0]
        with network.node(self.root/'server') as (client,store):
            client.import_project(dict(schema='compass.project-snapshot/1',project_id=anchor,title='D04 fixture',biological_n=1,source_revision=0,records=[]))
            project=client.request('GET','/v1/projects/'+anchor);profile=next(p for p in client.snapshot['profiles'] if p['id']=='synthetic-contract')
            provider=lambda:(client,project,profile);request=client.request;lost={'x':True}
            def uncertain(method,path,*args,**kw):
                reply=request(method,path,*args,**kw)
                if method=='POST' and path=='/v1/jobs' and lost['x']:
                    lost['x']=False;raise RemoteError('REMOTE_OUTCOME_UNKNOWN','accepted, reply lost')
                return reply
            client.request=uncertain
            with self.assertRaises(RemoteError):S.drive(root,provider=provider,poll_seconds=.03)
            client.request=request;client.connect();saved=S.drive(root,provider=provider,poll_seconds=.03)
            report=O.read_report(root)
            self.assertEqual(report['state']['state'],'COMPLETE',str(saved['jobs'])+str(report['check_3d']));self.assertEqual(report['check']['completed_rows'],4)
            self.assertEqual(report['check_3d']['completed_rows'],4);self.assertEqual(len(saved['jobs']),5)
            self.assertEqual(sum(j['operation']==S.CHECK3D for j in saved['jobs'].values()),2)
            before={j['id'] for j in client.request('GET','/v1/projects/'+anchor+'/jobs')}
            S.drive(root,provider=provider,poll_seconds=.03)
            self.assertEqual({j['id'] for j in client.request('GET','/v1/projects/'+anchor+'/jobs')},before)

            # A separate L05 CHECK uses the same transport but a different
            # immutable generation and three logical arms. Recover an accepted
            # request without submitting either the training or CHECK twice.
            from czi_route import learning_evaluation as V,learning_evaluation_report as Report
            from czi_route.learning_workflow import check_authority
            from czi_route.learning_jobs import launch_check
            models=read_json(root/'registered-models.json');old_plan=file_hash(root/'plan.json')
            shown=V.preview(root,self.exp,scope='ALL_ACTIVE',assembly=check_authority(root),
                            assembly_mode='OWN_Z',extras={T:[models[T]]})
            selected=V.freeze(root,self.exp,shown);generation=digest(selected)
            with patch('czi_route.learning_jobs.launch'):launch_check(root,maximum_seconds=600)
            budget=read_json(root/'check-budget.json')
            lost['x']=True;client.request=uncertain
            with self.assertRaises(RemoteError) as error:S.drive(root,provider=provider,poll_seconds=.03,phase='CHECK')
            self.assertEqual(error.exception.code,'REMOTE_OUTCOME_UNKNOWN')
            client.request=request;client.connect()
            evaluated=S.drive(root,provider=provider,poll_seconds=.03,phase='CHECK')
            paired=Report.read(root)
            self.assertEqual(paired['state'],'COMPLETE',str(evaluated['jobs']))
            self.assertEqual(paired['completed'],12)
            self.assertEqual(set(k for k,j in evaluated['jobs'].items() if j['operation']==S.CHECK),
                             {'check-'+generation+'-'+s['id'] for s in selected['sources']})
            self.assertEqual(sum(j['operation']==S.CHECK3D for j in evaluated['jobs'].values()),2)
            current={j['id'] for j in client.request('GET','/v1/projects/'+anchor+'/jobs')}
            self.assertEqual(len(current-before),4)
            S.drive(root,provider=provider,poll_seconds=.03,phase='CHECK')
            self.assertEqual({j['id'] for j in client.request('GET','/v1/projects/'+anchor+'/jobs')},current)
            self.assertEqual(read_json(root/'check-budget.json'),budget)
            self.assertEqual(file_hash(root/'plan.json'),old_plan)

    def test_Qt_seven_steps_current_history_CHECK_and_offline_monitor(self):
        from PySide6.QtWidgets import QApplication
        from czi_route.learning_ui import Wizard,RunDialog
        app=QApplication.instance() or QApplication([]);a=self.add(1,check=1);parent,models=self.run_model([a]);b=self.add(2,train=1,check=1)
        w=Wizard(self.exp,self.ids([a,b]),preferred=models);w.show();app.processEvents()
        deadline=time.time()+10
        while w.task and time.time()<deadline:app.processEvents();time.sleep(.01)
        self.assertTrue(w.scope_ready);self.assertEqual(w.steps.count(),7);self.assertTrue(w.start.isEnabled(),w.summary.text())
        w.mode.setCurrentIndex(w.mode.findData('ADAPTIVE'));w.set_pool('NONE')
        for i,row in enumerate(w.pool_rows):
            if row['project_id']==b:w.pool_table.item(i,0).setCheckState(__import__('PySide6.QtCore',fromlist=['Qt']).Qt.Checked)
        self.assertFalse(w.start.isEnabled());self.assertIn('TRAIN',w.summary.text());self.assertIsNone(w.preview_value);self.assertIn('Текущий выбор требует исправления',w.ancestry_view.toPlainText());w.close();app.processEvents()
        O.check(parent);O.report(parent);d=RunDialog(parent);settle_monitor(d)
        self.assertIn('Новый запуск',d.new_button.text());self.assertIn('этот запуск',d.resume.text());self.assertTrue(d.check_scope_button.isEnabled())
        self.assertNotIn('Не удалось',d.status.text());self.assertIn('по биологическим',d.macro_view.toPlainText())
        d.close();app.processEvents()

    def test_negative_TRAIN_is_sampled_and_missing_validation_is_not_plateau(self):
        import numpy as np
        from collections import Counter
        from czi_route import learning_data as D
        a=self.add(1);v=E.read(self.exp);project=v['projects'][a]
        shape=(3,8,8);truth=np.zeros(shape,np.uint32)
        source=D.write_source(self.exp,project,'TRAIN_NEGATIVE',T,'TRAIN',np.zeros(shape,np.float32),truth,np.ones(shape,np.uint8),
            geometry=dict(source_z=[0,1,2],spacing_zyx_um=[1.,.5,.5]),native_identity=digest(dict(negative=a)),
            provenance=dict(fixture=True,volume_IDs_confirmed=True),environment='SYNTHETIC')
        E.add_sources(self.exp,[source]);root=self.create([a],auto_check=False);p=R.plan(root)
        self.assertEqual(len(p['sources']),3);self.assertEqual(sum(not s['positive_reference'] for s in p['sources']),1)
        seen=Counter();R.execute(root,external_progress=lambda **v:None)
        rows=read_json(root/'dataset/dataset.json')['targets'][T]
        for update in range(18):seen[P.sample(rows,[s['id'] for s in p['sources']],'XY',42,update,recipe=p['recipe'])[0]['source']]+=1
        self.assertEqual(set(seen.values()),{6})
        with self.assertRaises(RemoteError):P.aggregate({},p['sources'])

    def test_launch_unknown_is_reconciled_not_replayed(self):
        import subprocess
        from czi_route.learning_dispatch import dispatch
        root=self.root/'dispatch';root.mkdir();active=dict(unit='compass-learning-fixture-s1',system=False,operation='TRAIN')
        with patch('czi_route.learning_dispatch.subprocess.run',side_effect=subprocess.TimeoutExpired('systemd-run',30)):
            with self.assertRaises(RemoteError):dispatch(root,['systemd-run','--unit=compass-learning-fixture-s1'],active,{})
        with patch('czi_route.learning_dispatch.service',return_value=None),patch('czi_route.learning_dispatch.subprocess.run') as run:
            with self.assertRaises(RemoteError):dispatch(root,['different'],dict(active,unit='compass-learning-fixture-s2'),{})
            run.assert_not_called()
        with patch('czi_route.learning_dispatch.service',return_value=False),patch('czi_route.learning_dispatch.subprocess.run',return_value=subprocess.CompletedProcess([],0,'','')) as run:
            dispatch(root,['different'],dict(active,unit='compass-learning-fixture-s2'),{});self.assertEqual(run.call_count,1)

    def test_real_tensor_optimizer_RNG_sampler_full_state_restore(self):
        # Genuine torch tensors exercise the production checkpoint mechanism;
        # the tiny fixture is not a Cellpose qualification or a model output.
        import torch
        from types import SimpleNamespace
        from czi_route.learning_backend import FullBackend
        data=self.root/'tensor-data';data.mkdir();atomic_json(data/'dataset.json',dict(targets={T:[]}))
        base=self.root/'initial.pt';torch.save(dict(fixture=True),base);runtime=dict(device='cpu',fixture='TENSOR_MECHANISM_ONLY')
        def load(*_):return SimpleNamespace(net=torch.nn.Linear(2,1),device=torch.device('cpu'))
        with patch.object(FullBackend,'_load',side_effect=load):
            b=FullBackend(base,file_hash(base),self.root,data,T,'XY',runtime,recipe=P.MULTIPROJECT_RECIPE)
            b.open('FINAL',None,42,'a'*64);self.assertFalse(b.optimizer.state)
            # The durable update counter must match actual optimizer steps.
            for _ in range(19):
                b.optimizer.zero_grad(set_to_none=True)
                loss=b.model.net(torch.ones(1,2)).sum();loss.backward();b.optimizer.step()
            b.loaded_update=19
            metadata=dict(schema='compass.learning-full-state/1',plan_sha256='a'*64,fold='FINAL',seed=42,runtime=runtime,
                initial_sha256=file_hash(base),update=19,sampler=P.MULTIPROJECT_RECIPE['sampler'],recipe_sha256=digest(P.MULTIPROJECT_RECIPE))
            state=self.root/'state.pt';b.save_checkpoint(state,metadata);params={k:v.clone() for k,v in b.model.net.state_dict().items()}
            expected=torch.rand(8);b.open('FINAL',state,42,'a'*64)
            self.assertEqual(b.loaded_update,19);self.assertTrue(b.optimizer.state);self.assertTrue(torch.equal(torch.rand(8),expected))
            self.assertTrue(all(torch.equal(v,params[k]) for k,v in b.model.net.state_dict().items()));b.close()

    def test_saved_pause_refreshes_CHECK_after_models_are_registered(self):
        a=self.add(1,check=1);root=self.create([a]);requested={'x':False}
        def progress(**v):
            if v.get('stage')=='FINAL_MODEL_READY':requested['x']=True
        state=R.execute(root,external_progress=progress,external_intent=lambda:'PAUSED' if requested['x'] else None)
        self.assertEqual(state['state'],'PAUSED');self.assertTrue((root/'targets'/T/'model-commit.json').exists())
        self.assertNotIn('WAIT_MODEL',{r['state'] for r in O.latest_check(root)['missing']})
        self.assertEqual(read_json(root/'targets'/T/'state.json')['stages']['FINAL']['update'],1800)

    def test_AddProject_uses_review_snapshot_while_typing(self):
        from PySide6.QtWidgets import QApplication
        from czi_route.experiment_manager_ui import AddProject
        app=QApplication.instance() or QApplication([]);self.add(1);value=E.read(self.exp)
        dialog=AddProject(experiment=self.exp,snapshot=value)
        with patch('czi_route.experiment_manager_ui.E.read',side_effect=AssertionError('GUI reread during typing')):
            dialog.bio.setText('NEW-B');dialog.directory.setText(str(self.root/'P1'));dialog.update_options();app.processEvents()
        self.assertNotIn('reread',dialog.feedback.text());dialog.close();app.processEvents()

    def test_final_3D_progress_uses_committed_units_and_summary_keeps_scroll(self):
        from PySide6.QtWidgets import QApplication
        from czi_route.learning_ui import RunDialog
        from czi_route.learning_viewer import Viewer,load_rows
        from czi_route.learning_check3d import latest
        app=QApplication.instance() or QApplication([]);a=self.add(1,check=2);root=self.create([a]);R.execute(root)
        d=RunDialog(root);d.show();settle_monitor(d)
        self.assertIn('CHECK · 3D',d.compute.format());self.assertEqual(d.compute.value(),d.compute.maximum())
        self.assertEqual(d.progress_table.item(0,3).text(),'4 / 4')
        d.tabs.setCurrentWidget(d.macro_view);app.processEvents();scroll=d.macro_view.verticalScrollBar();scroll.setValue(scroll.maximum());position=scroll.value()
        d.refresh();settle_monitor(d);self.assertEqual(scroll.value(),position)
        rows=latest(root)['rows'][:2];view=Viewer(root,rows,prepared=load_rows(root,rows));view.show();app.processEvents()
        self.assertIn('Объёмный CHECK',view.windowTitle());self.assertLessEqual(view.width(),1340)
        view.close();d.close();app.processEvents()

if __name__=='__main__':unittest.main()
