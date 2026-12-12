"""D05 biological scope, original fields, closed return and idempotent resume."""
import tempfile,unittest,copy,zipfile,json
from pathlib import Path
from unittest.mock import patch
import numpy as np
import test_multiproject_learning as helpers
from czi_route import experiment_manager as E,learning_run as R,learning_application as A,learning_application_return as B
from czi_route import learning_common as C,learning_models as M
from czi_route.core import TARGETS,atomic_json,file_hash
from czi_route.remote_contracts import read_json,RemoteError,digest
from czi_route.server.control import Boundary
T=TARGETS[0]


class Application(unittest.TestCase):
    setUp=helpers.MultiLearning.setUp
    add=helpers.MultiLearning.add
    ids=helpers.MultiLearning.ids
    create=helpers.MultiLearning.create
    run_model=helpers.MultiLearning.run_model

    def fixture(self,*,targets=(T,),two=True):
        pids=[self.add(1,targets=targets)]
        if two:pids.append(self.add(2,targets=targets))
        run,models=self.run_model(pids,targets=targets)
        return pids,run,models

    def app(self,pids,models,**kw):return A.create(self.exp,self.root/'applications',pids,models,**kw)

    def test_full_roster_generation_and_original_W_fields_roundtrip(self):
        pids,run,models=self.fixture();root=self.app(pids,models);p=A.plan(root)
        self.assertEqual(len(p['roster']),18);self.assertEqual(len({A.unit_key(p,s) for s in p['sources']}),18)
        result=A.execute(root);self.assertTrue(result['analysis_inputs_complete']);self.assertEqual(result['completed_units'],18)
        from czi_route.operation_history import experiment_rows
        queue=[r for r in experiment_rows(E.read(self.exp),self.exp) if r['context']['run_id']==p['run_id']]
        self.assertEqual(len(queue),1)
        self.assertEqual((queue[0]['context']['operation'],queue[0]['compute'],queue[0]['verified']),('APPLY_EXPERIMENT',18,18))
        self.assertEqual(result['GT_arrays_read'],0);unit=B.read_unit(root/result['rows'][0]['unit_file'])
        self.assertTrue({'input.npz','fields.npz','preparation.json','labels_xy.ome.tif'}<=set(unit['files']))
        self.assertEqual(unit['field_origin'],'ANALYTICAL_FIXTURE_NOT_CPSAM')
        before=[r['unit_sha256'] for r in result['rows']]
        with patch('czi_route.learning_backend.SyntheticBackend.predict_source',side_effect=AssertionError('duplicate inference')):A.execute(root)
        self.assertEqual([r['unit_sha256'] for r in A.report(root)['rows']],before)
        self.assertTrue(B.cleanup_readiness(root)['ready']);self.assertFalse(B.cleanup_readiness(root,active_jobs=['foreign'])['ready'])

    def test_complete_common_triplet_from_distinct_registered_runs_without_origin(self):
        pid=self.add(1,targets=TARGETS);models={};roots=[]
        for t in TARGETS:
            ids=[s['id'] for s in E.latest_sources(E.read(self.exp)) if s['role']=='TRAIN' and s['target']==t]
            root=R.create(self.exp,self.root/'runs',ids,[t],model_engine='ANALYTICAL',workflow_version=2,auto_check=False);R.execute(root)
            models.update(read_json(root/'registered-models.json'));roots.append(root)
        for root in roots:root.rename(root.with_name(root.name+'-offline'))
        conditions=C.conditions(self.exp,models,project_ids=[pid]);key=M.common(self.exp,models,conditions=conditions)
        root=self.app([pid],models,branch='COMMON_FROZEN',common_set_id=key)
        plan=A.plan(root)
        self.assertEqual(plan['branch'],'COMMON_FROZEN');self.assertTrue(A.execute(root)['analysis_inputs_complete'])
        from czi_route.analysis_sources import resolve_segmentation
        ref=read_json(root/'ANALYSIS_OFFERS.json')['projects'][pid]
        descriptor=resolve_segmentation(root/ref['file'])
        ready=[u for u in descriptor['units'] if u['state']=='READY']
        self.assertTrue(ready)
        self.assertEqual({u['preparation_policy_sha256'] for u in ready},
                         {digest(plan['common_parts']['preparation']['policy'])})
        self.assertEqual({u['common_set_id'] for u in ready},{key})
        with self.assertRaises(RemoteError):self.app([pid],{T:models[T]},branch='COMMON_FROZEN',common_set_id=key)

    def test_pause_budget_and_new_generation_preserve_previous_results(self):
        pids,run,models=self.fixture();root=self.app(pids,models);p=A.plan(root);deadline=read_json(root/'application-budget.json')['deadline'];stop={'value':False}
        def progress(**kw):
            if kw.get('stage')=='ASSEMBLY_READY':stop['value']=True
        with self.assertRaises(Boundary):A.execute(root,external_intent=lambda:'PAUSED' if stop['value'] else None,external_progress=progress)
        partial=A.report(root);self.assertGreater(partial['completed_units'],0);self.assertLess(partial['completed_units'],partial['expected_units'])
        before={r['key']:r['unit_sha256'] for r in partial['rows'] if r.get('unit_file')}
        A.control(root,'RUN');self.assertTrue(A.execute(root)['analysis_inputs_complete']);self.assertEqual(read_json(root/'application-budget.json')['deadline'],deadline)
        for r in A.report(root)['rows']:
            if r['key'] in before:self.assertEqual(r['unit_sha256'],before[r['key']])
        other=self.app(pids,models);self.assertNotEqual(A.plan(other)['application_id'],p['application_id']);self.assertTrue(A.report(root)['analysis_inputs_complete'])

    def test_missing_W_logits_or_ACK_failure_never_authorizes_cleanup(self):
        pids,run,models=self.fixture(two=False);root=self.app(pids,models);A.execute(root)
        result=A.report(root);folder=(root/result['rows'][0]['unit_file']).parent
        field=folder/'fields.npz';data=field.read_bytes();field.unlink()
        self.assertFalse(B.cleanup_readiness(root)['ready']);field.write_bytes(data)
        ack=read_json(root/'RETURN_ACK.json')
        with patch('czi_route.learning_application_return.durable_json',side_effect=OSError('atomic write failed')):
            with self.assertRaises(OSError):B.verify_all(root,ack=True)
        self.assertEqual(read_json(root/'RETURN_ACK.json'),ack)
        self.assertTrue(B.cleanup_readiness(root)['ready'])

    def test_portable_export_reopens_without_server_or_original_paths(self):
        pids,run,models=self.fixture(two=False);root=self.app(pids,models);A.execute(root);out=B.export(root,self.root/'result.zip')
        frozen=A.plan(root);self.exp.rename(self.exp.with_name('unavailable-experiment'));root.rename(root.with_name(root.name+'-unavailable'))
        restored=B.intake(out['file'],self.root/'offline');self.assertEqual(A.plan(restored),frozen)
        self.assertFalse((restored/'origin.json').exists());self.assertTrue(B.verify_all(restored)['analysis_inputs_complete'])

    def test_foreign_generation_grid_and_partial_channel_are_explicit(self):
        pids,run,models=self.fixture(two=False);root=self.app(pids,models);p=A.plan(root);A.execute(root)
        other=self.app(pids,models);r=A.report(root)['rows'][0]
        with self.assertRaises(RemoteError):B.accept(other,root,r['unit_file'])
        self.assertEqual(A.report(other)['completed_units'],0)
        self.assertEqual(set(p['targets']),{T});self.assertEqual(p['branch'],'AS_PROCESSED')

    def test_XY_and_global_methods_only_once_and_no_GT_arrays(self):
        pids,run,models=self.fixture(targets=TARGETS,two=False)
        from czi_route.learning_assembly import synthetic,assemble
        from czi_route.xy_volume_profiles import profile
        source=next(s for s in E.latest_sources(E.read(self.exp)) if s['role']=='PROJECT')
        assembly=synthetic(E.read(self.exp)['experiment_id'],pids,TARGETS,source['geometry']['spacing_zyx_um']);assembly['profiles'][T]=profile('G1',source['geometry']['spacing_zyx_um'],environment='SYNTHETIC')
        root=self.app(pids,models,assembly=assembly)
        with patch('czi_route.learning_assembly.assemble',wraps=assemble) as calls:
            A.execute(root);self.assertEqual(calls.call_count,len(A.plan(root)['sources']))
        for r in A.report(root)['rows']:
            v=B.read_unit(root/r['unit_file']);self.assertEqual(v['GT_arrays_read'],0)
            self.assertEqual(v['assembly']['profiles'][v['target']]['method'],'G1' if v['target']==T else 'G0')
            with np.load((root/r['unit_file']).parent/'input.npz') as a:self.assertNotIn('labels',a.files)

    def test_server_lost_reply_pipeline_full_return_and_no_duplicate(self):
        import test_gpu_next_transfer as network
        from czi_route import learning_application_remote as S
        pids,run,models=self.fixture()
        E.update(self.exp,lambda v:v.update(sources={k:s for k,s in v['sources'].items() if s['role']!='PROJECT' or s['scene_id']=='PROJECT_1'}))
        root=self.app(pids,models,execution_location='REMOTE');anchor=sorted(pids)[0]
        with network.node(self.root/'server') as (client,store):
            client.import_project(dict(schema='compass.project-snapshot/1',project_id=anchor,title='D05 SYN',biological_n=1,source_revision=0,records=[]))
            project=client.request('GET','/v1/projects/'+anchor);profile=next(p for p in client.snapshot['profiles'] if p['id']=='synthetic-contract');provider=lambda:(client,project,profile)
            request=client.request;lost={'value':True}
            def uncertain(method,path,*args,**kw):
                reply=request(method,path,*args,**kw)
                if method=='POST' and path=='/v1/jobs' and lost['value']:lost['value']=False;raise RemoteError('REMOTE_OUTCOME_UNKNOWN','accepted reply lost')
                return reply
            client.request=uncertain
            with self.assertRaises(RemoteError):S.drive(root,provider=provider,poll_seconds=.02)
            missing,=client.pending_commands()
            command=missing['payload']['command_id']
            self.assertEqual(missing['state'],'OUTCOME_UNKNOWN')
            client.request=request;client.connect();saved=S.drive(root,provider=provider,poll_seconds=.02)
            self.assertFalse(client.pending_commands())
            self.assertEqual(read_json(client.command_path(command))['state'],'CONFIRMED')
            self.assertEqual(A.report(root)['completed_units'],2,str(saved))
            self.assertEqual(len(saved['jobs']),4);self.assertTrue(B.verify_all(root)['analysis_inputs_complete'])
            self.assertFalse(B.cleanup_readiness(root)['ready']) # No fresh remote-quiescence proof.
            again=S.drive(root,provider=provider,poll_seconds=.02);self.assertEqual(set(saved['jobs']),set(again['jobs']))
            client.snapshot['profiles'].reverse();S.drive(root,provider=provider,poll_seconds=.02)
            changed=next(q for q in client.snapshot['profiles'] if q['id']==profile['id']);changed['profile_sha256']='f'*64
            with patch.object(client,'request',side_effect=AssertionError('No remote action before profile reconciliation')):
                with self.assertRaises(RemoteError) as error:S.drive(root,provider=provider,poll_seconds=.02)
            self.assertEqual(error.exception.code,'APPLICATION_PROFILE_CHANGED');self.assertEqual(len(read_json(root/'remote-application-state.json')['jobs']),4)
            out=B.export(root,self.root/'remote-result.zip');offline=B.intake(out['file'],self.root/'remote-offline')
            self.assertEqual(read_json(offline/'execution-selection.json'),read_json(root/'execution-selection.json'));self.assertTrue(B.verify_all(offline)['verification_complete'])

    def test_per_project_Analysis_offer_keeps_unfinished_scene_roster(self):
        from czi_route.analysis_sources import resolve_segmentation,load_unit
        pids,run,models=self.fixture();root=self.app(pids,models);p=A.plan(root)
        A.execute(root,only_source=p['sources'][0]['id'])
        refs=read_json(root/'ANALYSIS_OFFERS.json')['projects']
        for pid in pids:
            descriptor=resolve_segmentation(root/refs[pid]['file']);self.assertEqual(descriptor['project_id'],pid)
            self.assertEqual(len(descriptor['units']),9)
            for u in descriptor['units']:
                self.assertEqual(u['project_id'],pid)
                if u['state']=='READY':
                    labels,support=load_unit(u);self.assertEqual(labels.shape,support.shape)

    def test_download_outage_resumes_original_jobs_and_partial_rejection_is_addressed(self):
        import test_gpu_next_transfer as network
        from czi_route import learning_application_remote as transport
        from czi_route.remote_client import Client

        pids,_,models=self.fixture(two=False)
        E.update(self.exp,lambda v:v.update(sources={k:s for k,s in v['sources'].items()
            if s['role']!='PROJECT' or s['scene_id'] in ('PROJECT_1','PROJECT_2')}))
        root=self.app(pids,models,execution_location='REMOTE')
        first,second=A.plan(root)['sources']
        failure=dict(hash=None,attempts=0,offline=True)
        request=Client.request
        download=Client.download_many

        def receive(self,project,artifacts,destination,**options):
            if failure['offline'] and Path(destination).name==transport.ASSEMBLE.lower()+'-'+first['id']:
                failure['hash']=next(a['sha256'] for a in artifacts if a['name'].endswith('/result.json'))
            return download(self,project,artifacts,destination,**options)

        def unreliable(self,method,path,*args,**options):
            if failure['offline'] and failure['hash'] and '/artifacts/'+failure['hash']+'?' in path:
                failure['attempts']+=1
                raise RemoteError('REMOTE_OUTCOME_UNKNOWN','test fixture outage')
            value=request(self,method,path,*args,**options)
            result=value.get('result') if isinstance(value,dict) and path.startswith('/v1/jobs/') else None
            if result and result['operation']==transport.ASSEMBLE and result['source_id']==second['id']:
                value['result']=dict(result,target=TARGETS[1])
            return value

        with network.node(self.root/'test-return') as (client,store):
            cfg=self.root/'connection.json'
            atomic_json(cfg,dict(mode='LOOPBACK_TEST',url=client.url,token_file=str(store/'access.token'),
                expected_server=client.expected_server,expected_workspace=client.expected_workspace))
            with patch.object(Client,'request',unreliable),patch.object(Client,'download_many',receive):
                with self.assertRaises(RemoteError) as offline:
                    A.worker(root,configuration=cfg)
                self.assertEqual(offline.exception.code,'REMOTE_OUTCOME_UNKNOWN')
                self.assertEqual(failure['attempts'],3)
                self.assertEqual(read_json(root/'status.json')['state'],'WAIT_CONNECTION')
                receipt=root/'remote-application-state.json'
                before={k:v['id'] for k,v in read_json(receipt)['jobs'].items()}
                self.assertTrue(before)
                self.assertFalse((root/'RETURN_ACK.json').exists())
                failure['offline']=False
                A.worker(root,configuration=cfg)
            jobs=read_json(receipt)['jobs']
            self.assertEqual({k:jobs[k]['id'] for k in before},before)
            self.assertEqual(len(client.request('GET','/v1/projects/'+pids[0]+'/jobs')),4)
            self.assertEqual(read_json(root/'status.json')['state'],'PARTIAL')
            good,rejected=sorted(A.report(root)['rows'],key=lambda row:row['source_id']!=first['id'])
            self.assertTrue(good['analysis_inputs_complete'])
            self.assertEqual(rejected['reasons'][0],'APPLICATION_RETURN_BINDING')
            self.assertFalse((root/'RETURN_ACK.json').exists())
            self.assertTrue(any(folder.is_file() for folder in (root/'returns').glob('*/.compass-receive/verified-objects.json')))

    def test_unavailable_ssh_keeps_the_existing_job_and_budget(self):
        from czi_route import learning_application_remote as transport

        pids,_,models=self.fixture(two=False)
        root=self.app(pids,models,execution_location='REMOTE')
        source=A.plan(root)['sources'][0]
        operation=transport.PREDICT
        label=operation.lower()+'-'+source['id']
        ledger=root/'remote-application-state.json'
        atomic_json(ledger,dict(jobs={label:dict(id='accepted-job',operation=operation,source_id=source['id'])}))
        budget=root/'application-budget.json'
        saved=(ledger.read_bytes(),budget.read_bytes())
        for code,state in (('SSH_CONNECTION_FAILED','WAIT_CONNECTION'),('SSH_CONNECTION_TIMEOUT','WAIT_CONNECTION'),
                           ('HOST_KEY_MISMATCH','FAILED')):
            with self.subTest(code=code), patch.object(transport,'connect',side_effect=RemoteError(code,'fixture SSH')):
                with self.assertRaises(RemoteError):
                    A.worker(root,configuration='unused')
                status=read_json(root/'status.json')
                self.assertEqual((status['state'],status['code']),(state,code))
                self.assertEqual((ledger.read_bytes(),budget.read_bytes()),saved)

    def test_disk_wait_and_duplicate_worker_preserve_checkpoint(self):
        import errno
        import fcntl
        from czi_route import learning_application_remote as transport

        pids,_,models=self.fixture(two=False)
        root=self.app(pids,models,execution_location='REMOTE')
        status=dict(state='RUNNING',phase='PROJECT')
        atomic_json(root/'status.json',status)
        with (root/'owner.lock').open('a+b') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with patch.object(transport,'connect',side_effect=AssertionError('Duplicate must stop before network')):
                A.worker(root,configuration='unused')
            self.assertEqual(read_json(root/'status.json'),status)
        with patch.object(transport,'drive',side_effect=OSError(errno.ENOSPC,'fixture disk')):
            with self.assertRaises(OSError):
                A.worker(root,configuration='unused')
        self.assertEqual(read_json(root/'status.json')['state'],'WAIT_RESOURCE')
        self.assertEqual(read_json(root/'status.json')['code'],'EXPORT_DISK_FULL')

    def test_two_TRAIN_selector_stays_strict_and_donor_survives_new_weights(self):
        from czi_route.xy_volume_selection import request_binding
        with patch('czi_route.xy_volume_selection.I.read',return_value=dict(role='TRAIN',provenance=dict(mode='BASE'))):
            for count in (4,8):
                with self.assertRaises(RemoteError):request_binding(['input']*count,['GT']*count)
        pids,run,models=self.fixture(two=False);root=self.app(pids,models);assembly=A.plan(root)['assembly']
        b=self.add(2);other_run,other=self.run_model([*pids,b]);second=self.app(pids,other,assembly=assembly)
        self.assertEqual(A.plan(second)['assembly'],assembly);self.assertNotEqual(A.plan(root)['models'][T]['row']['weights']['sha256'],A.plan(second)['models'][T]['row']['weights']['sha256'])

    def test_native_XY_capture_preserves_actual_fields_and_legacy_cache(self):
        from czi_route.xy_backend import FullBackend
        backend=object.__new__(FullBackend);backend.target=T;backend.weight_hash='a'*64;backend.runtime=dict(fixture=True);backend.boundary=lambda:None;backend.progress=lambda **kw:None
        class Net:
            def eval(self):pass
        class Model:
            net=Net()
            def eval(self,image,**kw):
                plane=image[...,0];return (plane>.5).astype(np.uint32),[None,np.stack([plane*2,plane*3]),plane+.123],None
        backend.model=Model();image=np.random.default_rng(42).uniform(0,1,(3,8,8)).astype(np.float32);folder=self.root/'prediction'
        labels=backend.prediction(image,folder,'source',source_z=[10,11,12],capture_fields=True)
        np.testing.assert_array_equal(labels,image>.5)
        with np.load(folder/'z000.npz') as a:
            np.testing.assert_array_equal(a['cellprob'],image[0]+.123);np.testing.assert_array_equal(a['flow'],np.stack([image[0]*2,image[0]*3]))
        with patch.object(backend.model,'eval',side_effect=AssertionError('network repeated')):backend.prediction(image,folder,'source',source_z=[10,11,12],capture_fields=True)
        legacy=self.root/'legacy';backend.prediction(image,legacy,'source',source_z=[10,11,12],capture_logits=False)
        with self.assertRaises(RemoteError):backend.prediction(image,legacy,'source',source_z=[10,11,12],capture_fields=True)

    def test_common_preparation_is_independent_of_selected_project_order(self):
        a=self.add(1);b=self.add(2)
        self.assertEqual(C.preparation(self.exp,[a,b]),C.preparation(self.exp,[b,a]))

    def test_old_common_preparation_binding_order_retains_exact_artifact(self):
        pids,run,models=self.fixture(targets=TARGETS);conditions=C.conditions(self.exp,models,project_ids=pids)
        old=read_json(E.checked(self.exp,conditions['preparation']));old['bindings'].reverse()
        conditions['preparation']=C.capture_json(self.exp,old);before=E.checked(self.exp,conditions['preparation']).read_bytes()
        C.validate(self.exp,conditions,models);self.assertEqual(E.checked(self.exp,conditions['preparation']).read_bytes(),before)

    def test_portable_objects_deduplicate_and_reject_private_resume_payload(self):
        pids,run,models=self.fixture(two=False);root=self.app(pids,models);A.execute(root);out=B.export(root,self.root/'closed.zip')
        with zipfile.ZipFile(out['file']) as z:
            manifest=json.loads(z.read('MANIFEST.json'));self.assertEqual(manifest['storage'],'OBJECTS_BY_SHA256')
            self.assertLess(len(z.namelist())-1,len(manifest['files']))
            entries={n:z.read(n) for n in z.namelist()}
        data=b'{"experiment":"private"}';import hashlib
        h=hashlib.sha256(data).hexdigest();manifest['files']['origin.json']=dict(sha256=h,bytes=len(data));entries['objects/'+h]=data;entries['MANIFEST.json']=json.dumps(manifest).encode()
        bad=self.root/'private.zip'
        with zipfile.ZipFile(bad,'w') as z:
            for n,data in entries.items():z.writestr(n,data)
        with self.assertRaises(RemoteError):B.intake(bad,self.root/'unsafe')
        self.assertFalse((self.root/'unsafe').exists())

    def test_upload_pause_keeps_same_transfer_and_no_early_job_dispatch(self):
        import test_gpu_next_transfer as network
        from czi_route import learning_application_remote as S
        pids,run,models=self.fixture(two=False)
        E.update(self.exp,lambda v:v.update(sources={k:s for k,s in v['sources'].items() if s['role']!='PROJECT' or s['scene_id']=='PROJECT_1'}))
        root=self.app(pids,models,execution_location='REMOTE');pid=pids[0]
        with network.node(self.root/'server') as (client,store):
            client.import_project(dict(schema='compass.project-snapshot/1',project_id=pid,title='D05 pause SYN',biological_n=1,source_revision=0,records=[]))
            project=client.request('GET','/v1/projects/'+pid);profile=next(p for p in client.snapshot['profiles'] if p['id']=='synthetic-contract');provider=lambda:(client,project,profile)
            upload=client.upload;first={'value':True}
            def interrupted(project,path,progress=None):
                def step(done,total,name):
                    if first['value']:first['value']=False;A.control(root,'PAUSE')
                    if progress:progress(done,total,name)
                return upload(project,path,step)
            client.upload=interrupted;saved=S.drive(root,provider=provider,poll_seconds=.02)
            self.assertEqual(saved['jobs'],{});self.assertEqual(read_json(root/'status.json')['state'],'PAUSED')
            markers=list((root/'remote-commands').glob('*.json'));command=read_json(markers[0])['command_id']
            client.upload=upload;A.control(root,'RUN');saved=S.drive(root,provider=provider,poll_seconds=.02)
            self.assertEqual(len(saved['jobs']),2);self.assertEqual(read_json(markers[0])['command_id'],command)
            self.assertTrue(B.verify_all(root)['analysis_inputs_complete'])

    def test_missing_scene_channel_keeps_other_units_and_GT_read_firewall(self):
        pids,run,models=self.fixture(targets=TARGETS,two=False)
        E.update(self.exp,lambda v:v.update(sources={k:s for k,s in v['sources'].items() if not (s['role']=='PROJECT' and s['scene_id']=='PROJECT_1' and s['target']==TARGETS[-1])}))
        with patch('czi_route.learning_catalog_contracts.capture_closure',side_effect=AssertionError('Application must not copy historical TRAIN/GT closure')):
            root=self.app(pids,models)
        self.assertEqual(len(A.plan(root)['roster']),27)
        historical={s['data']['sha256'] for s in E.latest_sources(E.read(self.exp)) if s['role'] in ('TRAIN','CHECK')}
        self.assertFalse(historical&{f.name for f in (root/'pool/objects').iterdir()})
        forbidden=[s['data']['file'] for s in E.latest_sources(E.read(self.exp)) if s['role'] in ('TRAIN','CHECK')];load=np.load
        def guard(path,*args,**kw):
            self.assertFalse(any(str(path).endswith(f) for f in forbidden),'PROJECT loaded TRAIN/CHECK arrays');return load(path,*args,**kw)
        with patch('numpy.load',side_effect=guard):r=A.execute(root)
        self.assertEqual(r['completed_units'],26);self.assertFalse(r['analysis_inputs_complete']);self.assertEqual(r['blocked_units'],1)
        self.assertFalse((root/'RETURN_ACK.json').exists())

    def test_interrupted_fields_chunks_never_publish_half_a_unit(self):
        from czi_route.remote_receive import Receiver
        from test_remote_receive import Transport,artifact
        import shutil
        pids,run,models=self.fixture(two=False);root=self.app(pids,models);A.execute(root);row=A.report(root)['rows'][0]
        path=root/row['unit_file'];unit=B.read_unit(path);incoming=self.root/'incoming';folder=incoming/Path(row['unit_file']).parent;folder.mkdir(parents=True)
        for n in ('result.json','commit.json',*unit['files']):
            if n=='fields.npz':continue
            target=folder/n;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(path.parent/n,target)
        target=self.root/'receiver';shutil.copytree(root,target,ignore=shutil.ignore_patterns('units','predictions','RETURN_ACK.json','RETURN_VERIFIED.json'))
        with self.assertRaises(RemoteError):B.accept(target,incoming,row['unit_file'])
        data=(path.parent/'fields.npz').read_bytes();a=artifact(data,str(Path(row['unit_file']).parent/'fields.npz'));transport=Transport({a['sha256']:data});transport.fail_offset=256
        with Receiver(transport,'project',incoming,workers=1,part_bytes=256) as rx:rx.add(a);rx.drain();self.assertTrue(rx.errors)
        transport.fail_offset=None;transport.calls=[]
        with Receiver(transport,'project',incoming,workers=1,part_bytes=256) as rx:rx.add(a);rx.drain();self.assertFalse(rx.errors)
        self.assertEqual(transport.calls[0][1],256);accepted=B.accept(target,incoming,row['unit_file']);B.read_unit(accepted)
        self.assertEqual(A.report(target)['available_units'],1);self.assertFalse(B.verify_all(target)['analysis_inputs_complete'])

    def test_local_receive_keeps_original_files_and_accepts_independent_units(self):
        import fcntl
        import shutil
        from stat import S_IMODE

        pids,_,models=self.fixture(two=False)
        root=self.app(pids,models)
        source=A.plan(root)['sources'][0]
        A.execute(root,only_source=source['id'])
        p=A.plan(root)
        key=A.unit_key(p,source)
        incoming=self.root/'local-return'
        for branch in ('units','predictions'):
            dest=incoming/branch
            dest.parent.mkdir(exist_ok=True)
            shutil.move(root/branch/key,dest)
        final=incoming/'units'/'result.json'
        prediction=incoming/'predictions'/'result.json'
        gaps=incoming/'incomplete'
        shutil.copytree(final.parent,gaps)
        (gaps/'fields.npz').unlink()
        fields=final.parent/'fields.npz'
        fields.chmod(0o640)
        original_sha=file_hash(fields)
        before=S_IMODE(fields.stat().st_mode)
        A.report(root)

        with (root/'owner.lock').open('a+b') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.assertRaisesRegex(RemoteError,'обработчика'):
                B.receive_local(root,[prediction])
        partial=B.receive_local(root,[gaps/'result.json'])
        self.assertEqual(partial['counts'],{'WAIT':1})
        self.assertEqual(partial['units'][0]['reason'],'APPLICATION_RETURN_INCOMPLETE')
        calls=iter([False,True])

        def stop():
            if next(calls):
                raise Boundary('PAUSED')

        with self.assertRaises(Boundary):
            B.receive_local(root,[prediction,final],boundary=stop)
        self.assertTrue((root/B.LOCAL_PENDING).is_file())
        self.assertEqual(read_json(root/'report.json')['available_units'],0)
        self.assertEqual(B.recover_local_report(root)['available_units'],1)
        self.assertFalse((root/B.LOCAL_PENDING).exists())
        self.assertEqual(read_json(root/'report.json')['available_units'],1)
        self.assertFalse(read_json(root/'report.json')['analysis_inputs_complete'])
        done=B.receive_local(root,[final,prediction])
        self.assertEqual(done['counts'],{'ACCEPTED':1,'REUSED':1})
        self.assertEqual(file_hash(root/'units'/key/'fields.npz'),original_sha)
        self.assertEqual(S_IMODE(fields.stat().st_mode),before)
        self.assertNotEqual(fields.stat().st_ino,(root/'units'/key/'fields.npz').stat().st_ino)
        self.assertEqual(read_json(root/'report.json')['completed_units'],1)
        self.assertEqual(done['units'][0]['verified_files']['fields.npz']['sha256'],original_sha)
        foreign=self.app(pids,models)
        result=B.receive_local(foreign,[final])
        self.assertEqual(result['counts'],{'REJECTED':1})
        self.assertEqual(result['units'][0]['reason'],'APPLICATION_RETURN_BINDING')

    def test_interrupted_verification_holds_ACK_and_foreign_grid_rejected(self):
        from czi_route.analysis_contracts import sealed
        pids,run,models=self.fixture(two=False);root=self.app(pids,models);A.execute(root);(root/'RETURN_ACK.json').unlink()
        steps={'n':0}
        def stop():
            steps['n']+=1
            if steps['n']>1:raise Boundary('PAUSED')
        with self.assertRaises(Boundary):B.verify_all(root,ack=True,boundary=stop)
        self.assertFalse((root/'RETURN_ACK.json').exists())
        path=root/A.report(root)['rows'][0]['unit_file'];unit=B.read_unit(path);unit['shape_zyx'][0]+=1;unit=sealed(unit)
        atomic_json(path,unit);atomic_json(path.parent/'commit.json',dict(schema=B.UNIT,sha256=file_hash(path),id=unit['id']))
        with self.assertRaises(RemoteError):B.read_unit(path)
        self.assertFalse(B.cleanup_readiness(root)['ready'])

    def test_verified_temporary_hardlink_recovers_without_rewriting_source(self):
        import os
        from czi_route.learning_remote import copy_verified
        source=self.root/'source.bin';source.write_bytes(b'original immutable bytes');dest=self.root/'result.bin'
        temporary=self.root/'.result.bin.receiving';os.link(source,temporary);before=file_hash(source)
        copy_verified(source,dest);self.assertEqual(file_hash(source),before);self.assertEqual(file_hash(dest),before);self.assertFalse(temporary.exists())

    def test_connection_and_early_preflight_failure_release_only_own_tunnel(self):
        from czi_route import learning_application_remote as S
        from unittest.mock import Mock
        cfg=self.root/'ssh.json';atomic_json(cfg,dict(mode='SSH',url='http://127.0.0.1:1',ssh={}))
        tunnel=Mock();tunnel.start.side_effect=RemoteError('REMOTE_UNAVAILABLE','test only')
        with patch('czi_route.remote_connection.Tunnel',return_value=tunnel),patch.object(A,'plan',return_value={}):
            with self.assertRaises(RemoteError):S.connect(self.root,cfg)
        tunnel.close.assert_called_once()
        tunnel=Mock();client=Mock();client.snapshot=dict(capabilities=[])
        with patch.object(A,'plan',return_value=dict(source_hash='x')),patch.object(S,'connect',return_value=(client,{},None,tunnel)):
            with self.assertRaises(RemoteError):S.drive(self.root,configuration=cfg)
        tunnel.close.assert_called_once()
        token=self.root/'test.token';token.write_text('fixture-only-secret-123456789');atomic_json(cfg,dict(mode='LOOPBACK_TEST',url='http://127.0.0.1:1',token_file=str(token),expected_server='old',expected_workspace='old'))
        client=Mock();client.snapshot=dict(test_server=True,capabilities=[]);client.expected_source='old'
        with patch('czi_route.remote_client.Client',return_value=client),patch.object(A,'plan',return_value=dict(source_hash='new')):
            with self.assertRaises(RemoteError):S.connect(self.root,cfg)
        client.request.assert_not_called() # No import/mutation on an old rc5 server.

    def test_self_consistent_foreign_W_and_model_rejected_against_frozen_plan(self):
        import shutil
        pids,run,models=self.fixture(two=False);root=self.app(pids,models);p=A.plan(root)
        A.execute(root,only_source=p['sources'][0]['id']);row=next(r for r in A.report(root)['rows'] if r.get('unit_file'));original=root/row['unit_file']
        incoming=self.root/'foreign';folder=incoming/Path(row['unit_file']).parent;shutil.copytree(original.parent,folder)
        v=B.read_unit(folder/'result.json')
        with np.load(folder/'input.npz',allow_pickle=False) as a:arrays={k:a[k] for k in a.files}
        arrays['image']=arrays['image']+.01
        (folder/'input.npz').unlink()
        np.savez(folder/'input.npz',**arrays)
        inp=read_json(folder/'input.json');inp['files']['input.npz']=dict(sha256=file_hash(folder/'input.npz'),bytes=(folder/'input.npz').stat().st_size);atomic_json(folder/'input.json',inp)
        with self.assertRaises(RemoteError):B.publish(folder,v,v['files'])
        incoming=self.root/'foreign-model';folder=incoming/Path(row['unit_file']).parent;shutil.copytree(original.parent,folder);v=B.read_unit(folder/'result.json')
        card=read_json(folder/'model.json');card['sha256']='f'*64;atomic_json(folder/'model.json',card)
        model=read_json(folder/'model-reference.json');model['weights_sha256']='f'*64;model['card'].update(sha256=file_hash(folder/'model.json'),bytes=(folder/'model.json').stat().st_size);atomic_json(folder/'model-reference.json',model)
        v['binding']['weights_sha256']='f'*64;B.publish(folder,v,v['files'])
        with self.assertRaises(RemoteError):B.accept(root,incoming,row['unit_file'])


if __name__=='__main__':unittest.main()
