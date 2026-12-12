"""Read-only monitor process, exact values and GUI closure; SYN engineering."""
import os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from czi_route import experiment_manager as E,learning_data as D,learning_run as R,learning_results as O,experiment_metadata as Meta
from czi_route import learning_monitor_reader as Reader
from czi_route.core import TARGETS,file_hash,atomic_json
from czi_route.project import Project
from czi_route.experiment_readiness import Index
from czi_route.analysis_contracts import RouteError


class Monitor(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.exp=self.root/'exp'
        E.create(self.exp,'SYN monitor',managed=True)
        with Project(self.root/'P','SYN') as p:pid=p.meta('id')
        E.add_project(self.exp,self.root/'P','N1',environment='SYNTHETIC');D.synthetic(self.exp,pid,selected=[TARGETS[0]],size=8)
        ids=[s['id'] for s in E.latest_sources(E.read(self.exp)) if s['role']=='TRAIN']
        self.run=R.create(self.exp,self.root/'runs',ids,[TARGETS[0]],model_engine='ANALYTICAL',workflow_version=2);R.execute(self.run)
    def test_process_exact_counts_reuses_reader_and_closes(self):
        before={str(p.relative_to(self.run)):file_hash(p) for p in self.run.rglob('*') if p.is_file()}
        client=Meta.Client();self.addCleanup(client.close);notes=[];value=client.request(self.run,notes.append,run_stamps={})
        self.assertEqual(value['plan'],R.plan(self.run));self.assertEqual(value['files']['status.json']['state'],'COMPLETE')
        saved=O.latest_check(self.run,metadata_only=True)
        self.assertNotIn('ui_sorted',saved)
        # This one-channel fixture is already in presentation order. The
        # monitor adds a transient sorting marker without rewriting CHECK.
        self.assertEqual(value['results']['CHECK'],dict(saved,ui_sorted=True))
        self.assertEqual(value['results']['CHECK']['completed_rows'],8)
        index=value['files']['check-plan.json']
        self.assertEqual(set(index),{'schema','sources'})
        self.assertTrue(index['sources'])
        self.assertTrue(all(set(row)=={'id','target','scene_id','project_id','biological_unit_id'}
                            for row in index['sources']))
        self.assertTrue(value['received'][TARGETS[0]]);self.assertEqual(value['cards'][TARGETS[0]]['updates'],1800);self.assertGreater(len(notes),1)
        process=client.process;again=client.request(self.run,run_stamps=value['stamps']);self.assertIs(client.process,process)
        self.assertEqual(again['results'],{});self.assertIsNone(again['report_html']);self.assertEqual(again['progress'],value['progress'])
        self.assertEqual(before,{str(p.relative_to(self.run)):file_hash(p) for p in self.run.rglob('*') if p.is_file()})
        client.close();self.assertIsNotNone(process.poll());self.assertIsNone(client.process)
    def test_offline_result_does_not_create_a_writer_lock_or_probe_service(self):
        (self.run/'origin.json').unlink();(self.run/'owner.lock').unlink()
        before={str(p.relative_to(self.run)):file_hash(p) for p in self.run.rglob('*') if p.is_file()}
        with patch.object(R,'alive',side_effect=AssertionError('Offline service probe')):
            value=Reader.collect(self.run,Index(),{},Meta.source())
        self.assertFalse(value['active']);self.assertFalse(value['flags']['origin.json'])
        self.assertEqual(before,{str(p.relative_to(self.run)):file_hash(p) for p in self.run.rglob('*') if p.is_file()})

    def test_foreign_source_is_rejected_without_leaving_reader(self):
        client=Meta.Client();self.addCleanup(client.close)
        with patch.object(Meta,'source',return_value={'sha256':'foreign'}):
            with self.assertRaises(RouteError) as error:client.request(self.run,run_stamps={})
        self.assertEqual(error.exception.code,'EXPERIMENT_METADATA_FOREIGN');self.assertIsNone(client.process)
        self.assertEqual(client.request(self.run,run_stamps={})['root'],str(self.run))
    def test_change_during_HEAD_read_is_not_displayed(self):
        head=self.run/'CHECK_HEAD.json';original=O.latest_check
        def changed(*args,**kwargs):
            value=original(*args,**kwargs);stat=head.stat();os.utime(head,ns=(stat.st_atime_ns,stat.st_mtime_ns+1));return value
        with patch.object(O,'latest_check',side_effect=changed):
            with self.assertRaises(RouteError) as error:Reader.collect(self.run,Index(),{},Meta.source())
        self.assertEqual(error.exception.code,'LEARNING_MONITOR_STALE')
    def test_verified_plan_cache_is_bound_to_hash_and_root(self):
        index=Index()
        with patch('czi_route.learning_jobs.python_for',return_value=__import__('sys').executable),patch.object(R,'plan',wraps=R.plan) as validate:
            value=Reader.collect(self.run,index,{},Meta.source());count=validate.call_count
            Reader.collect(self.run,index,value['stamps'],Meta.source());self.assertEqual(validate.call_count,count)
        with self.assertRaises(RouteError):Reader.collect(self.run,index,{'OTHER_HEAD':None},Meta.source())


if __name__=='__main__':unittest.main()
