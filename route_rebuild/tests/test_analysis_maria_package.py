import json,tempfile,unittest,zipfile
from pathlib import Path
from unittest.mock import patch
from test_analysis_received import packet
from czi_route import analysis as A
from czi_route.analysis_sources import resolve_segmentation
from czi_route.analysis_contracts import read
from czi_route.analysis_maria_package import export_package,verify_package
from czi_route.project import Project


class MariaPackage(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.native,self.received=packet(self.root);self.project=Project(self.root/'work',title='Package closure');self.addCleanup(self.project.close)
        self.run=A.create_analysis(self.project,[resolve_segmentation(self.received)],resources=dict(RAM_MiB=1024,disk_MiB=2048,wall_seconds=180,cache_MiB=8,export_total_MiB=128))
        A.execute_analysis(self.run);self.report=self.run/read(self.run/'latest-report.json')['path']
    def test_closed_package_keeps_report_and_masks_exact_without_neural_calls(self):
        out=self.root/'handoff.zip'
        import os
        os.utime(self.report.parent/'report.html',ns=(0,0))
        with patch('czi_route.xy_volume_runtime.assemble',side_effect=AssertionError('No assembly')):export_package(self.report,out)
        v=verify_package(out);self.assertEqual(v['schema'],'compass.maria-package/1');self.assertEqual(v['measured_units'],6)
        self.assertFalse(v['raw_included']);self.assertFalse(v['scientific_qualification'])
        with zipfile.ZipFile(out) as z:
            self.assertEqual(z.read('analysis/report.json'),self.report.read_bytes())
            self.assertTrue(any(n.endswith('/labels_context.ome.tif') for n in z.namelist()))
            self.assertTrue(any(n.endswith('/PROJECT_IMAGES.json') for n in z.namelist()) or v['mask_packages'])
            self.assertTrue(all(not n.endswith(('.pth','.pt','.npz')) for n in z.namelist()))
        with self.assertRaises(Exception):export_package(self.report,out)
    def test_portable_project_keeps_data_only_maria_export(self):
        from czi_route.xy_volume_archive import export_analysis_archive

        archive=export_analysis_archive(self.native,self.root/'portable')
        root=A.create_analysis(self.project,[resolve_segmentation(archive['index'])],resources=A.plan(self.run)['resources'])
        A.execute_analysis(root)
        report=root/read(root/'latest-report.json')['path'];out=self.root/'native-handoff.zip'
        export_package(report,out)
        value=verify_package(out)
        self.assertEqual(value['measured_units'],6)
        self.assertTrue(any(row['file'].endswith('/input/image.ome.tif') for row in value['omitted']))
        with zipfile.ZipFile(out) as z:
            self.assertTrue(any(n.endswith('/labels_context.ome.tif') for n in z.namelist()))
            self.assertFalse(any(n.endswith('/image.ome.tif') for n in z.namelist()))
    def test_owned_export_process_keeps_exact_package_contract(self):
        from czi_route.analysis_report_jobs import execute
        from czi_route.analysis_contracts import file_hash
        before=file_hash(self.project.directory/'project.sqlite3');out=self.root/'owned-handoff.zip'
        self.assertEqual(execute('export_package',report_path=self.report,destination=out),out)
        value=verify_package(out);self.assertEqual(value['measured_units'],6)
        with zipfile.ZipFile(out) as z:self.assertEqual(z.read('analysis/report.json'),self.report.read_bytes())
        self.assertEqual(file_hash(self.project.directory/'project.sqlite3'),before)
    def test_corruption_and_extra_members_are_rejected(self):
        out=self.root/'handoff.zip';export_package(self.report,out)
        with zipfile.ZipFile(out,'a') as z:z.writestr('foreign.json','{}')
        with self.assertRaises(Exception):verify_package(out)
    def test_interruption_and_small_budget_never_publish_partial_zip(self):
        out=self.root/'handoff.zip'
        with self.assertRaises(Exception):export_package(self.report,out,maximum_MiB=.01)
        self.assertFalse(out.exists())
        def stop():raise RuntimeError('CANCELLED')
        with self.assertRaises(RuntimeError):export_package(self.report,out,boundary=stop)
        self.assertFalse(out.exists());self.assertEqual(list(self.root.glob('.maria-building-*.zip')),[])
    def test_optional_qc_comparison_closes_both_reports_without_losing_scenes(self):
        from czi_route.analysis_cohorts import create_cohort
        from czi_route.analysis_report import create_analysis_report
        original=read(self.report)['cohort'];scene=original['scene_rows'][0]['scene_id']
        cohort=create_cohort(self.run,{scene:dict(decision='EXCLUDE',reason='CONTROL: reviewed acquisition artefact',reviewed=True)},supersedes=original['id'])
        report=create_analysis_report(self.run,cohort['id']);out=self.root/'qc.zip';export_package(report,out)
        manifest=verify_package(out);comparison=manifest['qc_comparison']
        self.assertEqual(comparison['baseline']['cohort_id'],original['id']);self.assertEqual(comparison['selected']['cohort_id'],cohort['id'])
        self.assertEqual(len(manifest['units']),6);self.assertFalse(comparison['automatic_exclusion'])
        self.assertEqual(sum(not r['analysis_included'] for r in manifest['units']),3)
        with zipfile.ZipFile(out) as z:self.assertEqual(z.read('baseline-analysis/report.json'),self.report.read_bytes())
    def test_equal_scene_evidence_is_stored_once_with_both_legacy_references(self):
        from czi_route.analysis_cohorts import create_cohort
        from czi_route.analysis_contracts import file_binding
        from czi_route.analysis_report import create_analysis_report
        from czi_route.analysis_maria_transfer import legacy_preflight
        original=read(self.report)['cohort'];decisions={}
        for i,row in enumerate(original['scene_rows']):
            source=self.root/f'fixture-evidence-{i}.json';source.write_bytes(b'{"synthetic":true}\n')
            decisions[row['scene_id']]=dict(decision='INCLUDE',reason='SYN equality',reviewed=True,
                   evidence=[dict(role='AF488_REVIEW_EVIDENCE',binding=file_binding(source))])
        cohort=create_cohort(self.run,decisions,supersedes=original['id'])
        report=create_analysis_report(self.run,cohort['id']);out=self.root/'legacy-shared-evidence.zip'
        preview=legacy_preflight(report,out);export_package(report,out);m=verify_package(out)
        self.assertEqual(preview['manifest_id'],m['id'])
        refs=m['qc_comparison']['evidence'];self.assertEqual(len(refs),2)
        self.assertEqual(len({r['scene_id'] for r in refs}),2)
        self.assertEqual(len({r['file'] for r in refs}),1)
        with zipfile.ZipFile(out) as z:self.assertEqual(z.read(refs[0]['file']),b'{"synthetic":true}\n')
    def test_sealed_value_qc_profile_is_closed_without_an_external_file_binding(self):
        from czi_route.analysis_contracts import sealed,identity
        from czi_route.analysis_cohorts import create_cohort
        from czi_route.analysis_report import create_analysis_report
        from czi_route.analysis_qc import P16
        old=A.plan(self.run);profile=sealed(dict(schema='compass.analysis-qc-profile/1',basis=old['units'][0].get('logit_basis'),reference_role='TRAIN',thresholds=P16))
        root=A.create_analysis(self.project,[resolve_segmentation(self.received)],dict(route_qc=profile),resources=old['resources']);A.execute_analysis(root)
        original=read(root/read(root/'latest-report.json')['path'])['cohort'];scene=original['scene_rows'][0]['scene_id']
        cohort=create_cohort(root,{scene:dict(decision='EXCLUDE',reason='SYN_PROFILE_CONTROL')},supersedes=original['id'])
        report=create_analysis_report(root,cohort['id']);out=self.root/'profile-qc.zip';export_package(report,out)
        comparison=verify_package(out)['qc_comparison']
        self.assertIsNone(comparison['profile']);self.assertEqual(comparison['profile_inline'],dict(value=profile,sha256=identity(profile)))
    def test_current_build_selection_reuses_numbers_and_never_refits_classifiers(self):
        from czi_route.analysis_cohorts import create_cohort,read_cohort
        from czi_route.analysis_selection_execute import recalculate_selection
        original=read(self.report)['cohort'];scene=original['scene_rows'][0]['scene_id']
        cohort=create_cohort(self.run,{scene:dict(decision='EXCLUDE',reason='CONTROL: reviewed artefact',reviewed=True)},supersedes=original['id'])
        saved=self.report.read_bytes()
        with (patch('czi_route.analysis._compute_unit',side_effect=AssertionError('No numeric-unit repeat')),
              patch('czi_route.analysis_cluster_stage.fit_clusters',side_effect=AssertionError('No classifier refit'))):
            result=recalculate_selection(self.project,self.run,cohort['id'])
        self.assertEqual(result['state'],'COMPLETE');root=Path(result['root'])
        self.assertNotEqual(root,self.run);self.assertEqual(read_cohort(root,result['cohort_id'])['included_scenes'],[s for s in original['included_scenes'] if s!=scene])
        self.assertEqual(self.report.read_bytes(),saved)
        self.assertFalse(result['cluster_refit'])
    def test_selection_pause_and_resume_keep_the_original_writer_and_same_request(self):
        from czi_route.analysis_cohorts import create_cohort
        from czi_route.analysis_selection_execute import recalculate_selection,continue_selection
        original=read(self.report)['cohort'];scene=original['scene_rows'][0]['scene_id']
        cohort=create_cohort(self.run,{scene:dict(decision='EXCLUDE',reason='CONTROL_PAUSE')},supersedes=original['id'])
        def progress(**value):
            if value.get('stage')=='SELECTION_CREATED':A.control(value['root'],'PAUSE')
        paused=recalculate_selection(self.project,self.run,cohort['id'],progress=progress)
        self.assertEqual(paused['state'],'PAUSED');root=Path(paused['root'])
        self.assertEqual(read(root/'selection-request.json')['stage'],'BASELINE')
        A.control(root,'RUN')
        with patch('czi_route.analysis._compute_unit',side_effect=AssertionError('No unit repetition')):
            result=continue_selection(root)
        self.assertEqual(result['state'],'COMPLETE');self.assertEqual(read(root/'selection-request.json')['stage'],'DONE')
        count=len(list((root/'cohorts').glob('*.json')))
        with patch('czi_route.analysis.execute_analysis',side_effect=AssertionError('DONE must only read')):
            self.assertEqual(continue_selection(root)['state'],'COMPLETE')
        self.assertEqual(len(list((root/'cohorts').glob('*.json'))),count)
    def test_exact_completed_measurements_take_precedence_over_old_repair_recipe(self):
        from czi_route.analysis_cohorts import create_cohort
        from czi_route.analysis_selection_execute import recalculate_selection
        cohort=create_cohort(self.run,{},supersedes=read(self.report)['cohort']['id'])
        with (patch('czi_route.analysis_native_repair.reuse',side_effect=AssertionError('Consumed legacy recipe must not be replayed')),
              patch('czi_route.analysis._compute_unit',side_effect=AssertionError('No new measurement'))):
            result=recalculate_selection(self.project,self.run,cohort['id'])
        self.assertEqual(result['state'],'COMPLETE')


if __name__=='__main__':unittest.main()
