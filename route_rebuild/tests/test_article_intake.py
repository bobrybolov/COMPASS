"""Numerical authority, interrupted returns and offline reuse in the F02 entry point."""
from copy import deepcopy
import csv
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np

from czi_route import article_intake as A, experiment_comparison as E, experiment_manager as M
from czi_route import article_intake_check as C, article_intake_tables as T
from czi_route.article_intake_io import Store, archive, disk_plan, member
from czi_route.analysis_contracts import sealed, write_rows, commit
from czi_route.article_inventory import read_catalog
from czi_route.core import atomic_json, file_hash, RouteError, TARGETS
from czi_route.experiment_full_run import article_recovery, owner
from test_article_inventory import field, digest


class Intake(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.inc = Path(tmp.name)/'exp', Path(tmp.name)/'incoming'
        self.inc.mkdir()
        self.cat = self.inc/'catalog.json'
        M.create(self.root,'fixture')
        self.pid = 'uuid-fixture'
        self.rows = field()
        d = self.inc/'dataset'
        tab = d/'tables'
        parents = []
        for r in self.rows:
            n = dict(file=dict(bytes=184,sha256=r['source_sha']),scene=r['capture'],
                     registration=r['registration'],spacing_zyx_um=r['native_pitch'],
                     coordinate_error_xyz_um=r['uncertainty'])
            parents.append(dict(project_id=self.pid,generation_id='g',scene_id=r['scene'],target=r['target'],
                native=n,grid=r['grid'],unit_key=r['unit'],labels=r['label'],support=None,method=r['method'],
                mode=r['mode'],model_sha256=r['model'],observed_support_authority=r['authority'],
                prepared_input_sha256=digest('W'),inference_profile_sha256=digest('N'),
                preparation_sha256=digest('recipe'),profile_sha256=digest('profile'),runtime={'engine':'v1'}))
        tables = {k:write_rows(tab,k.lower(),v) for k,v in [('MODEL_PROVENANCE',parents),
                  ('SUPPORTS',[dict(unit_key=r['unit'],N=0) for r in self.rows])]}
        snap = sealed(dict(schema='compass.dataset-analysis-snapshot/1',project_id=self.pid,source_plan_id=digest('plan'),
                           generation_id='g',cohort_id='q',snapshot_id='case',tables=tables))
        atomic_json(d/'snapshot.json',snap)
        commit(d,['snapshot.json',*['tables/'+p.name for p in tab.iterdir()]],binding={'snapshot_id':'case'},kind='DATASET_NUMERIC')
        self.ref = dict(id=digest('binding'),numeric_id=snap['id'],source_project_id=self.pid,alias_id=None,
                        generation='g',cohort_id='q',scenes=1,sources={'dataset':str(d)})
        for row in self.rows:
            row['snapshot'] = snap['id']
        ref = self.ref
        E.update(self.root,self.rev(),lambda _,draft:draft['bindings'].update({self.pid:[ref]}))
        self.selected = {self.pid:ref['id']}
        self.binding = dict(project_id=self.pid,numeric_id=snap['id'],scenes=1,label='mouse')
        self.write()

    def rev(self):
        return E.revisions(*E.inspection_context(self.root))

    def write(self):
        atomic_json(self.cat,self.rows)
        self.preview = read_catalog(self.cat,[self.binding])

    def register(self, **opts):
        return A.register(self.root,self.cat,self.inc,self.preview,self.selected,expected=self.rev(),**opts)

    def test_native_offline_idempotent_and_tampered_cache(self):
        ref,v = self.register()
        rev = self.rev()
        self.assertEqual(self.register()[0],ref)
        self.assertEqual(self.rev(),rev)
        self.assertEqual(v['producer'],'DATASET')
        self.assertEqual(v['coverage']['GT']['available'],0)
        self.assertEqual(v['actions'],{'REUSE_TABLE':3})
        self.inc.rename(self.inc.with_name('offline'))
        self.assertEqual(A.open_result(self.root,ref)['id'],v['id'])
        k = self.rows[0]['unit']
        self.assertEqual(article_recovery(self.root,ref,{k:{}})[k],'REUSE_TABLE')
        (self.root/v['files']['derived/unit-ledger.json']['file']).write_bytes(b'bad')
        with self.assertRaises(RouteError):
            A.open_result(self.root,ref)

    def test_native_grid_model_coverage_and_stale_revision(self):
        initial = deepcopy(self.rows)
        for mutate in (lambda r:r['grid']['core_source_z'].pop(),lambda r:r.update(method='U0'),
                       lambda r:r['label'].update(sha256=digest('foreign')),lambda r:r.update(unit=digest('different'+r['target']))):
            self.rows = deepcopy(initial)
            for r in self.rows: mutate(r)
            self.write()
            with self.assertRaises(RouteError):
                self.register()
        self.rows = initial
        self.rows.pop()
        self.write()
        with self.assertRaises(RouteError): self.register()
        self.assertFalse(E.inspection_context(self.root)[1].get('article_supplements'))

    def test_interrupted_resume_disk_and_concurrent_owner(self):
        def boundary():
            if (self.root/'objects').is_dir() and len(list((self.root/'objects').glob('[0-9a-f]*'))) >= 2:
                raise InterruptedError()
        with self.assertRaises(InterruptedError): self.register(boundary=boundary)
        self.assertEqual(A.status(self.root)['stage'],'INTERRUPTED')
        self.assertFalse(E.inspection_context(self.root)[1].get('article_supplements'))
        with owner(A.staging(self.root)), self.assertRaises(RouteError): self.register()
        with patch('czi_route.article_intake_io.shutil.disk_usage') as usage:
            usage.return_value.free = 0
            with self.assertRaises(RouteError): self.register()
        self.register()
        self.assertEqual(disk_plan(3,[5,7],11,13)['peak'],39)

    def test_unsafe_members_and_duplicate_receipt(self):
        dst = self.inc/'z.zip'
        with ZipFile(dst,'w') as z:
            z.writestr('a',b'x');z.writestr('A',b'y')
        with self.assertRaises(RouteError), archive(dst): pass
        (self.inc/'link').symlink_to(self.root,target_is_directory=True)
        for name in ('link/y','../x','/x','a//b','a/./b'):
            with self.assertRaises(RouteError): member(self.inc,name)
        store = Store(self.root)
        store.data('nested/a',{})
        with self.assertRaises(RouteError): store.data('nested/A',{})

    def test_same_shape_foreign_check_is_rejected(self):
        d = self.inc/'check'
        d.mkdir()
        case = dict(case='k',animal='mouse',scene='scene',CZI_SHA256=digest('foreign'))
        inputs = sealed(dict(schema='article.check-inputs/1',CHECK_used_for_selection=False,
                             operator_sha256=digest('op'),article_intake_id=digest('input'),cases=[case]))
        atomic_json(d/'inputs.json',inputs)
        with self.assertRaises(RouteError): self.register()
        self.assertFalse(E.inspection_context(self.root)[1].get('article_supplements'))

    def test_npz_roles_shape_and_persistent_ids(self):
        f = self.inc/'arrays.npz'
        data = {role+'_'+t:np.zeros((2 if role in ('GT','SUPPORT') else 3,4,4),dtype=dt)
                for t in TARGETS for role,dt in [('W','f4'),('RAW','f4'),('GT','u4'),('SUPPORT','?')]}
        for t in TARGETS:
            data['SUPPORT_'+t][:] = True
            data['GT_'+t][:,1,1] = 513
        case = dict(core_z=[1,2],source_z=[0,1,2])
        grid = self.rows[0]['grid']
        np.savez(f,**data)
        C._arrays(f,case,grid)
        for dt in ('i4','f4'):
            np.savez(f,**(data|{'GT_'+TARGETS[0]:data['GT_'+TARGETS[0]].astype(dt)}))
            with self.assertRaises(RouteError): C._arrays(f,case,grid)
        data['SUPPORT_'+TARGETS[0]][0,1,1] = False
        np.savez(f,**data)
        with self.assertRaises(RouteError): C._arrays(f,case,grid)

    def test_check_partial_and_wrong_logical_row(self):
        folder = self.inc/'check';folder.mkdir()
        cid=digest('input')
        logical=dict(case='a',animal='mouse',target=TARGETS[0],input='W',model='BASE')
        plan=sealed(dict(schema='article.check-plan/1',inputs_id=cid,operator_sha256=digest('op'),
                         assembly_recipe_sha256=digest('profile'),CHECK_used_for_selection=False,roster=[logical]))
        atomic_json(folder/'plan.json',plan)
        def write(state):
            row=dict(logical,state='NOT_RUN_OR_WAIT_MODEL',AP50=None,AP75=None)
            if state:row['case']='foreign'
            report=dict(schema='article.check-report/1',plan_id=plan['id'],state='PARTIAL',completed=0,expected=1,
                        missing=1,rows=[row],summaries=[],CHECK_used_for_selection=False,scientific_qualification=False)
            atomic_json(folder/'report.json',report)
            with (folder/'fields.csv').open('w',newline='') as stream:
                csvw=csv.DictWriter(stream,fieldnames=row);csvw.writeheader();csvw.writerow(row)
            atomic_json(folder/'report-commit.json',dict(sha256=file_hash(folder/'report.json'),fields_sha256=file_hash(folder/'fields.csv'),
                                                        summary_sha256=None,completed=0,expected=1))
        write(False)
        args=(self.inc,Store(self.root),{'a':{'animal':'mouse'}},cid)
        self.assertEqual(C._report(*args)['state'],'PARTIAL')
        write(True)
        with self.assertRaises(RouteError): C._report(self.inc,Store(self.root),args[2],cid)

    def test_recovery_priorities(self):
        from czi_route.article_intake_sources import stage_keys,reuse
        u=dict(source_sha='src',W='w',grid={'z':1},capture={'S':0},normalization='n',model='m',
               runtime='r',method='g0',profile='p',domain='d')
        def keys(row=u, **updates):
            return stage_keys(row,**(dict(xy='x',volume='v',gt='g',metric='ap')|updates))
        old=keys()
        opts=dict(table=True,mask=True,xy=True,inputs=True)
        self.assertEqual(reuse(old,keys(),**opts),'REUSE_TABLE')
        self.assertEqual(reuse(old,keys(gt='changed'),**opts),'REMEASURE_MASK')
        self.assertEqual(reuse(old,keys(u|{'profile':'new'}),**opts),'REASSEMBLE_XY')
        self.assertEqual(reuse(old,keys(u|{'model':'new'}),**opts),'INFER')
        self.assertEqual(reuse({}, {}, **opts),'WAIT_INPUT')

    def test_corrupt_gzip_and_partial_return(self):
        d=self.inc/'article-tables';d.mkdir()
        with self.assertRaises(RouteError):self.register()
        bad=self.inc/'corrupt'
        bad.write_bytes(gzip.compress(b'x')[:-3])
        with self.assertRaises((EOFError,OSError,RouteError)):list(T.table_rows(bad,'field-domains.csv.gz'))


    def test_field_receipt_and_conditional_reuse(self):
        d = self.inc/'biology/mouse';d.mkdir(parents=True)
        ctl = self.inc/'receipts';ctl.mkdir()
        code = digest('operator')
        common = sealed(dict(schema='test.common/1',measure=4))
        guard = common['id']
        atomic_json(self.inc/'common-profile-verified.json',common)
        atomic_json(self.inc/'article-field-producers.json',sealed(dict(schema='compass.article-field-producers/1',
                    catalog_sha256=self.preview['sha256'],programs=dict(plan=code))))
        atomic_json(ctl/'inputs-ready.json',dict(id=digest('input'),source=code,overlap=[],
            train_fields=2,check_fields=4,distinct_train_CZI=2,distinct_check_CZI=4))
        r = self.rows[0]
        channels = {v['target']:dict(unit=v['unit'],labels=v['label']['sha256'],weights=v['model'],
                    method=v['method'],mode=v['mode'],objects=[]) for v in self.rows}
        field_record=dict(schema='compass.article-local-field/1',animal='mouse',scene='scene',source_sha256=r['source_sha'],
                          selectors=r['selector'],grid=r['grid'],guard=guard,channels=channels)
        f=d/'scene.json.gz';f.write_bytes(gzip.compress(json.dumps(field_record).encode()))
        receipt=dict(sha256=file_hash(f),animal='mouse',scene='scene',counts={t:0 for t in TARGETS},
                     binding=dict(source=code,plan=digest('plan'),guard=guard,program=code,
                                  units={t:v['unit'] for t,v in channels.items()}))
        atomic_json(d/'scene.json.receipt.json',receipt)
        ref,v=self.register()
        self.assertEqual(v['guards'],[guard])
        old=self.rev()
        for k in ('source','plan','program','guard'):
            conflict=deepcopy(receipt)
            conflict['binding'][k]=digest('other')
            atomic_json(d/'scene.json.receipt.json',conflict)
            with self.assertRaises(RouteError): self.register()
            self.assertEqual(self.rev(),old)
        atomic_json(d/'scene.json.receipt.json',receipt)
        f.write_bytes(f.read_bytes()[:-4])
        with self.assertRaises(RouteError): self.register()
        self.assertEqual(A.open_result(self.root,ref)['fields'],1)

    def test_legacy_receiver_requires_bytes_for_marked_units(self):
        from czi_route.remote_contracts import RemoteError
        name='returned-catalog.json';(self.inc/name).write_bytes(self.cat.read_bytes())
        art=dict(export_path=name,sha256=file_hash(self.inc/name),size_bytes=(self.inc/name).stat().st_size)
        d= self.inc/'receipts';d.mkdir()
        receipt=dict(schema='compass.receive/1',state='RECEIVED',expected_units=1,received_units=1,batch_id='id',
                     binding=dict(schema='compass.receive/1',batch_id='id',project_id=self.pid,server_id='server',
                                  workspace_id='space',source_hash=digest('code'),batch_source_hash=digest('code'),
                                  input_snapshot_sha256=digest('application')),
                     transfer={'workers':2},units=[dict(key='one',received=True,requested=[art],server_state='DONE')])
        atomic_json(d/'complete.json',receipt)
        atomic_json(self.inc/'export-receipt.json',dict(schema='compass.receive/1',state='RECEIVED',
                   file='receipts/complete.json',sha256=file_hash(d/'complete.json')))
        ref,v=self.register()
        self.assertEqual(v['transport']['received'],1)
        (self.inc/name).write_bytes(b'broken')
        with self.assertRaises((RouteError,RemoteError)): self.register()

    def test_fresh_roster_does_not_bypass_f01(self):
        old=self.rev()
        self.cat.write_bytes(self.cat.read_bytes()+b' ')
        with self.assertRaises(RouteError): self.register()
        self.assertEqual(old,self.rev())
        self.write()
        selected=self.selected.copy()
        selected[self.pid]=digest('a different registered revision')
        with self.assertRaises(RouteError):
            A.register(self.root,self.cat,self.inc,self.preview,selected,expected=old)

    def test_partial_numerical_tables_have_an_exact_program_and_source(self):
        root=self.inc/'article-tables';root.mkdir()
        seen={}
        for name,columns in T.COLUMNS.items():
            file=root/name
            op=gzip.open if name.endswith('.gz') else open
            with op(file,'wt',newline='') as stream:
                writer=csv.DictWriter(stream,fieldnames=columns.split())
                writer.writeheader()
                if name=='field-sha256.csv':
                    writer.writerow(dict(animal='mouse',scene='scene',sha256=digest('scene')))
            seen[name]=file_hash(file)
        receipt=dict(state='PARTIAL',roster=2,fields=1,files=seen,objects=[],common_guard=digest('guard'))
        atomic_json(root/'receipt.json',receipt)
        source=dict(schema='compass.article-table-producer/1',program_sha256=digest('prog'),
                    catalog_sha256=self.preview['sha256'],receipt_sha256=file_hash(root/'receipt.json'))
        atomic_json(root/'producer.json',source)
        fields={('mouse','scene'):{},('mouse','held'):{}}
        data, hashes=T.quantitative(self.inc,Store(self.root),fields,self.preview['sha256'])
        self.assertEqual((data['fields'],data['expected'],len(hashes)),(1,2,1))
        with self.assertRaises(RouteError):T.quantitative(self.inc,Store(self.root),fields,digest('foreign'))
        (root/'field-domains.csv.gz').write_bytes(b'partial')
        with self.assertRaises(RouteError):T.quantitative(self.inc,Store(self.root),fields,self.preview['sha256'])

    def test_committed_native_zip(self):
        place=self.inc/'datasets';place.mkdir()
        folder=Path(self.ref['sources']['dataset'])
        with ZipFile(place/(self.ref['numeric_id']+'.zip'),'w') as z:
            for p in folder.rglob('*'):
                if p.is_file():z.write(p,p.relative_to(folder).as_posix())
        folder.rename(self.inc/'hidden-original')
        _,v=self.register()
        self.assertEqual(v['producer'],'DATASET')
        self.assertEqual(v['fields'],1)

    def test_positive_volume_check_and_train_overlap(self):
        folder=self.inc/'check';folder.mkdir()
        sets={};train=[];held=[];cases=[]
        for i in range(6):
            scene='field'+str(i);part={}
            for row in field(scene=scene):
                part[row['target']]=row
                if i<2:
                    train.append(dict(biological_unit_id='mouse',scene_id=scene,target=row['target'],role='TRAIN',
                        provenance=dict(CZI_sha256=row['source_sha'],physical_selector=row['selector'],volume_IDs_confirmed=True)))
            sets['mouse',scene]=part
            if i<2:continue
            sample=next(iter(part.values()))
            held.append(dict(animal='mouse',scene=scene,source_sha256=sample['source_sha'],gt={t:digest('GT'+scene+t) for t in TARGETS}))
            f=folder/'inputs'/scene;f.mkdir(parents=True)
            data={role+'_'+t:np.full((2 if role in ('GT','SUPPORT') else 3,4,4),i if role!='SUPPORT' else 1,dtype=dt)
                  for t in TARGETS for role,dt in [('W','f4'),('RAW','f4'),('GT','u4'),('SUPPORT','?')]}
            np.savez(f/'arrays.npz',**data)
            c=dict(case=scene,animal='mouse',scene=scene,CZI_SHA256=sample['source_sha'],core_z=[1,2],source_z=[0,1,2],
                   spacing=sample['grid']['spacing_zyx_um'],native_pitch={t:sample['native_pitch'] for t in TARGETS},
                   W_source_sha256=digest('W'),RAW_source_sha256=sample['source_sha'],GT_source_sha256=held[-1]['gt'],
                   authority='HISTORICAL_OWNER_VOLUME_REFERENCE',arrays_sha256=file_hash(f/'arrays.npz'))
            atomic_json(f/'ready.json',c);cases.append(c)
        full=sealed(dict(code=digest('code'),parent_plan='p',parents=[],check=held,sources=train,CHECK_used_for_selection=False))
        atomic_json(self.inc/'inputs.json',full)
        cp=sealed(dict(schema='article.check-inputs/1',source=full['code'],article_intake_id=full['id'],cases=cases,
                       CHECK_used_for_selection=False,reference_bias='ARCHIVAL_MODEL_ASSISTED_NOT_BLIND_V03',
                       operator_sha256=digest('prepare')))
        atomic_json(folder/'inputs.json',cp)
        result,evidence=C.intake(self.inc,Store(self.root),sets)
        self.assertEqual((result['verified_arrays'],result['split'],result['origin'],len(evidence)),
                         (4,'VERIFIED','ARCHIVAL_MODEL_ASSISTED',12))
        self.assertTrue(all(v['scope']=='VOLUME_ID' and v['GT'] for v in evidence.values()))
        swapped=deepcopy(cases[0]);swapped['GT_source_sha256']=cases[1]['GT_source_sha256']
        atomic_json(folder/'inputs.json',sealed(dict(cp,cases=[swapped,*cases[1:]])))
        atomic_json(folder/'inputs'/swapped['case']/'ready.json',swapped)
        with self.assertRaises(RouteError):C.intake(self.inc,Store(self.root),sets)
        swapped['GT_source_sha256']={t:digest('unlinked'+t) for t in TARGETS}
        atomic_json(folder/'inputs.json',sealed(dict(cp,cases=[swapped,*cases[1:]])))
        atomic_json(folder/'inputs'/swapped['case']/'ready.json',swapped)
        _, held_back=C.intake(self.inc,Store(self.root),sets)
        self.assertTrue(all(held_back[r['unit']]['GT'] is None for r in sets['mouse',swapped['scene']].values()))
        changed=deepcopy(cases[0]);changed['CZI_SHA256']=train[0]['provenance']['CZI_sha256']
        atomic_json(folder/'inputs.json',sealed(dict(cp,cases=[changed,*cases[1:]])))
        with self.assertRaises(RouteError):C.intake(self.inc,Store(self.root),sets)
        # Same byte content and dimensions cannot place a held-out CZI in TRAIN.
        train[0]['provenance']['CZI_sha256']=held[0]['source_sha256']
        sets['mouse',train[0]['scene_id']][train[0]['target']]['source_sha']=held[0]['source_sha256']
        atomic_json(self.inc/'inputs.json',sealed(dict(full,sources=train)))
        with self.assertRaises(RouteError):C.intake(self.inc,Store(self.root),sets)

    def test_managed_portable_archive_retains_exact_article_objects(self):
        from czi_route import experiment_analysis_binding as B, experiment_portable as P
        from test_experiment_comparison import specimen, summary
        exp=self.root.parent/'managed'
        M.create(exp,'test',managed=True)
        pid=specimen(exp,'sample')
        path=self.root.parent/'sample-numeric'
        summary(path,pid,[10,20],[1000000,2000000])
        B.bind(exp,pid,path,expected=E.revisions(*E.inspection_context(exp)))
        base,cmp=E.inspection_context(exp)
        ref=cmp['bindings'][pid][-1]
        store=Store(exp)
        obj=store.data('measurements.json',[{'count':12}])
        project={k:ref[k] for k in ('id','numeric_id','source_project_id','alias_id')}
        value=sealed(dict(schema=A.SCHEMA,experiment_id=base['experiment_id'],projects={'mouse':dict(project,project_id=pid)},
                          files=store.files))
        def attach(_,draft):
            proof=E.store(exp,A.FOLDER,value)
            draft.setdefault('article_supplements',{})[value['id']]=proof
        cmp=E.update(exp,E.revisions(base,cmp),attach)
        proof=cmp['article_supplements'][value['id']]
        self.assertNotIn(obj['file'],P.preview(exp,'metadata-only')['files'])
        self.assertIn(obj['file'],P.preview(exp,'analysis-portable')['files'])
        out=self.root.parent/'exp.zip';dst=self.root.parent/'offline'
        P.export(exp,out,scope='analysis-portable')
        P.intake(out,dst)
        self.assertEqual(A.open_result(dst,proof)['id'],value['id'])
        (exp/obj['file']).write_bytes(b'broken')
        with self.assertRaises(RouteError):P.preview(exp,'analysis-portable')
