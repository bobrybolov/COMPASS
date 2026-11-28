"""Update-dose contrasts and paired F06 endpoints; aggregation stays within biological animals."""
from . import article_check_math as M
from .article_intake_io import check

MODELS=('A','B3600','B7200','C','D')
CONTRASTS=(('A','B3600','EQUAL_ADDITIONAL_DOSE'),('D','C','MATCHED_OPTIMIZER_RESTART'),
           ('B7200','C','COMPLETE_STRATEGIES_DIFFERENT_OPTIMIZER_HISTORY'))


def audit_dose(p, spec, parent, exposure):
    step=p['update']
    # Equal-n sampling has exact quotas at whole epoch boundaries in this archive.
    check(step%spec['updates_per_epoch']==0,'partial-epoch dose requires logged exposure')
    current={a:step//len(spec['animals']) for a in spec['animals']}
    prior=parent['current_by_animal'] if p['branch'] in 'CD' else {}
    total={a:current.get(a,0)+prior.get(a,0) for a in sorted(current.keys()|prior.keys())}
    check(exposure['additional_updates']==step and exposure['cumulative_finetune_updates']==sum(total.values())
          and exposure['updates_per_epoch']==spec['updates_per_epoch'] and exposure['optimizer_restart'] is True
          and exposure['initialization']==spec['initial'] and exposure['updates_per_animal_current']==current
          and {k:v for k,v in exposure['updates_per_animal_cumulative'].items() if v}==total
          and set(exposure['current_stage_animals'])==set(current) and set(exposure['inherited_stage_animals'])==set(prior),
          'F06 and TRAIN dose disagree')
    p.update(initial=spec['initial'],train=spec['sources'],animals=spec['animals'],source_shares=spec['source_shares'],
             inherited_by_animal=prior,current_by_animal=current,total_by_animal=total,total_updates=sum(total.values()),
             updates_per_epoch=spec['updates_per_epoch'],dose_basis='EXACT_EQUAL_N_WHOLE_EPOCHS')


def paired(cells, cases, points):
    row_index={}
    point_index={(p['model'],p['target']):p for p in points}
    for r in cells:
        if r['model'] not in MODELS or r['input']!='W':
            continue
        key=r['case'],r['target'],r['model']
        check(key not in row_index and cases[r['case']]['animal']==r['animal'],'duplicate or foreign CHECK')
        if r['state']=='COMPLETE':
            check(r['weights']==point_index[r['model'],r['target']]['weights'],'CHECK uses other weights')
            row_index[key]=r
        else:
            row_index[key]=None
    parties=sorted({c['animal'] for c in cases.values()})
    fields,groups=[],[]
    for t in sorted({p['target'] for p in points}):
        for a in parties:
            roster=sorted(k for k,c in cases.items() if c['animal']==a)
            for left,right,meaning in CONTRASTS:
                paired_left,paired_right=[],[]
                for case in roster:
                    l,r=(row_index.get((case,t,m)) for m in (left,right))
                    status='WAIT_MATCHED_CHECK'
                    if l and r:
                        status='OBSERVED' if all(l[k]==r[k] for k in ('binding','image','assembly','guard','frame')) else 'INCOMPATIBLE_CHECK'
                    lv,rv=({}, {})
                    if status=='OBSERVED':
                        lv,rv=(M.project([cell],1)['metrics'] for cell in (l,r))
                    fields.append(dict(left_values=lv,right_values=rv,case=case,animal=a,target=t,left=left,right=right,state=status,
                        left_source=l['logical_id'] if l else None,right_source=r['logical_id'] if r else None,
                        left_prediction=l['prediction_id'] if l else None,right_prediction=r['prediction_id'] if r else None))
                    if status=='OBSERVED':
                        paired_left.append(l)
                        paired_right.append(r)
                x,y=(M.project(rows,len(roster)) for rows in (paired_left,paired_right))
                effects={k:None if v is None or y['metrics'][k] is None else y['metrics'][k]-v for k,v in x['metrics'].items()}
                groups.append(dict(animal=a,target=t,left=left,right=right,interpretation=meaning,
                    left_exposure='SEEN_ANIMAL_NEW_FIELD' if a in point_index[left,t]['total_by_animal'] else 'UNSEEN_ANIMAL',
                    right_exposure='SEEN_ANIMAL_NEW_FIELD' if a in point_index[right,t]['total_by_animal'] else 'UNSEEN_ANIMAL',
                    expected=len(roster),matched=len(paired_left),complete=x['complete'],left_summary=x,right_summary=y,difference=effects))
    return fields,groups


def compare_archive(archived, cells, cases, points):
    lookup={(r['case'],r['target']):r for r in cells if r['state']=='COMPLETE' and r['model']=='A' and r['input']=='W'}
    weights={p['target']:p['weights'] for p in points if p['model']=='A'}
    output=[]
    for r in archived['rows']:
        if r['variant']!='POOLED':
            continue
        k=r['case'],r['target']
        a=lookup.get(k)
        check(k not in {(x['case'],x['target']) for x in output} and r['input']['weights_sha256']==weights[k[1]],
              'duplicate A archive field or changed weights')
        state='WAIT_MATCHED_CHECK'
        results={}
        if a:
            c=cases[k[0]]
            check(r['input']['CZI_SHA256']==a['czi'] and r['scene_id']==a['scene'] and
                  r['input']['W_SHA256']==c['W_source_sha256'] and r['input']['GT_SHA256']==c['GT_source_sha256'] and
                  r['input']['GT_acquired_Z']==c['core_z'] and r['input']['assembly']=='G0_FIXED', 'foreign archive A field')
            for mode,src in [('XY','metric_xy'),('3D','metric_3d')]:
                for m in ('AP50','AP75'):
                    u,v=r[src][m],a['spaces'][mode][m]['AP']
                    results[mode+'_'+m]=dict(archive=u,current=v,equal=M.close(u,v))
            for out,old,new in [('P10_GT','N_GT','gt'),('P10_PRED','N_prediction','pred'),('P10_VOLUME','V_um3','volume')]:
                u,v=r['P10'][old],a['p10'][new]
                results[out]=dict(archive=u,current=v,equal=M.close(u,v))
            ap_equal=all(v['equal'] for k,v in results.items() if '_AP' in k)
            if ap_equal and not results['P10_VOLUME']['equal']:
                state='MATCHED_AP_DIFFERENT_P10_SUPPORT'
            else:
                state='EXACT_NUMERICAL_MATCH' if all(x['equal'] for x in results.values()) else 'DIFFERENT_OBSERVATION'
        output.append(dict(case=k[0],target=k[1],state=state,values=results,archive_weights=weights[k[1]]))
    check(len(output)==archived['check_fields']*len(weights),'original A CHECK coverage')
    return output
