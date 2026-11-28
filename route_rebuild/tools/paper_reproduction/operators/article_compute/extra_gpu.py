"""Additional passport sources on the existing one-week reference. All commits are per scene."""
from study_inputs import study_value
import csv
import io
import json
import gc
import importlib.util
import os
import shutil
import sqlite3
import time
from pathlib import Path
import numpy as np
import tifffile

from czi_route import compact_nomination, scoring_requirements, rating, xy_backend, xy_protocol
from czi_route import xy_volume_input as xv, xy_volume_project, xy_volume_runtime
from czi_route.core import TARGETS, MODEL_SHA256, atomic_json, file_hash
from czi_route.czi import read_scene, assert_source
from czi_route.remote_contracts import digest
from czi_route.server import qualification, resources
from common_run import logit_statistics
from check_run import g0
from check_prepare import npz
from intake import checked, read, SOURCE, EARLY

SCORING = Path(study_value('extra_gpu.l26c15'))
PROJECT = EARLY[study_value('extra_gpu.l27c16')] / 'one-week'
USEG = study_value('extra_gpu.l28c7')
EXECUTION = EARLY[study_value('extra_gpu.l29c18')] / 'execution'
ADAPTER = study_value('extra_gpu.l30c10')

def boundary(run):
    if (run/'PAUSE').exists() or time.time() >= read(run/'receipts/lease.json')['unix_deadline'] - study_value('extra_gpu.l33c99'):
        raise SystemExit(75)
    if shutil.disk_usage(run).free < study_value('extra_gpu.l35c37') * study_value('extra_gpu.l35c41')**3:
        raise OSError('Insufficient space to commit a scene')

def operation(name):
    profile_id = 'a10-1w-1' if name == 'SUITABILITY_RANK3' else 'a10-1w-1-predict'
    profile = next(p for p in read(EXECUTION/'profiles.json') if p['id']==profile_id)
    os.environ['CUDA_VISIBLE_DEVICES'] = profile['gpu_uuid']
    qualification.require_qualification(EXECUTION,profile,name)
    return profile

def plane_hook(run, folder, binding):
    def handle(action,target,z,**values):
        boundary(run)
        dest = folder / f'{target}-{z}.npz'
        commit = dest.with_suffix('.json')
        if action == 'READ':
            if not commit.exists():
                return None
            prior = read(commit)
            if prior['binding'] != binding or prior['plane_sha256'] != digest(prior['plane']):
                raise ValueError('Scoring plane identity changed')
            with np.load(checked(dest,prior['sha256']),allow_pickle=False) as stored:
                return dict(plane=prior['plane'],baseline=stored['baseline'])
        npz(dest,baseline=values['baseline'])
        atomic_json(commit, dict(binding=binding,sha256=file_hash(dest),plane=values['plane'],plane_sha256=digest(values['plane'])))
    return handle

def scoring(run, roster, base):
    name = 'SUITABILITY_RANK3'
    p = operation(name)
    receipt = read(SCORING/'bounded-reference/RUNTIME.json')
    assert receipt['base_source']==SOURCE and receipt['sha256']==ADAPTER
    source = checked(Path(receipt['app'])/receipt['changed_file'],ADAPTER)
    spec = importlib.util.spec_from_file_location('czi_route.article_suitability',source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    settings = compact_nomination.resolve_profile(read(SCORING/'input/FULL8.json'))
    scoring_requirements.require_frozen_profile(settings)
    if digest(settings)!=study_value('extra_gpu.l73c25'):
        raise ValueError('Different one-week historical FULL8 settings')
    staged = {}
    components = []
    lease, admission = resources.admit(run,p,name)
    try:
        model, runtime = qualification.load_model(base,p)
        fingerprint = module._parameter_fingerprint(model)
        reference = read(run/'receipts/extra-historical-rank-replay.json')
        if (reference['state'], reference['source'], reference['profile'], reference['adapter'],
                reference['parameters'], reference['rows']) != (
                'VERIFIED', SOURCE, digest(settings), ADAPTER, fingerprint, study_value('extra_gpu.l84c76')):
            raise ValueError('Live base model or FULL8 differs from the 159-field replay')
        for row in roster:
            boundary(run)
            sid = row['scene']
            folder = run/'extra-scoring'/sid
            folder.mkdir(parents=True,exist_ok=True)
            out = folder/'components.json'
            marker = folder/'receipt.json'
            binding = digest(dict(scene=sid,source=row['source'],settings=settings,model=MODEL_SHA256,
                                  parameters=fingerprint,adapter=ADAPTER,core=row['core_z']))
            if marker.exists():
                prior=read(marker)
                assert prior['binding']==binding
                components.extend(read(checked(out,prior['sha256']))['scenes'])
                continue
            package = read(Path(row['intake']))
            file = package['file']
            assert_source(file)
            if row['source'] not in staged:
                staged[row['source']]=checked(Path(file['path']),row['source'])
            scene = next(s for s in package['scenes'] if s['id']==sid)
            assert file['content_sha256']==scene['source_sha256']==row['source']
            def reader(f,s,progress=None):
                return read_scene(f,s,maximum_bytes=p['native_stack_budget_bytes'],progress=progress)
            result = module.measure_scene(dict(file=file,scene=scene,profile=settings,checkpoint=str(base),
                                          window=dict(source_z=row['core_z'])),folder,
                             model_loader=lambda path:(model,fingerprint),scene_reader=reader,
                             plane_hook=plane_hook(run,folder,binding),boundary=lambda:boundary(run),allow_unscorable=True)
            package = result['component_package']
            assert {r['target'] for r in package['scenes']}==set(TARGETS)
            atomic_json(out,package)
            atomic_json(marker,dict(binding=binding,sha256=file_hash(out),unscorable=result['unscorable_targets'],
                        nominations={f:file_hash(folder/f) for f in result['compact_nomination_files']},
                        prelabels_sha256=file_hash(Path(result['prelabels']['path'])),profile_sha256=digest(settings),
                        runtime=runtime,admission=admission))
            components.extend(package['scenes'])
            print('SCORING_COMMITTED',sid,flush=True)
    finally:
        lease.close()
    with sqlite3.connect('file:'+str(SCORING/'project/project.sqlite3')+'?mode=ro',uri=True) as db:
        old=__import__('json').loads(db.execute("SELECT value FROM records WHERE kind='component_package' AND id='current'").fetchone()[0])
        original_rating=__import__('json').loads(db.execute("SELECT value FROM records WHERE kind='rating' AND id='current'").fetchone()[0])
    combined=old['scenes']+components
    assert len(combined)==len({(r['scene_key'],r['target']) for r in combined})==(study_value('extra_gpu.l128c82')+len(roster))*3
    result=rating.calculate_component_package(dict(schema='czi-route.components/1',scenes=combined))
    scores={(r['scene_key'],r['target']):r for r in result['rows']}
    for prior in original_rating['rows']:
        actual=scores[prior['scene_key'],prior['target']]
        for key in ('Q3','H3','core_source_z','profile_id','actual_parameter_hash'):
            if actual.get(key)!=prior.get(key):raise ValueError('Replayed original suitability differs: '+key)
    admitted=[]
    for row in roster:
        sid=row['scene'];channels={t:scores[sid,t] for t in TARGETS}
        assert all(ch['core_source_z']==row['core_z'] for ch in channels.values())
        observed=[t for t,ch in channels.items() if ch.get('H3') is not None]
        admitted.append(dict(scene=sid,source=row['source'],eligible=bool(observed),numeric_channels=observed,
            missing_channels=[t for t in TARGETS if t not in observed],scope='FULL_ENUMERATED_DATASET_SAME_NO_MINIMUM_SCORE_AS_ORIGINAL_159'))
    atomic_json(run/'extra-scoring/eligible-fields.json',dict(older_fields_reproduced=len(original_rating['rows'])//3,fields=admitted))
    roster_ids={row['scene'] for row in roster}
    sheet=io.StringIO()
    columns=['scene','source_sha256','cohort','target','core_source_z','Q3','H3','rank','percentile',
             'numeric_pool','expected_pool','eligible_field','missing_reason']
    writer=csv.DictWriter(sheet,fieldnames=columns)
    writer.writeheader()
    admitted_ids={r['scene'] for r in admitted if r['eligible']}
    for (scene,target),v in sorted(scores.items()):
        writer.writerow(dict(scene=scene,source_sha256=v['source_sha256'],cohort='PASSPORT_ADDENDUM' if scene in roster_ids else 'REGISTERED_159',
            target=target,core_source_z=json.dumps(v['core_source_z']),Q3=v['Q3'],H3=v['H3'],rank=v['rank'],
            percentile=v['percentile'],numeric_pool=v['numeric_pool'],expected_pool=v['expected_pool'],
            eligible_field=scene not in roster_ids or scene in admitted_ids,
            missing_reason='' if v['H3'] is not None else v.get('reason') or json.dumps(v['window']['reason_counts']) or v['window']['state']))
    table=run/'extra-scoring/suitability.csv'
    temporary=table.with_suffix('.partial')
    temporary.write_text(sheet.getvalue(),encoding='utf8')
    os.replace(temporary,table)
    out=run/'extra-scoring/rating.json'
    atomic_json(out,result)
    atomic_json(run/'extra-scoring/complete.json',dict(state='COMPUTED',sha256=file_hash(out),scenes=len(combined)//3,
        extra=len(roster),table_sha256=file_hash(table),eligible_fields_sha256=file_hash(run/'extra-scoring/eligible-fields.json'),numeric=scoring_requirements.numeric_completeness(result['rows'],len(combined)),
        old_components=digest(old),new_components=digest(components),scientific_qualification=False))

def segmentation(run, roster, base):
    p = operation('PREDICT_XY_FOR_ASSEMBLY')
    models = read(PROJECT/'models/model-collection.json')['models']
    selected = read(PROJECT/'z-frozen/selected-set.json')
    lease, admission = resources.admit(run,p,'PREDICT_XY_FOR_ASSEMBLY')
    try:
        runtime=qualification.runtime_inventory(p)
        for branch in ['LOCAL','BASE']:
            for target in TARGETS:
                info=models[target]
                sha=info['checkpoint_sha256'] if branch=='LOCAL' else MODEL_SHA256
                path=checked(PROJECT/'models'/info['checkpoint_file'],sha) if branch=='LOCAL' else base
                frozen=selected['selected'][target]
                profile=read(checked(PROJECT/'z-frozen'/frozen['profile_file'],frozen['profile_sha256']))
                assert selected['state']=='FROZEN' and profile['method']==frozen['method']
                backend=None
                try:
                    for row in roster:
                        boundary(run)
                        sid=row['scene']
                        unit=run/'extra-units'/branch/sid/target
                        unit.mkdir(parents=True,exist_ok=True)
                        marker=unit/'result.json'
                        manifest=Path(row['work'])/target/'image.json'
                        image_meta=read(manifest)
                        binding=digest(dict(branch=branch,scene=sid,target=target,weights=sha,
                            image_manifest_sha256=file_hash(manifest),assembly=frozen['profile_sha256'] if branch=='LOCAL' else 'DEFAULT_G0',
                            inference=xy_protocol.PROFILE))
                        if marker.exists():
                            prior=read(marker)
                            assert prior['binding']==binding
                            checked(unit/'masks.npz',prior['mask_sha256'])
                            checked(unit/'logit-statistics.json',prior['logit_statistics_sha256'])
                            continue
                        if backend is None:
                            backend=xy_backend.FullBackend(base,run/'check/inference-dataset',target,runtime,profile=p,boundary=lambda:boundary(run))
                            backend.open_weights(path,sha)
                        m,image=xy_volume_project.read_image(manifest)
                        assert m==image_meta and m['scene_id']==sid and m['target']==target
                        grid=m['grid']
                        case=dict(source_z=grid['source_z'],core_z=row['core_z'],spacing=grid['spacing_zyx_um'])
                        xy=backend.prediction(image,unit/'planes',dict(article_binding=binding),source_z=case['source_z'],capture_logits=True)
                        mode=info['mode'] if branch=='LOCAL' else 'BASE'
                        if branch=='BASE':
                            labels,assembly=g0(xy,case,run)
                            method='G0'
                            profile_sha=read(run/'common/plan.json')['assembly_recipe_sha256']
                        else:
                            neutral=unit/'neutral'
                            inp=neutral/'input.json'
                            if not (neutral/'commit.json').exists():
                                if neutral.exists():shutil.rmtree(neutral)
                                xv.write(neutral,xy,image,np.ones_like(xy,dtype=np.uint8),
                                    project=m['project_id'],scene=sid,target=target,role='PROJECT',geometry=grid,
                                    provenance=dict(weights_sha256=sha,model_input_sha256=m['image_sha256'],
                                    inference_profile_sha256=digest(xy_protocol.PROFILE),preparation_sha256=m['preparation_sha256'],
                                    model_runtime=xv.declared_runtime('KNOWN',inventory=runtime),
                                    mode=mode,support_origin='ACQUIRED_RECTANGULAR_GRID'))
                            assembly=xy_volume_runtime.assemble(inp,profile,unit/'assembly',python=USEG,boundary=lambda:boundary(run))
                            label_file=unit/'assembly/labels_context.ome.tif'
                            if not label_file.exists():label_file=unit/'assembly/labels_core.ome.tif'
                            labels=tifffile.imread(checked(label_file,assembly['files'][label_file.name]))
                            method=profile['method'];profile_sha=frozen['profile_sha256']
                            for fname in ['objects.jsonl','diagnostics.json','unit.json','profile.json','runtime.json']:
                                shutil.copyfile(unit/'assembly'/fname,unit/fname)
                        assert labels.shape==xy.shape==image.shape
                        stats=logit_statistics(unit,labels,xy_protocol.PROFILE['inference']['cellprob_threshold'])
                        npz(unit/'masks.npz',XY=xy,labels3D=labels,source_Z=np.array(case['source_z']),core_Z=np.array(case['core_z']))
                        atomic_json(unit/'logit-statistics.json',stats)
                        atomic_json(marker,dict(binding=binding,scene=sid,source_sha256=row['source'],target=target,branch=branch,
                            mask_sha256=file_hash(unit/'masks.npz'),logit_statistics_sha256=file_hash(unit/'logit-statistics.json'),
                            grid=grid,mode=mode,method=method,profile_sha256=profile_sha,preparation_sha256=m['preparation_sha256'],
                            weights_sha256=sha,inference=digest(xy_protocol.PROFILE),image_sha256=m['image_sha256'],
                            assembly_sha256=digest(assembly),admission=admission))
                        for name in ('planes','assembly','neutral'):
                            if (unit/name).exists():shutil.rmtree(unit/name)
                        print('EXTRA_SEGMENTED',branch,sid,target,flush=True)
                finally:
                    if backend:backend.close()
    finally:
        lease.close()

def main(run):
    assert qualification.code_identity()==SOURCE
    dest=run/'receipts/extra-gpu-progress.json'
    while True:
        boundary(run)
        prep=run/'extra-prepared/roster.json'
        if prep.exists() and all((run/'check'/f'queue-{s}.json').exists() and
                        read(run/'check'/f'queue-{s}.json')['state']=='COMPLETE' for s in (1,2)):break
        atomic_json(dest,dict(state='WAITING_CHECK_AND_PREPARATION',utc=time.time()))
        time.sleep(30)
    cohort=read(prep)['rows']
    assert len(cohort)==len({r['scene'] for r in cohort})==study_value('extra_gpu.l259c59')
    base=checked(Path(read(run/'common/plan.json')['weights']),MODEL_SHA256)
    scoring(run,cohort,base)
    gc.collect()
    verified={r['scene'] for r in read(run/'extra-scoring/eligible-fields.json')['fields'] if r['eligible']}
    usable=[r for r in cohort if r['scene'] in verified]
    segmentation(run,usable,base)
    atomic_json(run/'receipts/extra-gpu-complete.json',dict(state='COMPLETE',source=SOURCE,scenes=len(usable),units=len(usable)*study_value('extra_gpu.l266c128'),
        unscorable_scenes=sorted({r['scene'] for r in cohort}-verified),eligibility=file_hash(run/'extra-scoring/eligible-fields.json'),
        suitability=file_hash(run/'extra-scoring/complete.json'),roster=file_hash(prep)))
if __name__=='__main__':
    import sys
    main(Path(sys.argv[1]))
