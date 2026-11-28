"""CPU-only partial watcher for the 32 explicitly admitted passport fields, LOCAL and BASE."""
from study_inputs import study_value
import argparse
from collections import Counter
from pathlib import Path
import time
from czi_route.core import TARGETS,MODEL_SHA256,atomic_json,file_hash,identity
from czi_route.remote_contracts import digest
from czi_route.czi import assert_source
from czi_route import xy_protocol,xy_volume_input as XV,xy_volume_profiles
from czi_route.server.qualification import code_identity
from intake import SOURCE,EARLY,read,checked
from window_evidence import EXTRA
from common_biology import raw_candidates
from common_extra_measure import field
from common_run import boundary

SCOPE='ARTICLE_PASSPORT_EXTRA_1W_20261127'
PROJECT=study_value('common_extra_biology.l18c8')
EXPECTED=study_value('common_extra_biology.l19c9')


def plan(run):
    path=run/'extra-prepared/roster.json';roster=read(path)
    assert code_identity()==SOURCE and roster['project_id']==PROJECT and roster['fields']==EXPECTED
    assert len(roster['rows'])==len({r['scene'] for r in roster['rows']})==EXPECTED
    admitted={sha:n for sha,n in EXTRA.values()};assert Counter(r['source'] for r in roster['rows'])==admitted
    old=read(run/'catalog/catalog.json');assert not set(admitted)&{r['source_sha'] for r in old}
    rows=[];packages={}
    for r in roster['rows']:
        intake=Path(r['intake'])
        if str(intake) not in packages:
            package=read(intake);f=package['file'];assert_source(f)
            assert f['content_sha256'] in admitted;checked(Path(f['path']),f['content_sha256']);packages[str(intake)]=package
        package=packages[str(intake)];f=package['file'];s=next(v for v in package['scenes'] if v['id']==r['scene'])
        assert s['source_sha256']==f['content_sha256']==r['source'] and s['selectors']==r['selectors']
        assert s['channel_map']==f['channel_map'] and set(s['channel_map'])==set(TARGETS)
        assert s['source_z']==r['observed_z'] and len(r['core_z'])==study_value('common_extra_biology.l37c68') and set(r['core_z'])<=set(s['source_z'])
        proof=checked(run/'extra-prepared/preparation-evidence'/(r['scene']+'.verified.json'),r['proof_sha256']);pv=read(proof)
        assert pv['state']=='VERIFIED' and pv['project_id']==PROJECT and pv['scene_id']==s['id'] and pv['input_window']==r['core_z']
        preparation=checked(run/'extra-prepared/preparation-evidence'/(r['scene']+'.json'),pv['preparation_sha256'])
        preparation_identity=identity(read(preparation))
        for t in TARGETS:
            ip=checked(Path(r['work'])/t/'image.json',pv['files'][t]['manifest_sha256']);im=read(ip);checked(ip.parent/'image.ome.tif',pv['files'][t]['file_sha256'])
            assert im['file_sha256']==pv['files'][t]['file_sha256'] and im['preparation_sha256']==preparation_identity
            g=im['grid'];assert im['project_id']==PROJECT and im['scene_id']==s['id'] and im['target']==t and im['role']=='PROJECT'
            assert g==XV.grid(g['shape_zyx'],g['source_z'],g['spacing_zyx_um'],g['core_indices'])
            assert [g['source_z'][i] for i in g['core_indices']]==r['core_z'] and g['spacing_zyx_um']==r['spacing']
            assert g['source_z']==[z for z in s['source_z'] if r['core_z'][0]-2<=z<=r['core_z'][-1]+2]
            grid=dict(axes='ZYX',coordinate_convention=g['coordinate_convention'],context_source_z=g['source_z'],core_source_z=r['core_z'],origin_xyz_um=[0.,0.,0.],shape_yx=g['shape_zyx'][1:],spacing_zyx_um=g['spacing_zyx_um'])
            catalog=dict(animal=study_value('common_extra_biology.l50c32'),scene=s['id'],target=t,source_sha=r['source'],image_path=f['path'],selector=s['selectors'],grid=grid,capture=s,
                native_pitch=s['spacing_xyz_um'][::-1],uncertainty=[0.,0.,0.],registration='VERIFIED_SAME_SOURCE_SCENE_AXES')
            rows.append(dict(animal=study_value('common_extra_biology.l52c36'),scene=s['id'],target=t,key=s['id']+'/'+t,catalog=catalog,grid=g,
                image_manifest=str(ip),image_manifest_sha256=file_hash(ip),image_sha256=im['image_sha256'],preparation_sha256=im['preparation_sha256'],
                intake_sha256=file_hash(intake),proof_sha256=file_hash(proof),preparation_file_sha256=file_hash(preparation),
                preparation_identity_sha256=preparation_identity))
    assert len(rows)==EXPECTED*3
    base=EARLY[study_value('common_extra_biology.l57c15')]/'one-week'
    models=read(base/'models/model-collection.json')['models'];selection=read(base/'z-frozen/selected-set.json')
    assert selection['state']=='FROZEN'
    profiles={t:selection['selected'][t] for t in TARGETS}
    for t,p in profiles.items():checked(base/'z-frozen'/p['profile_file'],p['profile_sha256'])
    p=dict(schema='article.extra-biology-plan/1',scope=SCOPE,project_id=PROJECT,biological_n=1,source=SOURCE,
        guard_id=read(run/'common-profile-verified.json')['id'],roster_sha256=file_hash(path),roster=rows,models=models,profiles=profiles,
        common_plan_id=read(run/'common/plan.json')['id'],
        operators={p.name:file_hash(p) for p in [run/'common_extra_biology.py',run/'common_extra_measure.py',run/'common_biology.py']},
        expected_variants=['LOCAL','BASE'],expected_scenes=study_value('common_extra_biology.l66c59'),expected_units=study_value('common_extra_biology.l66c77'),not_additional_biological_n=True,scientific_qualification=False)
    p['id']=digest(p);folder=run/'extra-biology';folder.mkdir(exist_ok=True)
    target=folder/'plan.json'
    if target.exists():assert read(target)==p,'Changed extra measurement plan requires a new generation'
    else:atomic_json(target,p)
    return p


def validate_units(run,p,variant,selected):
    proofs={};bindings={}
    for t,row in selected.items():
        unit=run/'extra-units'/variant/row['key'];marker=unit/'result.json'
        if not marker.exists():return None
        actual=read(marker);m=read(checked(Path(row['image_manifest']),row['image_manifest_sha256']))
        assert actual['scene']==row['scene'] and actual['source_sha256']==row['catalog']['source_sha'] and actual['target']==t and actual['branch']==variant
        assert actual['grid']==row['grid'] and actual['preparation_sha256']==row['preparation_sha256'] and actual['image_sha256']==row['image_sha256']
        assert actual['inference']==digest(xy_protocol.PROFILE)
        if variant=='BASE':
            assert actual['weights_sha256']==MODEL_SHA256 and actual['mode']=='BASE' and actual['method']=='G0' and actual['profile_sha256']==xy_volume_profiles.RECIPE_SHA
        else:
            model=p['models'][t];profile=p['profiles'][t]
            assert actual['weights_sha256']==model['checkpoint_sha256'] and actual['mode']==model['mode'] and actual['method']==profile['method'] and actual['profile_sha256']==profile['profile_sha256']
        checked(unit/'masks.npz',actual['mask_sha256']);checked(unit/'logit-statistics.json',actual['logit_statistics_sha256'])
        # Same frozen inference/assembly binding used by the independent producer.
        expected=digest(dict(branch=variant,scene=row['scene'],target=t,weights=actual['weights_sha256'],
            image_manifest_sha256=file_hash(Path(row['image_manifest'])),assembly=actual['profile_sha256'] if variant=='LOCAL' else 'DEFAULT_G0',inference=xy_protocol.PROFILE))
        assert actual['binding']==expected
        proofs[t]=dict(result_sha256=file_hash(marker),mask_sha256=actual['mask_sha256'],logit_statistics_sha256=actual['logit_statistics_sha256'],
            weights_sha256=actual['weights_sha256'],mode=actual['mode'],method=actual['method'],assembly_profile_sha256=actual['profile_sha256'],image_sha256=actual['image_sha256'])
    return proofs


def eligibility(run,p):
    path=run/'extra-scoring/eligible-fields.json'
    if not path.exists():return None
    value=read(path);rows=value['fields'];allowed={r['scene']:r['catalog']['source_sha'] for r in p['roster']}
    assert value['older_fields_reproduced']==study_value('common_extra_biology.l102c45') and len(rows)==len({r['scene'] for r in rows})==study_value('common_extra_biology.l102c97') and {r['scene'] for r in rows}==set(allowed)
    for r in rows:
        assert r['source']==allowed[r['scene']] and type(r['eligible']) is bool
        assert set(r['numeric_channels'])<=set(TARGETS) and r['eligible']==bool(r['numeric_channels'])
        assert set(r['missing_channels'])==set(TARGETS)-set(r['numeric_channels'])
        assert r['scope']=='FULL_ENUMERATED_DATASET_SAME_NO_MINIMUM_SCORE_AS_ORIGINAL_159'
    readback=dict(schema='article.extra-eligibility-readback/1',source_sha256=file_hash(path),scope=SCOPE,enumerated=32,
        eligible=[r['scene'] for r in rows if r['eligible']],
        skipped=[dict(scene=r['scene'],source=r['source'],reason='NO_NUMERIC_H3_IN_ANY_CHANNEL',missing_channels=r['missing_channels']) for r in rows if not r['eligible']],
        rule='ANY_NUMERIC_H3_NO_MINIMUM_SCORE_NO_RANK_THRESHOLD',low_numeric_H3_retained=True)
    out=run/'extra-biology/eligibility-readback.json'
    if out.exists():assert read(out)==readback,'Changed eligibility requires explicit new generation'
    else:atomic_json(out,readback)
    return readback


def execute(run,once=False):
    assert code_identity()==SOURCE
    p=None
    while True:
        boundary(run)
        roster=run/'extra-prepared/roster.json'
        smoke=run/'extra-biology-smoke/receipt.json'
        if not smoke.exists() or read(smoke).get('state')!='REAL_FIELD_EXACT_JSON_NUMERIC_EQUIVALENCE_PASSED':
            out=run/'extra-biology';out.mkdir(exist_ok=True);atomic_json(out/'progress.json',dict(state='WAIT_ADAPTER_SMOKE',scope=SCOPE,utc=time.time()))
            if once:return
            time.sleep(30);continue
        if not roster.exists():
            out=run/'extra-biology';out.mkdir(exist_ok=True);atomic_json(out/'progress.json',dict(state='WAIT_ROSTER',scope=SCOPE,utc=time.time()))
            if once:return
            time.sleep(30);continue
        if p is None:p=plan(run)
        else:
            assert file_hash(roster)==p['roster_sha256']
            assert all(file_hash(run/name)==sha for name,sha in p['operators'].items())
        admitted=eligibility(run,p)
        if admitted is None:
            atomic_json(run/'extra-biology/progress.json',dict(state='WAIT_ELIGIBILITY',scope=SCOPE,utc=time.time()))
            if once:return
            time.sleep(30);continue
        groups={}
        for r in p['roster']:groups.setdefault(r['scene'],{})[r['target']]=r
        count=0;missing=[];native_pending=0;files=raw_candidates(run)
        for variant in p['expected_variants']:
            for scene,selected in groups.items():
                if scene not in admitted['eligible']:continue
                boundary(run);proof=validate_units(run,p,variant,selected)
                if proof is None:missing.append(dict(variant=variant,scene=scene,reason='WAIT_ALL_THREE_COMMITTED_UNITS'));continue
                variant_plan=dict(p,id=digest(dict(plan=p['id'],variant=variant,units=proof)))
                measured_selected={t:dict(row,key=variant+'/'+row['key']) for t,row in selected.items()}
                r=field(run,variant_plan,measured_selected,files,output_root=run/'extra-biology'/variant,
                    units_root=run/'extra-units',model_set='EXTRA_'+variant,require_plan_id=False)
                # Masks have independent producer receipts; the consumer seals all
                # actual model/method/profile pins for every measured scene.
                atomic_json(run/'extra-biology'/variant/study_value('common_extra_biology.l156c56')/(scene+'.source.json'),dict(scope=SCOPE,plan_id=p['id'],units=proof,measurement_sha256=r['sha256']))
                count+=1;native_pending+=bool(r['native_missing_targets'])
        expected=2*len(admitted['eligible'])
        state='COMPLETE' if count==expected and not native_pending else 'WAIT_NATIVE_RAW' if count==expected else 'PARTIAL'
        atomic_json(run/'extra-biology/progress.json',dict(state=state,scope=SCOPE,plan_id=p['id'],measured=count,expected=expected,enumerated_fields=study_value('common_extra_biology.l160c150'),eligible_fields=len(admitted['eligible']),skipped=admitted['skipped'],eligibility_sha256=admitted['source_sha256'],
            pending_native_scenes=native_pending,missing=missing,utc=time.time(),biological_n=1))
        if once or state=='COMPLETE':return
        time.sleep(60)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('--once',action='store_true')
    a=p.parse_args();execute(a.run,a.once)
