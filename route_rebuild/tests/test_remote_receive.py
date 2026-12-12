"""Resumable bounded receiving on known bytes; never a GPU speed benchmark."""
import hashlib,json,tempfile,threading,time,unittest,urllib.parse
from unittest.mock import Mock
from pathlib import Path
from czi_route.core import file_hash
from czi_route.remote_contracts import RemoteError
from czi_route.remote_receive import Receiver,receive_files,receive_batch,selected_outputs

class Transport:
    expected_server='server';expected_workspace='workspace';expected_source='a'*64
    snapshot=dict(capabilities=['BATCH_OUTPUTS_V1']);online=True
    def __init__(self,objects):self.objects=objects;self.calls=[];self.active=0;self.peak=0;self.lock=threading.Lock();self.fail_offset=None;self.corrupt=False
    def bound(self):pass
    def readonly_copy(self):return self
    def request(self,method,path,**kwargs):
        assert method=='GET'
        url=urllib.parse.urlparse(path);h=url.path.split('/')[-1];query=urllib.parse.parse_qs(url.query);offset=int(query['offset'][0]);count=int(query['length'][0])
        with self.lock:self.calls.append((h,offset,count));self.active+=1;self.peak=max(self.active,self.peak)
        try:
            time.sleep(.025)
            if offset==self.fail_offset:raise RemoteError('REMOTE_OUTCOME_UNKNOWN','Synthetic interrupted GET')
            data=self.objects[h][offset:offset+count]
            if self.corrupt and data:data=bytes([data[0]^1])+data[1:]
            kwargs['stream_progress'](len(data));return data
        finally:
            with self.lock:self.active-=1

def artifact(data,name):return dict(sha256=hashlib.sha256(data).hexdigest(),size_bytes=len(data),name=name,export_path=name)

class Receive(unittest.TestCase):
    def fixture(self):
        rows=[];objects={}
        for i in range(7):
            data=bytes([i+1])*193;row=artifact(data,'outputs/'+str(i)+'.bin');objects[row['sha256']]=data;rows.append(row)
        return rows,Transport(objects)
    def test_bounded_parallelism_deduplicates_bytes_and_publishes_exact_files(self):
        rows,transport=self.fixture();rows.append(dict(rows[0],export_path='same-bytes.bin'))
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            with Receiver(transport,'project',root,workers=3,part_bytes=64) as receiver:
                for row in rows:receiver.add(row)
                receiver.drain();self.assertFalse(receiver.errors);self.assertEqual(len(receiver.done),7)
                self.assertGreaterEqual(transport.peak,2);self.assertLessEqual(transport.peak,3)
                self.assertEqual(len(transport.calls),28)
                for row in rows:self.assertEqual(file_hash(root/row['export_path']),row['sha256'])
                self.assertEqual((root/'same-bytes.bin').stat().st_ino,(root/rows[0]['export_path']).stat().st_ino)
                previous=len(transport.calls)
                for row in rows:receiver.add(row)
                receiver.pump();self.assertEqual(len(transport.calls),previous)
    def test_resume_keeps_verified_prefix_and_repair_discards_corrupt_prefix(self):
        for damage in (False,True):
            with self.subTest(damage=damage),tempfile.TemporaryDirectory() as td:
                data=b'known-immutable-bytes'*17;row=artifact(data,'mask.bin');transport=Transport({row['sha256']:data});transport.fail_offset=64;root=Path(td)
                with Receiver(transport,'project',root,workers=1,part_bytes=64) as receiver:
                    receiver.add(row);receiver.drain();self.assertTrue(receiver.errors);self.assertFalse((root/'mask.bin').exists())
                part=root/'.compass-receive/objects'/('.'+row['sha256']+'.part');self.assertEqual(part.stat().st_size,64)
                if damage:part.write_bytes(b'!'*64)
                transport.fail_offset=None;transport.calls=[]
                with Receiver(transport,'project',root,workers=1,part_bytes=64) as receiver:
                    receiver.add(row);receiver.drain();self.assertFalse(receiver.errors)
                self.assertEqual(transport.calls[0][1],0 if damage else 64);self.assertEqual(file_hash(root/'mask.bin'),row['sha256'])
    def test_wrong_full_hash_is_never_published(self):
        data=b'original'*40;row=artifact(data,'mask.bin');transport=Transport({row['sha256']:data});transport.corrupt=True
        with tempfile.TemporaryDirectory() as td:
            value=receive_files(transport,'project',[row],td,workers=1)
            self.assertEqual(value['state'],'PAUSED');self.assertEqual(next(iter(value['errors'].values()))['code'],'EXPORT_INTEGRITY');self.assertFalse((Path(td)/'mask.bin').exists())
    def test_single_writer_source_binding_and_destination_conflicts(self):
        rows,transport=self.fixture()
        with tempfile.TemporaryDirectory() as td:
            with Receiver(transport,'project',td) as receiver:
                with self.assertRaises(RemoteError):Receiver(transport,'project',td)
                for name in ('../escape','/absolute','.compass-receive/overwrite'):
                    with self.assertRaises(RemoteError):receiver.add(dict(rows[0],export_path=name))
                path=Path(td)/'different';path.write_bytes(b'wrong')
                with self.assertRaises(RemoteError):receiver.add(dict(rows[0],export_path='different'))
            with self.assertRaises(RemoteError):Receiver(transport,'another-project',td)
            self.assertEqual(transport.calls,[])
    def test_empty_file_and_changed_finished_output_are_distinct(self):
        data=b'';row=artifact(data,'empty.jsonl');transport=Transport({row['sha256']:data})
        with tempfile.TemporaryDirectory() as td:
            with Receiver(transport,'project',td) as receiver:
                receiver.add(row);receiver.drain();self.assertEqual(transport.calls,[]);self.assertEqual(file_hash(Path(td)/'empty.jsonl'),row['sha256'])
                path=Path(td)/'empty.jsonl';path.chmod(0o644);path.write_bytes(b'changed')
                with self.assertRaises(RemoteError):receiver.add(row)
    def test_results_profile_defers_only_declared_prediction_diagnostics(self):
        names=['labels_core.ome.tif','labels_context.ome.tif','objects.jsonl','inference_manifest.json','fields.npz','model_input.ome.tif']
        unit=dict(artifacts=[dict(export_path='units/key/prediction/'+n) for n in names])
        selected,deferred=selected_outputs(unit,'RESULTS')
        self.assertEqual(len(selected),4);self.assertEqual({Path(a['export_path']).name for a in deferred},{'fields.npz','model_input.ome.tif'})
        self.assertEqual(selected_outputs(unit,'FULL'),(unit['artifacts'],[]))
    def test_terminal_transition_mid_page_scan_revisits_late_unit_behind_cursor(self):
        data=[b'first-mask',b'second-mask'];rows=[artifact(d,'units/'+str(i)*64+'/prediction/labels_core.ome.tif') for i,d in enumerate(data)]
        class Catalog(Transport):
            pages=0
            def request(self,method,path,**kwargs):
                if '/outputs' not in path:return super().request(method,path,**kwargs)
                self.pages+=1;query=urllib.parse.parse_qs(urllib.parse.urlparse(path).query);first=query.get('after',['-1'])[0]=='-1';initial=self.pages==1;i=0 if first else 1
                state='RUNNING' if initial else 'SUCCEEDED';done=0 if initial else 2
                unit=dict(key=str(i)*64,ordinal=i,state='PENDING' if initial else 'DONE',scene_id='S'+str(i),target='488_soma',artifacts=[] if initial else [rows[i]],error=None)
                return dict(schema='compass.batch-outputs/1',batch_id='batch',project_id='project',source_hash='a'*64,input_snapshot_sha256='b'*64,operation='APPLY_PROJECT_3D',environment_kind='SYNTHETIC',state=state,progress=dict(total=2,completed=done,states={'PENDING':2} if initial else {'DONE':2}),units=[unit],report=[],next_after=0 if first else None)
        transport=Catalog({rows[i]['sha256']:d for i,d in enumerate(data)})
        with tempfile.TemporaryDirectory() as td:
            result=receive_batch(transport,'batch',td,poll_seconds=.05)
            self.assertEqual(result['received_units'],2);self.assertTrue(result['full_roster_received']);self.assertGreaterEqual(transport.pages,4)
            for row in rows:self.assertEqual(file_hash(Path(td)/row['export_path']),row['sha256'])
    def test_DONE_without_published_files_is_not_a_received_or_empty_mask(self):
        class Catalog(Transport):
            def request(self,method,path,**kwargs):
                return dict(schema='compass.batch-outputs/1',batch_id='batch',project_id='project',source_hash='a'*64,input_snapshot_sha256='b'*64,operation='APPLY_PROJECT_3D',environment_kind='SYNTHETIC',state='SUCCEEDED',progress=dict(total=1,completed=1,states={'DONE':1}),units=[dict(key='0'*64,ordinal=0,state='DONE',scene_id='S0',target='488_soma',artifacts=[],error=None)],report=[],next_after=None)
        with tempfile.TemporaryDirectory() as td:
            result=receive_batch(Catalog({}),'batch',td,poll_seconds=.05)
            self.assertEqual(result['received_units'],0);self.assertFalse(result['full_roster_received'])
            self.assertEqual(result['units'][0]['download_blocker'],'MISSING_PUBLISHED_FILES')
    def test_actual_Client_read_copy_has_own_opener_and_cannot_mutate(self):
        from czi_route.remote_client import Client
        with tempfile.TemporaryDirectory() as td:
            client=Client('http://127.0.0.1:12345','x'*32,td,expected_server='server',expected_workspace='workspace',expected_source='a'*64)
            client.online=True;client.snapshot=dict(server_id='server',workspace_id='workspace',service_instance_id='instance')
            reader=client.readonly_copy();self.assertIsNot(reader.opener,client.opener)
            reader.opener.open=Mock()
            with self.assertRaises(RemoteError):reader.request('POST','/v1/jobs',dict(command_id='new'))
            reader.opener.open.assert_not_called()

if __name__=='__main__':unittest.main()
