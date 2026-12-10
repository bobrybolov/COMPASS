"""Indexed received masks: same numerical inputs, strict subset authority."""
import hashlib,json,shutil,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from unittest.mock import Mock
import numpy as np
import tifffile
from czi_route import analysis as A,xy_volume_workflow as W,xy_volume_runtime as R
from czi_route.analysis_contracts import RouteError,read,file_hash
from czi_route.analysis_sources import resolve_segmentation,load_unit
from czi_route.analysis_geometry import measure
from czi_route.core import atomic_json
from czi_route.xy_volume_local_pipeline import run
from czi_route.project import Project
from czi_route.remote_contracts import RemoteError
from z_pipeline_fixtures import create

def packet(root,*,project='ZP_PHANTOM',scenes=2):
    native=create(root/'native',scenes=scenes,xy=8,project=project);run(native);out=root/'received';out.mkdir();index=dict(schema='compass.operator-selective-return/1',complete=True,source_hash='b'*64,files={});report=read(native/'report.json')
    def copy(src,name,remote=None):
        p=out/name;p.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(src,p);index['files'][name]=dict(bytes=p.stat().st_size,sha256=file_hash(p),remote=remote or name)
    for name in ('plan.json','plan-commit.json','report.json','report.csv','report-summary.csv','report.html','report-commit.json'):copy(native/name,'project/'+name)
    for row in report['rows']:
        folder=native/row['unit'];u=read(folder);local='project/'+u['scene_id']+'/'+u['target']+'/'+u['mode']+'/'+u['method']
        for n in ('unit.json','commit.json','profile.json','runtime.json','objects.jsonl','labels_core.ome.tif','labels_context.ome.tif','observation_support.ome.tif'):copy(folder.parent/n,local+'/'+n,'project/'+str(Path(row['unit']).parent/n))
    atomic_json(out/'RETURN_INDEX.json',index);return native,out

def reseal(out,unit_path=None):
    index=read(out/'RETURN_INDEX.json');report=read(out/'project/report.json')
    if unit_path:
        u=read(unit_path)
        for n in ('profile.json','runtime.json','objects.jsonl','labels_core.ome.tif','labels_context.ome.tif','observation_support.ome.tif'):u['files'][n]=file_hash(unit_path.parent/n)
        atomic_json(unit_path,u);atomic_json(unit_path.parent/'commit.json',dict(schema=u['schema'],sha256=file_hash(unit_path)))
        key=Path(index['files'][str(unit_path.relative_to(out))]['remote']).parent.name
        next(r for r in report['rows'] if r['key']==key)['unit_sha256']=file_hash(unit_path)
    atomic_json(out/'project/report.json',report)
    for name,text in W.formats(report).items():(out/'project'/name).write_text(text)
    atomic_json(out/'project/report-commit.json',dict(schema='compass.xy-volume-report-commit/1',files={n:file_hash(out/'project'/n) for n in ['report.json',*W.formats(report)]}))
    for n,v in index['files'].items():
        p=out/n;v.update(bytes=p.stat().st_size,sha256=file_hash(p))
    atomic_json(out/'RETURN_INDEX.json',index)

class Received(unittest.TestCase):
    def setUp(self):self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.native,self.received=packet(self.root)
    def tearDown(self):self.temp.cleanup()
    def unit_path(self):return next((self.received/'project').rglob('unit.json'))
    def test_all_entry_points_share_one_snapshot_and_exact_arrays_without_W(self):
        old=resolve_segmentation(self.native/'report.json');new=resolve_segmentation(self.received)
        self.assertEqual(new['id'],resolve_segmentation(self.received/'project/report.json')['id']);self.assertEqual(new['id'],resolve_segmentation(self.received/'RETURN_INDEX.json')['id'])
        self.assertEqual(len(new['units']),6);self.assertFalse(new['scientific_qualification'])
        by={(u['scene_id'],u['target']):u for u in old['units']}
        for u in new['units']:
            self.assertEqual(u['source_kind'],'XY_RETURN');a,s=load_unit(u);b,t=load_unit(by[u['scene_id'],u['target']]);self.assertTrue(np.array_equal(a,b));self.assertTrue(np.array_equal(s,t));self.assertEqual(measure(a,s,u['grid']),measure(b,t,u['grid']));self.assertIsNone(u.get('native'));self.assertIsNone(u['assembly_diagnostics'])
        with self.assertRaises(RemoteError) as error:R.read(self.unit_path())
        self.assertEqual(error.exception.code,'XV_CHANGED')
    def test_full_analysis_available_without_inference_or_raw_fabrication(self):
        project=Project(self.root/'workspace',title='Received masks test');descriptor=resolve_segmentation(self.received)
        try:
            work=A.create_analysis(project,[descriptor],resources=dict(RAM_MiB=1024,disk_MiB=2048,wall_seconds=120,cache_MiB=8,export_total_MiB=128))
            with patch('czi_route.xy_volume_runtime.assemble',side_effect=AssertionError('No new assembly')):A.execute_analysis(work)
            _,ledger,state=A.read_run(work);self.assertEqual(state['state'],'COMPLETE');self.assertEqual(sum(v['state']=='DONE' for v in ledger['units'].values()),6)
            for u in A.plan(work)['units']:
                result,objects=A.read_unit(work,u,objects=True);self.assertEqual(result['geometry']['N_intersect'],u['expected_object_count']);self.assertEqual(result['raw']['state'],'MISSING');self.assertIsNone(result['guard']['N_guard']);self.assertFalse(result['scientific_qualification'])
        finally:project.close()
    def test_same_size_corruption_does_not_pass_received_hash(self):
        p=self.unit_path().parent/'labels_core.ome.tif';raw=p.read_bytes();p.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
        with self.assertRaises(RouteError) as e:resolve_segmentation(self.received)
        self.assertEqual(e.exception.code,'ANALYSIS_RETURN_CHANGED')
    def test_resealed_core_must_still_equal_context(self):
        u=self.unit_path();p=u.parent/'labels_core.ome.tif';a=tifffile.imread(p);a.flat[0]=2147483649;tifffile.imwrite(p,a,metadata=dict(axes='ZYX'),photometric='minisblack',compression='deflate');reseal(self.received,u)
        with self.assertRaises(RouteError) as e:resolve_segmentation(self.received)
        self.assertEqual(e.exception.code,'ANALYSIS_RETURN_CORE')
    def test_unproven_support_cannot_become_all_ones(self):
        p=self.unit_path();v=read(p);v['files']['input/observation_support.ome.tif']='a'*64;atomic_json(p,v);reseal(self.received,p)
        with self.assertRaises(RouteError) as e:resolve_segmentation(self.received)
        self.assertEqual(e.exception.code,'ANALYSIS_RETURN_SUPPORT')
    def test_resealed_foreign_profile_is_rejected(self):
        u=self.unit_path();p=u.parent/'profile.json';v=read(p);v['parameters']['tau_iou']/=2;atomic_json(p,v);reseal(self.received,u)
        with self.assertRaises(RouteError) as e:resolve_segmentation(self.received)
        self.assertEqual(e.exception.code,'ANALYSIS_RETURN_BINDING')
    def test_duplicate_remote_and_traversal_are_not_new_authority(self):
        p=self.received/'RETURN_INDEX.json';v=read(p);v['files']['other.json']=dict(v['files']['project/report.json']);atomic_json(p,v)
        with self.assertRaises(RouteError) as e:resolve_segmentation(p)
        self.assertEqual(e.exception.code,'ANALYSIS_RETURN_DUPLICATE');v['files'].pop('other.json');v['files']['../escape']=dict(v['files']['project/report.json'],remote='escape');atomic_json(p,v)
        with self.assertRaises(RouteError) as e:resolve_segmentation(p)
        self.assertEqual(e.exception.code,'ANALYSIS_RETURN_PATH')
    def test_parent_symlink_cannot_supply_received_payload(self):
        folder=self.unit_path().parent;new=self.root/'outside';shutil.move(folder,new);folder.symlink_to(new,target_is_directory=True)
        with self.assertRaises(RouteError) as e:resolve_segmentation(self.received)
        self.assertEqual(e.exception.code,'ANALYSIS_RETURN_PATH')
    def test_partial_and_valid_empty_remain_distinct(self):
        p=self.received/'project/report.json';v=read(p);row=next(r for r in v['rows'] if r['objects']>0);row.update(unit=None,unit_sha256=None,state='PENDING',reason='EXPECTED_NOT_RECEIVED');v['completed_units']-=1;atomic_json(p,v);reseal(self.received);index=read(self.received/'RETURN_INDEX.json');index['complete']=False;atomic_json(self.received/'RETURN_INDEX.json',index)
        descriptor=resolve_segmentation(self.received);self.assertEqual(sum(u['state']=='MISSING' for u in descriptor['units']),1);self.assertTrue(any(u.get('expected_object_count')==0 and u['state']=='READY' for u in descriptor['units']));self.assertEqual(len(descriptor['units']),6)
    def test_oversized_TIFF_header_is_rejected_before_pixel_allocation(self):
        u=resolve_segmentation(self.received)['units'][0];allocate=Mock(side_effect=AssertionError('Must not allocate pixels'))
        with patch('czi_route.analysis_received.tifffile.TiffFile') as tf:
            tf.return_value.__enter__.return_value.series=[SimpleNamespace(shape=(2**30,8,8),dtype=np.dtype(np.uint32),asarray=allocate)]
            with self.assertRaises(RouteError) as error:load_unit(u)
        self.assertEqual(error.exception.code,'ANALYSIS_RETURN_TIFF_GRID');allocate.assert_not_called()
    def test_boolean_biological_n_is_not_an_integer_identity(self):
        p=self.unit_path();v=read(p);v['biological_n']=True;atomic_json(p,v);reseal(self.received,p)
        with self.assertRaises(RouteError) as error:resolve_segmentation(self.received)
        self.assertEqual(error.exception.code,'ANALYSIS_RETURN_UNIT')
    def test_preflight_explains_existing_process_swap_without_raising_budget(self):
        descriptor=resolve_segmentation(self.received)
        with patch('czi_route.analysis.process_resources',return_value=dict(RSS_bytes=100*1024**2,swap_bytes=1024**2)):
            value=A.resources_preflight(descriptor['units'],dict(swap_MiB=0),self.root)
        self.assertFalse(value['ready']);self.assertEqual(value['reason'],'CURRENT_PROCESS_SWAP');self.assertEqual(value['resources']['swap_MiB'],0)
    def test_pause_saves_current_resource_evidence(self):
        project=Project(self.root/'workspace',title='Resource evidence')
        try:
            work=A.create_analysis(project,[resolve_segmentation(self.received)]);A.control(work,'PAUSE');state=A.execute_analysis(work)
            self.assertEqual(state['state'],'PAUSED');self.assertEqual(state['reason'],'OWNER_PAUSE');self.assertIn('RSS_bytes',state['resource_usage']);self.assertIn('disk_bytes',state['resource_usage'])
        finally:project.close()

if __name__=='__main__':unittest.main()
