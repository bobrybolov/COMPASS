"""D04 numerical and workflow controls; synthetic engineering, not Cellpose."""
import copy,tempfile,unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch
import numpy as np
from czi_route import experiment_manager as E,learning_data as D,learning_run as R,learning_results as O
from czi_route import learning_protocol as P,learning_models as M,learning_check3d as C3
from czi_route import learning_backend  # Load the alias before installing the read firewall.
from czi_route.learning_check_metrics import summarize,evaluate
from czi_route.core import TARGETS,atomic_json,file_hash
from czi_route.remote_contracts import read_json,RemoteError,digest
from czi_route.project import Project

T=TARGETS[0]


class MultiLearning(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.exp=self.root/'experiment'
        E.create(self.exp,'D04',managed=True)
    def add(self,n,*,train=2,check=4,targets=(T,)):
        path=self.root/('P'+str(n));p=Project(path,'P'+str(n));pid=p.meta('id');p.close();E.add_project(self.exp,path,'N'+str(n),environment='SYNTHETIC')
        D.synthetic(self.exp,pid,selected=targets,train=train,check=check,size=8);return pid
    def ids(self,pids,role='TRAIN'):
        return sorted(s['id'] for s in E.latest_sources(E.read(self.exp)) if s['project_id'] in pids and s['role']==role)
    def create(self,pids,targets=(T,),**kw):return R.create(self.exp,self.root/'runs',self.ids(pids),targets,model_engine='ANALYTICAL',workflow_version=2,**kw)
    def run_model(self,pids,**kw):
        root=self.create(pids,auto_check=False,**kw);R.execute(root);return root,read_json(root/'registered-models.json')

    def test_equal_n_and_continuous_residual_schedule_L01(self):
        a=self.add(1,train=1);b=self.add(2,train=2);v=E.read(self.exp);src=[v['sources'][s] for s in self.ids([a,b])]
        dose=P.dose(src,'XY',recipe=P.MULTIPROJECT_RECIPE);self.assertEqual(dose['updates_per_epoch'],36);self.assertEqual(dose['fixed100_updates'],3600)
        self.assertEqual(sorted(dose['source_shares'].values()),[.25,.25,.5])
        c=self.add(3,train=8,check=0);v=E.read(self.exp);src=[v['sources'][s] for s in self.ids([c])]
        rows=[dict(source=s['id'],biological_unit_id=s['biological_unit_id'],id=s['id']+':z0') for s in src]
        ids=[s['id'] for s in src];visits=Counter()
        for update in range(1800):
            row=P.sample(rows,ids,'XY',42,update,recipe=P.MULTIPROJECT_RECIPE)[0];visits[row['source']]+=1
            if update<36:self.assertEqual(row,P.sample(rows[::-1],ids[::-1],'XY',42,update,recipe=P.MULTIPROJECT_RECIPE)[0])
        self.assertEqual(set(visits.values()),{225})

    def test_macro_L02_missing_and_undefined_do_not_narrow_roster(self):
        roster=[dict(project_id='A',biological_unit_id='A',scene_id=str(i),source_id='a'+str(i),target=T,variant='CHILD') for i in range(4)]
        roster.append(dict(project_id='B',biological_unit_id='B',scene_id='0',source_id='b',target=T,variant='CHILD'))
        rows=[dict(r,unit_file=r['source_id'],metrics=dict(AP50=0. if r['project_id']=='A' else 1.,AP75=0. if r['project_id']=='A' else 1.)) for r in roster]
        score=summarize(rows,roster)['groups'][0]['metrics']['AP50'];self.assertEqual(score['full_mean'],.5)
        partial=summarize(rows[1:],roster)['groups'][0]['metrics']['AP50'];self.assertIsNone(partial['full_mean']);self.assertEqual(partial['available_mean'],.5)
        rows[0]['metrics']['AP50']=None;self.assertIsNone(summarize(rows,roster)['groups'][0]['metrics']['AP50']['full_mean'])

    def test_metric_empty_v2_is_versioned_not_legacy_zero(self):
        truth=np.zeros((2,8,8),np.uint32);support=np.ones_like(truth,np.uint8);pred=truth.copy()
        for route in ('XY','ORTHOGONAL'):
            metric=evaluate(truth,pred,support,[2.,.5,.5],route);self.assertIsNone(metric['AP50']);self.assertEqual(metric['metrics']['AP50']['reason'],'UNDEFINED_EMPTY_MATCHING')
            pred[0,2:4,2:4]=1;metric=evaluate(truth,pred,support,[2.,.5,.5],route);self.assertEqual(metric['AP50'],0.);pred[:]=0

    def test_v2_BASE_has_two_arms_and_automatic_frozen_3D_CHECK(self):
        a=self.add(1);root=self.create([a]);state=R.execute(root);self.assertEqual(state['state'],'COMPLETE')
        check=O.latest_check(root);volume=C3.latest(root)
        self.assertEqual(check['expected_rows'],8);self.assertEqual(check['completed_rows'],8);self.assertEqual(volume['completed_rows'],8)
        self.assertEqual({r['variant'] for r in check['rows']},{'BASE','CHILD'});self.assertTrue(check['numeric_complete'])
        for branch in (check,volume):self.assertEqual(branch['summary']['groups'][1]['metrics']['AP50']['full_mean'],1.)
        O.report(root);O.read_report(root)

    def test_two_n_three_channels_parent_child_yield_72_units_each_branch(self):
        a=self.add(1,targets=TARGETS);parent,models=self.run_model([a],targets=TARGETS)
        b=self.add(2,targets=TARGETS);root=self.create([a,b],targets=TARGETS,initializations={t:[models[t]] for t in TARGETS})
        R.execute(root)
        for check in (O.latest_check(root),C3.latest(root)):
            self.assertEqual(check['expected_rows'],72);self.assertEqual(check['completed_rows'],72)
            self.assertEqual({r['biological_unit_id'] for r in check['rows']},{'N1','N2'})
            self.assertEqual({r['variant'] for r in check['rows']},{'BASE','PARENT','CHILD'})
        for t in TARGETS:self.assertEqual(M.accept(root/'targets'/t,R.plan(root))['updates'],3600)

    def test_CHECK_change_and_source_permutation_leave_training_policy_unchanged(self):
        a=self.add(1);b=self.add(2,train=0,check=1)
        r1=self.create([a],mode='ADAPTIVE',check_scope='EXPLICIT_PROJECTS',check_projects=[a],auto_check=False)
        r2=R.create(self.exp,self.root/'runs',self.ids([a])[::-1],[T],model_engine='ANALYTICAL',workflow_version=2,mode='ADAPTIVE',
                    check_scope='EXPLICIT_PROJECTS',check_projects=[b],auto_check=False)
        self.assertEqual(R.plan(r1)['training_signature'],R.plan(r2)['training_signature']);self.assertEqual(R.plan(r1)['folds'],R.plan(r2)['folds'])
        arrays=D.arrays;reads=[]
        def training_only(root,source,*args,**kw):
            reads.append(source['role']);self.assertEqual(source['role'],'TRAIN');return arrays(root,source,*args,**kw)
        with patch('czi_route.learning_data.arrays',side_effect=training_only),patch('czi_route.learning_backend.arrays',side_effect=training_only):
            R.execute(r1);R.execute(r2)
        self.assertTrue(reads);self.assertNotIn('CHECK',reads)
        self.assertEqual(file_hash(r1/'targets'/T/'last_model.pt'),file_hash(r2/'targets'/T/'last_model.pt'))
        self.assertEqual(read_json(r1/'targets'/T/'selection.json'),read_json(r2/'targets'/T/'selection.json'))

    def test_pause_resume_runtime_pool_and_checkpoint_identity(self):
        a=self.add(1);root=self.create([a],auto_check=False);pause={'yes':False}
        def progress(**v):
            if v.get('stage')=='FINAL' and v.get('update')==13:pause['yes']=True
        self.assertEqual(R.execute(root,external_progress=progress,external_intent=lambda:'PAUSED' if pause['yes'] else None)['state'],'PAUSED')
        self.assertEqual(read_json(root/'targets'/T/'state.json')['stages']['FINAL']['update'],13);deadline=R.budget(root)['deadline']
        b=self.add(2);R.control(root,'RUN');R.execute(root);self.assertEqual(R.budget(root)['deadline'],deadline)
        history=[read_json(p)['update'] for p in (root/'targets'/T/'checkpoint-history').glob('FINAL-*.json')]
        self.assertTrue({13,*range(180,1801,180)}<=set(history));old=R.plan(root)
        new=self.create([a,b],auto_check=False);self.assertNotEqual(R.plan(new)['run_id'],old['run_id']);self.assertEqual(old['dose'][T]['fixed100_updates'],1800)
        p=read_json(root/'plan.json');p['seed']+=1;atomic_json(root/'plan.json',p)
        with self.assertRaises(RemoteError):R.plan(root)

    def test_single_new_TRAIN_holds_adaptive_and_fixed_keeps_full_dose(self):
        a=self.add(1);parent,models=self.run_model([a]);b=self.add(2,train=1)
        with self.assertRaises(RemoteError) as error:self.create([b],mode='ADAPTIVE',initializations={T:[models[T]]},auto_check=False)
        self.assertEqual(error.exception.code,'WAIT_TRAIN_VALIDATION')
        fixed=self.create([b],initializations={T:[models[T]]},auto_check=False);R.execute(fixed)
        self.assertEqual(M.accept(fixed/'targets'/T,R.plan(fixed))['epochs'],100)

if __name__=='__main__':unittest.main()
