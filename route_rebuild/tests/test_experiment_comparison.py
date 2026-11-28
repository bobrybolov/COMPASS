"""Comparison contracts exercised using committed, hand-checkable Dataset inputs."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from czi_route import analysis_dataset as D, experiment_manager as Registry
from czi_route import analysis_scenarios as Scenarios
from czi_route import experiment_analysis_binding as B, experiment_comparison as E
from czi_route import experiment_comparison_metrics as M, experiment_comparison_report as R
from czi_route.analysis_contracts import RouteError, atomic_json, commit, sealed, write_rows
from czi_route.project import Project
from czi_route.remote_contracts import RemoteError


AF488, AF647, DAPI = M.TARGETS


def specimen(root, label, *, environment='SYNTHETIC'):
    folder=root.parent/label
    project=Project(folder,title=label)
    pid=project.meta('id')
    project.close()
    Registry.add_project(root,folder,label,environment=environment)
    return pid


def summary(folder, pid, counts, volumes, *, environment='SYNTHETIC',
            mask_fraction=.1, family='scope-A', whole_mean=10., model='a'*64):
    ids=[f'scene-{i}' for i in range(len(counts))]
    scenes=[dict(scene_id=scene,decision='INCLUDE',included=True) for scene in ids]
    supports=[]
    provenance=[]
    for scene,n,v in zip(ids,counts,volumes,strict=True):
        for i,t in enumerate(M.TARGETS):
            unit=scene+'-'+t
            provenance.append(dict(project_id=pid,scene_id=scene,target=t,model_sha256=model,
                route='XY',mode='BASE',method='G0',profile_sha256='b'*64,
                inference_profile_sha256='c'*64,model_input_contract_sha256='d'*64))
            for domain in ('CORE','COMMON_ROI','T_COMMON'):
                for depth in M.DEPTHS:
                    k=1 if depth==M.DEPTHS[0] else 2
                    vol,vm=v*k,v*k*mask_fraction
                    number=(n+i)*k
                    raw=dict(V_RAW=vol,Vm_RAW=vm,Vc_RAW=vol-vm,
                             Jw=vol*whole_mean,Jm=vm*whole_mean,Jc=(vol-vm)*whole_mean,Jn=0.,Vn=vm)
                    known=domain!='T_COMMON'
                    row=dict(scene_id=scene,unit_key=unit,target=t,domain=domain,domain_id=scene+'-'+domain,
                        family=family,variant='BASE',filter='ALL_IDS',depth=depth,support_key=unit+domain+depth,
                        V=vol if known else None,Vm=vm if known else None,state='OBSERVED' if known else 'MISSING',
                        reason=None if known else 'TISSUE_SUPPORT_UNKNOWN',
                        N_anchor=number if known else None,N_intersect=number+k if known else None,
                        N_P10=max(0,number-k) if known else None,eligible_IDs=n+i if known else 0,
                        raw_IDs=n+i if known else 0,net_IDs=n+i if known else 0,
                        raw_support=raw if known else None,scale={'k':2.},
                        digital_statistics={'WHOLE':{'minimum':0.,'maximum':whole_mean}} if known else {})
                    supports.append(row)
    folder.mkdir(parents=True)
    tables={k:write_rows(folder/'tables',k.lower(),v) for k,v in (
        ('SCENES',scenes),('MODEL_PROVENANCE',provenance),('SUPPORTS',supports))}
    value=sealed(dict(schema=D.SCHEMA,snapshot_id=folder.name,project_id=pid,biological_n=1,cohort_id='qc-'+pid,
        generation_id='generation-'+pid,environment=environment,owner_acceptance=True,tables=tables,
        summary=dict(units=len(provenance),scenes=len(ids),cohorts={k:dict(scene_ids=ids) for k in M.COHORTS})))
    atomic_json(folder/'snapshot.json',value)
    commit(folder,['snapshot.json',*['tables/'+part['file'] for t in tables.values() for part in t['shards']]],
        binding=dict(snapshot_id=value['snapshot_id']),kind='DATASET_NUMERIC')
    return value


def init(root, *, managed=False):
    Registry.create(root,'SYN · независимые единицы',expected_n=2,managed=managed)
    a=specimen(root,'SYN-A')
    b=specimen(root,'SYN-B')
    factor=dict(factor_id='exposure',label='Воздействие',kind='categorical',role='FACTOR',
        levels=[dict(level_id='control',label='Контроль'),dict(level_id='treated',label='Воздействие')])
    design=E.design([factor],[dict(values={'exposure':v},expected=1) for v in ('control','treated')])
    E.save_design(root,design,{a:dict(values={'exposure':'control'}),b:dict(values={'exposure':'treated'})},
                  expected=versions(root))
    return a,b


def versions(root):
    return E.revisions(Registry.read(root),E.read_registry(root))


def request(**kw):
    term=lambda i,w,c:dict(term_id=i,coefficient=c,any=[[dict(factor_id='exposure',op='eq',value=w)]])
    return dict(query=kw,terms=[term('A','control',-1),term('B','treated',1)],reference='A',environment='SYNTHETIC')


class Comparisons(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work=Path(self.temp.name)
        self.root=self.work/'experiment'
        self.a,self.b=init(self.root)
        self.one=self.work/'numeric-a'
        self.two=self.work/'numeric-b'
        summary(self.one,self.a,[10,20],[1e6,3e6])
        summary(self.two,self.b,[20,30],[1e6,3e6],family='scope-B',whole_mean=20.)
        B.bind(self.root,self.a,self.one,expected=versions(self.root))

    def compare(self, req):
        return M.compare(self.root,Registry.read(self.root),E.read_registry(self.root),req)[1]

    def attach_second(self):
        B.bind(self.root,self.b,self.two,expected=versions(self.root))

    def test_partial_to_pinned_and_40_um(self):
        q=request()
        waiting=self.compare(q)
        self.assertEqual(waiting['observations'][self.b]['reason'],'WAIT_ANALYSIS')
        self.assertEqual(waiting['observations'][self.a]['value'],7500.)
        self.assertIsNone(waiting['estimate'])
        self.attach_second()
        fixed=E.freeze(self.root,q,expected=versions(self.root))
        self.assertEqual((fixed['estimate'],fixed['fold'],fixed['p_value']), (5000.,5/3,None))
        original=E.read_registry(self.root)
        design=original['design']
        design['factors'][0]['label']='Переименование'
        E.save_design(self.root,design,{},expected=versions(self.root))
        self.assertEqual(self.compare(q)['id'],fixed['id'])
        revised=self.compare(request(metric='N',depth=M.DEPTHS[1]))
        a=revised['observations'][self.a]
        self.assertEqual((a['observed_value'],a['value'],a['value_kind']),(30,60.,'SCENARIO_ESTIMATE'))
        self.assertEqual(E.load(self.root,original['snapshots'][fixed['id']],E.SNAPSHOT),R.validate_snapshot(fixed))

    def test_exact_pair_and_missing_tissue(self):
        self.attach_second()
        r=self.compare(request(metric='RATIO_N_RESIDUAL',target=f'{AF488}/{AF647}',domain='COMMON_ROI'))
        self.assertAlmostEqual(r['observations'][self.a]['value'],(30/3.6e6)/(32/4e6))
        r=self.compare(request(metric='DENSITY',domain='T_COMMON'))
        self.assertEqual(r['observations'][self.a]['reason'],'TISSUE_SUPPORT_UNKNOWN')
        self.assertIsNone(r['estimate'])

    def test_standardized_strata(self):
        self.attach_second()
        path=self.work/'strata.csv'
        path.write_text('scene_id,stratum\nscene-0,h1\nscene-1,h2\n')
        proof=Registry.capture(self.root,path)
        change=dict(strata=E.read_strata(path),strata_evidence=proof)
        E.save_design(self.root,E.read_registry(self.root)['design'],{self.a:change,self.b:change},expected=versions(self.root))
        q=request()
        q['normalization']=dict(strata_weights=dict(h1=.5,h2=.5))
        result=self.compare(q)
        self.assertAlmostEqual(result['observations'][self.a]['value'],(10000.+20000/3)/2)
        self.assertEqual(result['observations'][self.a]['observed_value'],7500.)
        q['normalization']['strata_weights']=dict(h1=.5,unknown=.5)
        self.assertIsNone(self.compare(q)['estimate'])

    def test_calibration_and_model_confounding(self):
        self.attach_second()
        q=request(metric='RAW_WHOLE_MEAN')
        blocked=self.compare(q)
        self.assertIn('RAW_SCALE_UNRESOLVED',blocked['reasons'])
        self.assertEqual(blocked['observations'][self.b]['observed_value'],20.)
        evidence=self.work/'reference.txt'
        evidence.write_text('SYN fixture calibration')
        proof=Registry.capture(self.root,evidence)
        scales=[dict(target=AF488,family=k,a=a,b=2.,range_ADU=[0.,40.])
                for k,a in (('scope-A',1.),('scope-B',.5))]
        calibration=sealed(dict(schema=M.PREDICTION,scale_unit='reference',background_policy='SYN',
            evidence=proof,qualification='VERIFIED_REFERENCE',families=scales))
        q['normalization']=dict(raw_calibration=calibration)
        result=self.compare(q)
        self.assertEqual(result['estimate'],0.)
        self.assertEqual(result['observations'][self.a]['value'],12.)
        q['normalization']['raw_calibration']=sealed(dict(calibration,families=[scales[0],dict(scales[1],range_ADU=[0.,19.])]))
        self.assertIsNone(self.compare(q)['estimate'])
        new=self.work/'new-weights'
        summary(new,self.b,[20,30],[1e6,3e6],model='9'*64)
        B.bind(self.root,self.b,new,expected=versions(self.root))
        q=request()
        q['normalization']=dict(mode='COMMON_FROZEN')
        result=self.compare(q)
        self.assertIn('MEASUREMENT_CONFOUNDED:'+AF488+':model_sha256',result['reasons'])
        self.assertIsNone(result['estimate'])

    def test_binding_portability_and_stale_writer(self):
        old=versions(self.root)
        other=self.work/'numeric.zip'
        with ZipFile(other,'w') as z:
            for path in self.one.rglob('*'):
                if path.is_file():
                    z.write(path,path.relative_to(self.one))
        result,_=B.bind(self.root,self.a,other,expected=old)
        self.assertEqual(versions(self.root),old)
        self.assertEqual(E.read_registry(self.root)['bindings'][self.a][-1]['id'],result['id'])
        with self.assertRaisesRegex(RouteError,'отдельным образцом'):
            B.bind(self.root,self.b,self.one,expected=old)
        self.attach_second()
        with self.assertRaises(RouteError):
            E.freeze(self.root,request(),expected=old)
        with self.assertRaises(RemoteError):
            Registry.detach(self.root,self.a)
        ref=E.read_registry(self.root)['bindings'][self.a][-1]
        path=self.root/'comparison'/'bindings'/ref['id']
        shard=next(path.glob('supports-*.jsonl'))
        shard.write_text('{}\n')
        with self.assertRaises(RouteError):
            self.compare(request())

    def test_failed_head_publish_keeps_previous_revision(self):
        state=E.read_registry(self.root)
        from czi_route.xy_volume_acceptance import durable_json
        def interrupt(path,value):
            if Path(path).name=='HEAD.json':
                raise OSError('simulated interruption')
            return durable_json(path,value)
        with patch.object(E,'durable_json',interrupt), self.assertRaises(OSError):
            E.freeze(self.root,request(),expected=versions(self.root))
        self.assertEqual(E.read_registry(self.root),state)

    def test_scenario_uses_committed_scene_denominator(self):
        folder,snapshot=D.read_snapshot(self.one)
        parent=Scenarios._ref(folder,snapshot)
        path=self.work/'scenario'
        recipe=dict(domain='CORE',depth=M.DEPTHS[0],count_rule='N_anchor',cohort='QC_SELECTED',
                    correction=dict(mode='OFF'),censor='KEEP',scene_rule='FACTUAL',p16='ALL_IDS')
        case=dict(scenario_id='case',label='SYN scenario',recipe=recipe,state='OBSERVED',
                  summary=dict(retained=2),reason=None)
        supports=[dict(B.support(r,{}),included=True,scenario_id='case')
                  for r in D.rows(folder,snapshot,'SUPPORTS') if r['scene_id']=='scene-0'
                  and r['domain']=='CORE' and r['depth']==M.DEPTHS[0]]
        scenes=[dict(scenario_id='case',scene_id=f'scene-{i}',included=True) for i in range(2)]
        tables={k:write_rows(path/'tables',k.lower(),r) for k,r in (
            ('SCENARIO_SCENES',scenes),('SCENARIO_RECIPES',[case]),('SCENARIO_SUPPORTS',supports))}
        numeric=sealed(dict(schema=Scenarios.SCHEMA,run_id='scenario',parent=parent,runtime={},
            environment='SYNTHETIC',biological_n=1,confirmed_cohort_id=snapshot['cohort_id'],tables=tables))
        atomic_json(path/'scenarios.json',numeric)
        commit(path,Scenarios._files(tables)|{'scenarios.json'},
               binding=dict(run_id='scenario',parent=parent),kind='SCENARIOS_NUMERIC')
        B.bind(self.root,self.a,self.one,scenarios=path,expected=versions(self.root))
        result=self.compare(request(scenario=B.scenario_semantics(recipe)))
        observation=result['observations'][self.a]
        self.assertEqual((observation['coverage']['expected'],observation['coverage']['numeric']),(2,1))
        self.assertEqual(observation['value'],10000.)
        self.assertFalse(observation['eligible'])

    def test_zip_rejects_unicode_collisions_and_path_escape(self):
        for names in (['snapshot.json','../out'],['tables/RAW.jsonl','tables/raw.jsonl']):
            path=self.work/'unsafe.zip'
            with ZipFile(path,'w') as z:
                for name in names:
                    z.writestr(name,'{}')
            with self.assertRaisesRegex(RouteError,'Небезопасный член'):
                with B.source_paths(path):
                    self.fail('The unsafe input was accepted')

    def test_renamed_publication_links_to_exact_numeric_commit(self):
        from czi_route.analysis_dataset_report import SCHEMA, ATTACHMENT
        from czi_route.analysis_contracts import file_hash
        folder=self.work/'renamed-portable-report'
        folder.mkdir()
        with ZipFile(folder/ATTACHMENT,'w') as archive:
            for path in self.one.rglob('*'):
                if path.is_file():
                    archive.write(path,path.relative_to(self.one))
        _,numeric=D.read_snapshot(self.one)
        manifest=sealed(dict(schema=SCHEMA,snapshot_id=numeric['snapshot_id'],numeric_id=numeric['id'],
            numeric_commit=file_hash(self.one/'commit.json'),HTML='report.html',PDF='report.pdf',
            attachment=dict(file=ATTACHMENT,sha256=file_hash(folder/ATTACHMENT))))
        atomic_json(folder/'publication.json',manifest)
        (folder/'report.html').write_text('<!doctype html><title>SYN</title>')
        (folder/'report.pdf').write_bytes(b'%PDF-1.4\n')
        commit(folder,['publication.json','report.html','report.pdf',ATTACHMENT],
               binding=dict(snapshot_id=numeric['snapshot_id']),kind='DATASET_PUBLICATION')
        previous=E.read_registry(self.root)['bindings'][self.a][-1]['id']
        value,state=B.bind(self.root,self.a,folder,expected=versions(self.root))
        self.assertEqual(value['id'],previous)
        self.assertEqual(state['bindings'][self.a][-1]['presentations'][0]['id'],manifest['id'])

    def test_strict_profile_requires_frame_bound_to_selected_data(self):
        self.attach_second()
        bindings={pid:refs[-1]['id'] for pid,refs in E.read_registry(self.root)['bindings'].items()}
        frame=self.work/'frame.json'
        proof=sealed(dict(schema=M.FRAME,domains=['CORE'],bindings=bindings,
                          sampling_rule='SYN matched fields',overlap_policy='disjoint'))
        atomic_json(frame,proof)
        q=request()
        q['normalization']=dict(mode='COMMON_FROZEN',
            frame=dict(scope='MATCHED_ANATOMY',evidence=Registry.capture(self.root,frame)))
        self.assertEqual(self.compare(q)['comparability_status'],'COMPARABLE')
        new=self.work/'other-generation'
        summary(new,self.b,[20,30],[1e6,3e6])
        B.bind(self.root,self.b,new,expected=versions(self.root))
        result=self.compare(q)
        self.assertIn('SAMPLING_FRAME_UNBOUND',result['reasons'])
        self.assertIsNone(result['estimate'])
        q['bindings']=bindings
        self.assertEqual(self.compare(q)['estimate'],5000.)

    def test_held_alias_when_axis_conflicts(self):
        scene=dict(selectors={'S':0},source_sha256='native',channel_map={AF488:0},source_z=[0,1],
                   shape_yx=[8,8],spacing_xyz_um=[1.,1.,2.])
        old=dict(project_id='original',source_revision=3,records=[dict(kind='scene',id='s',value=scene)])
        project=dict(project_id='original',biological_unit_id='n01')
        axes=dict(schema=B.AXES,files=dict(native=dict(source_sha256='native',bytes=13,dimensions=[dict(S=[0,1],H=[0,1])])))
        provenance=[dict(scene_id='s',target=AF488,project_id='new',source_file_id='native',
                         native=dict(scene=dict(scene,selectors=dict(S=0,H=0)),file=dict(sha256='native',bytes=13)))]
        snapshot=dict(project_id='new',id='numeric')
        self.assertEqual(B.alias_proof(project,old,snapshot,provenance,axes,author='QA',reason='same')['source_project_id'],'new')
        provenance[0]['native']['scene']['selectors']['H']=1
        with self.assertRaises(RouteError):
            B.alias_proof(project,old,snapshot,provenance,axes,author='QA',reason='same')


if __name__=='__main__':
    unittest.main()
