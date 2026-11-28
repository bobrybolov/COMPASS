"""Trace the W and model-normalization contracts independently from each field's bytes."""
from study_inputs import study_value
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import sys

CHANNELS=('488_soma','647_soma','DAPI_nucleus')
P05=study_value('preparation_cohort.l10c4')

def read(p):return json.loads(p.read_bytes())
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def require_file(p,s):
    if sha(p)!=s:raise ValueError('Changed preparation evidence '+str(p))
    return read(p)

def collect(run):
    from czi_route.core import identity
    p=run/'common/plan.json';plan=require_file(p,read(run/'common/ready.json')['sha256'])
    rows=[]
    for x in plan['roster']:
        a=x['animal'];t=x['target'];s=x['scene'];mf=Path(x['image_manifest']);image=require_file(mf,x['image_manifest_sha256'])
        assert image['image_sha256']==x['image_sha256'] and image['preparation_sha256']==x['preparation_sha256']
        row=dict(animal=a,scene=s,target=t,image_sha256=x['image_sha256'],preparation_sha256=x['preparation_sha256'],
                mask_grid_zyx=x['grid']['spacing_zyx_um'],weights_sha256=plan['weights_sha256'],assembly_sha256=plan['assembly_recipe_sha256'],
                guard_sha256=plan['guard_sha256'],input_policy=plan['input_policy'])
        if x['recover']:
            prep=require_file(Path(x['recover']['preparation']),x['preparation_sha256'])
            assert prep['source_file_sha256']==x['catalog']['source_sha'] and prep['scene_key']==s and prep['schema']=='external-p05-scene-publication/1'
            parent=next(v for v in prep['parents'] if (t,'PUBLISH')==tuple(Path(v['path']).parts[-3:-1]))
            row.update(implementation='HISTORICAL_EXTERNAL_P05',generation=prep['source_generation'],external_parent=parent)
        else:
            folder=mf.parents[3]/'preparation-evidence';parent=folder/(s+'.json');receipt=read(folder/(s+'.verified.json'))
            prep=require_file(parent,receipt['preparation_sha256'])
            assert identity(prep)==x['preparation_sha256'] and prep['source_sha256']==x['catalog']['source_sha'] and prep['scene_key']==s
            assert receipt['files'][t]['manifest_sha256']==x['image_manifest_sha256'] and receipt['files'][t]['file_sha256']==image['file_sha256']
            row['scientific_record_file_sha256']=receipt['preparation_sha256']
            if 'channels' not in prep:
                assert set(prep) >= {'schema','method','geometry','state','core_source_z','channel_map'}
                row.update(implementation='COMPASS_ARCHIVED_COMPACT_P05',protocol=prep['method'],
                           generation=None,restoration='COMPACT_RECORD_STAGES_UNAVAILABLE',
                           soft_z='COMPACT_RECORD_STAGES_UNAVAILABLE',gaussian_basis='COMPACT_RECORD_STAGES_UNAVAILABLE',
                           overall_preparation_state=prep['state'])
                rows.append(row)
                continue
            ch=prep['channels'][t];sp=ch['spitfire'];sz=ch['soft_z'];g=ch['gaussian']
            row.update(implementation='COMPASS_NATIVE_P05',protocol=prep['method'],generation=prep['model_preparation_generation'][t],
                       calibration=ch['calibration'],restoration=sp['state'],rho=sp.get('rho'),iterations=sp.get('iterations'),
                       gaussian_basis=g['basis'],sigma_zyx_px=g['sigma_zyx_px'],soft_z=sz['state'],scalar_reference=g['reference_hash'])
        rows.append(row)
    assert len(rows)==len({(v['animal'],v['scene'],v['target']) for v in rows})==study_value('preparation_cohort.l52c81')
    d=run/'preparation-audit';d.mkdir(exist_ok=True)
    (d/'runtime.json').write_text(json.dumps(dict(plan=plan['id'],plan_file=sha(p),rows=rows),separators=(',',':'))+'\n')

def publish(runtime,external,protocol,out):
    source=read(runtime)
    spec=read(external/'spec.json')
    pin=next(v for v in spec['protocol_pins'] if '/P05/' in v['path'])
    assert P05==sha(protocol)==pin['sha256']==sha(Path(pin['path']))
    assert spec['method']=='P05_ADAPTIVE_STRONG_1' and spec['protocol_revision']=='3.0'
    rows=source['rows']
    for v in rows:
        if v['implementation']!='HISTORICAL_EXTERNAL_P05':continue
        assert v['generation']==spec['source_generation']
        bound=v.pop('external_parent');pub=Path(bound['path'])
        assert pub.is_relative_to(external/'scenes') and tuple(pub.parts[-study_value('preparation_cohort.l67c74'):-1])==(v['scene'],v['target'],'PUBLISH')
        seal=require_file(pub,bound['sha256'])
        def phase(name):
            path=pub.parent.parent/name/'stage.json';record=read(path)
            if sha(path) not in seal['parents'] or record['job_identity']!=seal['job_identity']:raise ValueError('Stage is outside committed PUBLISH '+str(path))
            return record['detail']
        cal=phase('CALIBRATED_NATIVE');restore=phase('SPITFIR_NATIVE');gauss=phase('GAUSSIAN_XY_NATIVE')['parameters'];soft=phase('SOFT_Z_NATIVE')['diagnostics']
        affine=restore.get('affine') or {}
        v.update(protocol='P05/3.0',calibration=cal['calibration'],restoration=affine.get('state') or restore.get('state') or 'UNREPORTED',
                 rho=affine.get('rho'),iterations=affine.get('niter'),gaussian_basis=gauss['gaussian_basis'],sigma_zyx_px=gauss['sigma_zyx_px'],
                 soft_z=soft.get('gains_state'),scalar_reference=spec['scalar_reference'],external_publication_sha256=bound['sha256'])
    out.mkdir(exist_ok=True,parents=True)
    columns=sorted(set().union(*(row.keys() for row in rows)))
    with (out/'fields.csv').open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=columns);w.writeheader();w.writerows(rows)
    count=Counter((v['animal'],v['target'],v['implementation'],v['restoration'],v['soft_z'],v['gaussian_basis']) for v in rows)
    with (out/'families.csv').open('w',newline='') as f:
        w=csv.writer(f);w.writerow(['animal','target','implementation','restoration_state','soft_z_state','gaussian_basis','fields'])
        w.writerows([(*k,n) for k,n in sorted(count.items(),key=str)])
    receipt=dict(common_plan=source['plan'],fields=study_value('preparation_cohort.l86c51'),channel_units=len(rows),document_sha256=P05,external_run_spec_sha256=sha(external/'spec.json'),
            models=len({r['weights_sha256'] for r in rows}),assembly_recipes=len({r['assembly_sha256'] for r in rows}),guards=len({r['guard_sha256'] for r in rows}),
            normalization=len({r['input_policy'] for r in rows}),P05_families=sorted({v['protocol'] for v in rows}),
            code_paths=sorted({r['implementation'] for r in rows}),P05_numerical_equality_across_implementations='NOT_ESTABLISHED',
            files={n:sha(out/n) for n in ['fields.csv','families.csv']})
    assert all(receipt[k]==1 for k in ('models','assembly_recipes','guards','normalization')) and receipt['P05_families']==['P05/3.0']
    (out/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print(len(rows),'W model inputs verified under one documentary P05, distinct implementation and execution branches')

def add_replay(comparison,out):
    import shutil
    receipt=read(out/'receipt.json')
    data=read(comparison)
    assert data['plan']==receipt['common_plan'] and data['animal']==study_value('preparation_cohort.l99c68')
    with (out/'fields.csv').open() as f:
        rows={r['target']:r for r in csv.DictReader(f) if r['animal']==study_value('preparation_cohort.l101c71') and r['scene']==data['scene']}
    assert len(rows)==3 and {c['target'] for c in data['channels']}==set(rows)
    for c in data['channels']:
        assert c['old_normalized_sha256']==rows[c['target']]['image_sha256']
        assert c['normalized_exact']==(c['old_normalized_sha256']==c['current_normalized_sha256'])
    dest=out/'comparison.json'
    shutil.copyfile(comparison,dest)
    receipt['P05_numerical_equality_across_implementations']=('DIFFERENCE_OBSERVED_ON_FIXED_CHECK'
        if any(not c['normalized_exact'] for c in data['channels']) else 'EXACT_ON_FIXED_CHECK_ONLY')
    receipt['replay_scope']=data['sample_scope']
    receipt['files'][dest.name]=sha(dest)
    (out/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')

if __name__=='__main__':
    if sys.argv[1]=='collect':collect(Path(sys.argv[2]))
    elif sys.argv[1]=='add-replay':add_replay(*map(Path,sys.argv[2:]))
    else:publish(*map(Path,sys.argv[2:]))
