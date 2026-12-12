"""Two actual isolated localhost APIs; no remote/production connections."""
import contextlib,json,os,socket,subprocess,sys,tempfile,time,unittest
from pathlib import Path
from czi_route.core import atomic_json,file_hash
from czi_route.remote_client import Client
from czi_route.remote_contracts import RemoteError,new_id

@contextlib.contextmanager
def node(root):
    import czi_route
    root.mkdir();workspace=root/'server'
    with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    env=dict(os.environ,PYTHONPATH=str(Path(czi_route.__file__).resolve().parents[1]),PYTHONNOUSERSITE='1',OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1')
    with (root/'api.log').open('w') as log:
        process=subprocess.Popen([sys.executable,'-B','-m','czi_route.server','--workspace',str(workspace),'--port',str(port),'--test-fixtures'],env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        try:
            end=time.monotonic()+10
            while True:
                if process.poll() is not None:raise AssertionError('Owned API failed: '+(root/'api.log').read_text())
                try:
                    with socket.create_connection(('127.0.0.1',port),timeout=.1):break
                except OSError:
                    if time.monotonic()>=end:raise
                    time.sleep(.05)
            client=Client('http://127.0.0.1:'+str(port),(workspace/'access.token').read_text().strip(),root/'client',timeout=10)
            identity=client.connect();client.expected_server=identity['server_id'];client.expected_workspace=identity['workspace_id']
            yield client,workspace
        finally:
            if process.poll() is None:process.terminate();process.wait(timeout=8)

class ServerTransfer(unittest.TestCase):
    def wait(self,client,id_,predicate,seconds=25):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            value=client.request('GET','/v2/batches/'+id_)
            if predicate(value):return value
            time.sleep(.06)
        self.fail('No expected batch state: '+str(value['state'])+' '+str(value['progress']))
    def test_closed_transfer_reuses_DONE_and_recovers_pending_over_real_HTTP(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            with node(root/'source') as (source,source_store),node(root/'target') as (target,target_store):
                project=new_id();source.import_project(dict(schema='compass.project-snapshot/1',project_id=project,title='Synthetic closed transfer',biological_n=1,source_revision=0,records=[]))
                empty=root/'empty.jsonl';empty.write_bytes(b'');source.upload(project,empty)
                payload=source.upload_inputs(project,{},dict(fixture_updates=100,fixture_delay=.015))
                reply=source.create_batch(project,'FINETUNE_FIXED_50',['synthetic-contract'],payload,wall_seconds=60,environment_kind='SYNTHETIC')
                running=self.wait(source,reply['id'],lambda b:b['progress']['completed']>=1)
                source.batch_control(reply['id'],'PAUSE')
                paused=self.wait(source,reply['id'],lambda b:b['state']=='PAUSED')
                preserved={u['key']:u['result'] for u in paused['units'] if u['state']=='DONE'};self.assertTrue(preserved)
                destination=dict(server_id=target.expected_server,workspace_id=target.expected_workspace)
                package=root/'handoff';source.export_handoff(project,destination,package)
                manifest=json.loads((package/'manifest.json').read_text());self.assertTrue((package/'download-complete.json').exists())
                self.assertTrue(any(i['size_bytes']==0 for i in manifest['artifacts']))
                imported=target.import_handoff(package,['synthetic-contract']);self.assertEqual(imported,target.import_handoff(package,['synthetic-contract']))
                current=target.request('GET','/v2/batches/'+imported['batch_ids'][0]);self.assertEqual(current['state'],'PAUSED')
                self.assertEqual(target.request('GET','/v1/projects/'+project+'/jobs'),[])
                self.assertEqual(preserved,{u['key']:u['result'] for u in current['units'] if u['state']=='DONE'})
                self.assertFalse(imported['automatic_resume'])
                self.assertEqual(source.request('GET','/v1/projects/'+project)['authority_state'],'TRANSFERRED')
                with self.assertRaises(RemoteError):source.create_batch(project,'FINETUNE_FIXED_50',['synthetic-contract'],payload,wall_seconds=60,environment_kind='SYNTHETIC')
                target.batch_control(current['id'],'RESUME',wall_seconds=60)
                done=self.wait(target,current['id'],lambda b:b['state'] in ('SUCCEEDED','PARTIAL'))
                self.assertEqual(done['state'],'SUCCEEDED',done.get('error'));self.assertEqual(done['progress']['completed'],3)
                self.assertEqual(preserved,{u['key']:u['result'] for u in done['units'] if u['key'] in preserved})
                for item in manifest['artifacts']:self.assertEqual(file_hash(target_store/'objects'/item['sha256']),item['sha256'])
