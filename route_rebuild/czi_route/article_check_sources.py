"""Verify the publisher's CHECK receipts against the experiment before deriving comparisons."""
import csv
from math import prod
from pathlib import Path

from .analysis_contracts import verify_sealed
from .article_intake_io import check, document, member
from .article_inventory import _identifier
from .core import TARGETS, MODEL_SHA256, file_hash, identity
from . import article_check_math as math

LOGICAL = ('case','animal','target','input','model')


class Evidence:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.files = {}

    def path(self, name, expected=None):
        p = member(self.directory,name)
        check(p.is_file(), name)
        sha = file_hash(p)
        check(expected is None or sha==expected, name+' SHA-256')
        last=self.files.setdefault(name,sha)
        check(last==sha, name+' changed')
        return p

    def json(self, name, expected=None):
        return document(self.path(name,expected))

    def csv(self, name, expected=None):
        with self.path(name,expected).open(encoding='utf-8-sig',newline='') as f:
            return list(csv.DictReader(f))


def sealed_source(evidence,name,schema=None):
    return verify_sealed(evidence.json(name),schema)


def intake(evidence, ledger, supplement, guard):
    train = sealed_source(evidence,'inputs.json')
    ready = evidence.json('check/ready.json')
    inputs = verify_sealed(evidence.json('check/inputs.json',ready['sha256']),'article.check-inputs/1')
    plan = sealed_source(evidence,'check/plan.json','article.check-plan/1')
    source_guard = verify_sealed(evidence.json('common-profile-verified.json',inputs['guard_sha256']))
    check(train['id']==supplement['check']['intake']==inputs['article_intake_id']
          and guard==source_guard and inputs['guard_id']==guard['id']==plan['guard_id']
          and guard['fitted_from_CHECK'] is False and inputs['id']==plan['inputs_id']==ready['id']
          and train['code']==inputs['source']==ready['source'] and _identifier(inputs['operator_sha256']) and _identifier(plan['operator_sha256'])
          and all(x['CHECK_used_for_selection'] is False for x in (train,inputs,plan)), 'CHECK parent, P10 or role')
    train_scenes = {}
    for s in train['sources']:
        a,scene,t = s['biological_unit_id'],s['scene_id'],s['target']
        u=ledger[a,scene,t]
        check(s['role']=='TRAIN' and s['provenance']['CZI_sha256']==u['source_sha']
              and s['provenance']['physical_selector']==u['selector'] and s['reference_ready'] is True
              and (s['provenance'].get('volume_IDs_confirmed') is True or
                   s['provenance'].get('GT_scope') in ('ACQUIRED_XY_COMPLETE','ACQUIRED_XY_COMPLETE_PER_OWNER_LEGACY_BUNDLE') and _identifier(s['provenance'].get('GT_sha256'))),
              'TRAIN coordinates')
        train_scenes.setdefault((a,t),set()).add(scene)
    held = {(c['animal'],c['scene']):c for c in train['check']}
    train_czi = {ledger[a,s,t]['source_sha'] for (a,t),scenes in train_scenes.items() for s in scenes}
    cases, addresses, sources = {},set(),set()
    volume_links = {}
    for c in inputs['cases']:
        a,s=c['animal'],c['scene']
        h=held[a,s]
        z,core=c['source_z'],c['core_z']
        check(h['source_sha256']==c['CZI_SHA256'] and c['case'] not in cases and
              (a,s) not in addresses and c['CZI_SHA256'] not in sources|train_czi,'CHECK field or TRAIN overlap')
        check(len(core)==9 and core==sorted(set(core)) and z==sorted(set(z)) and set(core)<=set(z)
              and _identifier(c['arrays_sha256']) and _identifier(c['W_source_sha256']) and _identifier(c['RAW_source_sha256']),
              'CHECK W/RAW/GT planes')
        gt=c['GT_source_sha256']
        check(c['authority'] in ('HISTORICAL_OWNER_VOLUME_REFERENCE','VERIFIED_PERSISTENT_3D_REFERENCE_MATCHING_INTAKE'),
              'CHECK volume authority')
        for t in TARGETS:
            u=ledger[a,s,t]
            check(u['source_sha']==c['CZI_SHA256'] and u['grid']['spacing_zyx_um']==c['spacing']
                  and c['native_pitch'][t]==u['native_pitch'] and u['grid']['core_source_z']==core
                  and set(z)<=set(u['capture']['source_z']) and _identifier(gt[t] if isinstance(gt,dict) else gt),
                  'CHECK registered measurement geometry')
            check(all(c['normalization'][mode+'_'+t]['source_Z_for_normalization']==z for mode in ('RAW','W')),
                  'CHECK normalization Z')
        if isinstance(gt,str):
            check(h.get('gt_sha256')==gt,'CHECK historical volume')
        else:
            check(set(gt)==set(TARGETS) and set(h.get('gt',{}))==set(TARGETS),'CHECK snapshots')
            if a not in volume_links:
                volume_links[a]=evidence.json('check/volume-references/'+a+'.json')['references']
            for t in TARGETS:
                link=volume_links[a]['check/'+s+'/'+t]
                check(link['sha256']==gt[t] and link['snapshot_sha256']==h['gt'][t], 'CHECK volume to snapshot')
        cases[c['case']]=c
        addresses.add((a,s))
        sources.add(c['CZI_SHA256'])
    animals=list(supplement['projects'])
    check(addresses==set(held) and len(animals)==4 and all(sum(c['animal']==a for c in cases.values())==4
          and all(len(train_scenes.get((a,t),()))==2 for t in TARGETS) for a in animals), '2 TRAIN / 4 CHECK per mouse')
    weights={('LOCAL_'+v['animal'],v['target']):v['sha256'] for v in inputs['local_models']}
    check(len(weights)==len(inputs['local_models'])==len(animals)*len(TARGETS) and
          all(_identifier(weights['LOCAL_'+a,t]) for a in animals for t in TARGETS)
          and inputs['base']['sha256']==MODEL_SHA256,'donor model roster')
    for t in TARGETS:
        weights['BASE',t]=MODEL_SHA256
    return inputs,plan,cases,train_scenes,weights


def match_space(source):
    out = dict(gt=math.count(source['positive_instances']),pred=math.count(source['predicted_instances']),
               splits=math.count(source['split_candidates']),merges=math.count(source['merge_candidates']))
    check(source['metric_policy']=='COMPASS_OBJECT_MATCHING_V2' and
          source['matching']=='MAX_CARDINALITY_THEN_SUM_IOU_ONE_TO_ONE','CHECK object matching')
    for threshold in math.THRESHOLDS:
        name='AP'+str(threshold)
        row=source['metrics'][name]
        v=math.matching(row['TP'],row['FP'],row['FN'])
        check(v['TP']+v['FN']==out['gt'] and v['TP']+v['FP']==out['pred']
              and row['denominator']==v['TP']+v['FP']+v['FN'] and math.close(row['value'],v['AP'])
              and math.close(source[name],v['AP']), 'CHECK object matching counts')
        out[name]=v
    return out


def prediction(row, logical, c, plan, weight, record, commit, grid):
    t,mode=logical['target'],logical['input']
    data, assembly=record['input'],record['assembly']
    check(record['schema']=='article.check-field/1' and record['logical']==logical and record['case']==c['case']
          and (record['biological_unit_id'],record['scene_id'],record['target'])==(c['animal'],c['scene'],t)
          and record['key']==row['unit_key']==identity(dict(plan=plan['id'],logical=logical,weights=weight,input=c['arrays_sha256']))
          and record['masks_sha256']==commit['masks_sha256']
          and _identifier(record['masks_sha256']) and record['CHECK_used_for_selection'] is False
          and record['scientific_qualification'] is False and record['intake_id']==plan['inputs_id']
          and record['operator_sha256']==plan['operator_sha256'] and record['reference_status']=='ARCHIVAL_MODEL_ASSISTED_NOT_INDEPENDENT_V03',
          'prediction receipt or reference history')
    check(assembly['method']=='G0' and assembly['CHECK_used_for_selection'] is False and assembly['recipe_sha256']==plan['assembly_recipe_sha256']
          and data['arrays_sha256']==c['arrays_sha256'] and data['CZI_SHA256']==row['CZI_SHA256']==c['CZI_SHA256']
          and data['GT_sha256']==c['GT_source_sha256'] and data['weights_sha256']==row['weights_sha256']==weight
          and data['normalization']==c['normalization'][mode+'_'+t] and assembly['source_z'] in (c['source_z'],c['core_z']),
          'prediction W/RAW, weights, GT or G0')
    spaces={s:match_space(record[n]) for s,n in [('XY','metric_xy'),('3D','metric_3d')]}
    core_volume=record['metric_3d']['core_volume_um3']
    check(math.close(core_volume,prod(grid['shape_yx'])*len(c['core_z'])*prod(c['spacing'])),'observed CORE volume')
    p=record['P10']
    gt,pred=p['GT'],p['prediction']
    endpoint=math.endpoints(p['N_GT'],p['N_prediction'],p['V_um3'])
    frame=gt['frame']
    volume=prod(max(0.,hi-lo) for hi,lo in zip(frame['upper_xyz_um'],frame['lower_xyz_um'],strict=True))
    check(frame==pred['frame'] and len(frame['upper_xyz_um'])==3 and math.close(volume,endpoint['volume'])
          and p['signed_count_error']==endpoint['delta'] and p['absolute_count_error']==endpoint['absolute']
          and math.close(p['signed_density_error'],endpoint['density']),'P10 frame or endpoint')
    for operand,role in ((gt,'gt'),(pred,'pred')):
        ids=operand['IDs']
        check(operand['guard_id']==plan['guard_id'] and len(ids)==len(set(ids))==operand['N']==endpoint[role]
              and all(type(k) is int and k>0 for k in ids) and math.close(operand['V_um3'],volume)
              and operand['scope']=='COMMON_THREE_CHANNEL_P10_ON_GT_NINE_ACQUIRED_PLANES','P10 source IDs')
    check((row['N_GT'],row['N_pred'],row['count_error'],row['absolute_count_error'],row['N_split'],row['N_merge'])==
          (endpoint['gt'],endpoint['pred'],endpoint['delta'],endpoint['absolute'],spaces['3D']['splits'],spaces['3D']['merges'])
          and math.close(row['V_common_P10_um3'],volume) and math.close(row['density_error_mm3'],endpoint['density'])
          and math.close(row['absolute_density_error_mm3'],None if endpoint['density'] is None else abs(endpoint['density'])),
          'report endpoint versus result')
    for s,prefix in [('3D',''),('XY','XY_')]:
        for level in math.THRESHOLDS:
            k='AP'+str(level)
            check(math.close(row[prefix+k],spaces[s][k]['AP']) and all(row[s+'_'+k+'_'+n]==spaces[s][k][n] for n in ('TP','FP','FN')),
                  'report versus source matching')
    gt_hash=c['GT_source_sha256'][t] if isinstance(c['GT_source_sha256'],dict) else c['GT_source_sha256']
    binding=identity([c['animal'],c['scene'],t,c['CZI_SHA256'],gt_hash,c['core_z'],plan['guard_id'],frame,
                      sorted(gt['IDs']),spaces['3D']['gt'],spaces['XY']['gt']])
    image=identity([mode,c[mode+'_source_sha256'],c['arrays_sha256'],t,data['normalization'],plan['inference_profile']])
    result=dict(**logical,state='COMPLETE',spaces=spaces,p10=endpoint,core_volume=core_volume,gt=gt_hash,
                scene=c['scene'],czi=c['CZI_SHA256'],weights=weight,binding=binding,guard=plan['guard_id'],frame=frame,
                gt_ids=gt['IDs'],prediction_ids=pred['IDs'],image=image,input_source=c[mode+'_source_sha256'],
                assembly=identity([assembly['method'],assembly['recipe_sha256'],assembly['parameters'],assembly['source_z']]),
                result_sha256=commit['sha256'], prediction_sha256=commit['masks_sha256'],unit=row['unit_key'],
                origin=row['origin'],logical_id=identity(logical))
    result['prediction_id']=math.physical_id(result)
    return result


def read_cells(evidence, plan, cases, weights, ledger, boundary):
    rc=evidence.json('check/report-commit.json')
    report=evidence.json('check/report.json',rc['sha256'])
    check(rc['files']['report.json']==rc['sha256'] and rc['files']['fields.csv']==rc['fields_sha256']
          and report['schema']=='article.check-report/2' and report['plan_id']==plan['id']
          and report['scientific_qualification'] is False and report['CHECK_used_for_selection'] is False,'CHECK publication')
    for name,sha in rc['files'].items():
        check(Path(name).name==name,'unexpected CHECK member')
        if name!='report.json':
            evidence.path('check/'+name,sha)
    expected={identity(l):l for l in plan['roster']}
    all_rows={identity({k:r[k] for k in LOGICAL}):r for r in report['rows']}
    check(len(expected)==len(plan['roster'])==rc['expected']==report['expected']==len(report['rows'])
          and expected.keys()==all_rows.keys(),'duplicate or missing logical results')
    commits={Path(v['path']).parent.name:v for v in report['commits']}
    complete={r['unit_key'] for r in all_rows.values() if r['state']=='COMPLETE'}
    check(len(commits)==len(report['commits'])==rc['completed']==report['completed'] and commits.keys()==complete
          and report['missing']==len(expected)-len(commits),'physical commits')
    rows=[]
    animals={c['animal'] for c in cases.values()}
    fixed={(c['case'],t,mode,m) for c in cases.values() for t in TARGETS for mode in ('W','RAW')
           for m in (['BASE',*['LOCAL_'+a for a in animals]] if mode=='W' else ['BASE','LOCAL_'+c['animal']])}
    observed=set()
    for key,l in expected.items():
        boundary()
        a,t,mode,model=(l[k] for k in ('animal','target','input','model'))
        c=cases[l['case']]
        check(a==c['animal'] and t in TARGETS and mode in ('RAW','W') and
              (not model.startswith('LOCAL_') or model.removeprefix('LOCAL_') in animals),'foreign donor or receiver')
        obs=all_rows[key]
        if model=='BASE' or model.startswith('LOCAL_'):
            observed.add((c['case'],t,mode,model))
        if obs['state']!='COMPLETE':
            check(obs['state']=='NOT_RUN_OR_WAIT_MODEL','unknown CHECK state')
            rows.append(dict(l,state=obs['state'],logical_id=key,reason=obs.get('reason') or obs['state'],
                             required=dict(weights=model,input=mode,case=c['case'],target=t)))
            continue
        unit=obs['unit_key']
        check(_identifier(unit) and _identifier(obs['weights_sha256']),'CHECK unit and weights')
        cm=commits[unit]
        data=evidence.json('check/units/'+unit+'/result.json',cm['sha256'])
        weight=weights.setdefault((model,t),obs['weights_sha256'])
        rows.append(prediction(obs,l,c,plan,weight,data,cm,ledger[a,c['scene'],t]['grid']))
    check(observed==fixed,'factorial or transfer design')
    # A publication may be partial. It cannot switch reference geometry between completed arms.
    by_case={}
    for r in rows:
        if r['state']=='COMPLETE':
            check(by_case.setdefault((r['case'],r['target']),r['binding'])==r['binding'],'different GT or support between arms')
    return rows,report
