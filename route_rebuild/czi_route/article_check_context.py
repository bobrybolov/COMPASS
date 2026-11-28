"""Source-bound Z windows, TRAIN histories, frozen stitch selectors and evaluation on shared Z."""
import json
from math import fsum, isfinite
from pathlib import Path

from . import adaptive_protocol, windowing, xy_volume_selection
from .article_check_math import close
from .article_intake_io import check, document, member
from .article_inventory import _identifier
from .core import TARGETS, identity


def window_scores(z, starts, planes, selected, object_evidence=None):
    check(z==sorted(set(z)) and starts==[z[i] for i in range(2,len(z)-10)]
          and all(len(planes[t])==len(z) and all(type(v) in (int,float) and isfinite(v) for v in planes[t])
                  for t in TARGETS),'window source Z or halo')
    if not starts:
        return dict(state='NO_ADMISSIBLE_START',starts=[],z=z,planes=planes,selected=selected,
                    recommended=None,central=None,flags=[],channels={})
    candidates=[]
    for s in starts:
        i=z.index(s)
        candidates.append(dict(start_index=i,source_z=z[i:i+9],
                               H_raw={t:fsum(planes[t][i:i+9])/9 for t in TARGETS}))
    chosen,_,flags=windowing.rank_windows(candidates,z,9,.02,object_evidence)
    central=min(candidates,key=lambda w:(abs(w['start_index']+4-(len(z)-1)/2),w['source_z'][0]))
    observed=next((w for w in candidates if w['source_z']==selected),None)
    channels={}
    for t in TARGETS:
        h=[w['H_raw'][t] for w in candidates]
        score=observed['H_raw'][t] if observed else None
        channels[t]=dict(h=h,selected=score,delta_center=score-central['H_raw'][t] if observed else None,
                         delta_mean=score-fsum(h)/len(h) if observed else None,regret=max(h)-score if observed else None)
    return dict(state='OBSERVED' if observed else 'ARCHIVED_WINDOW_INADMISSIBLE',z=z,starts=starts,planes=planes,
                selected=selected,central=central['source_z'],recommended=chosen['source_z'],flags=flags,channels=channels)


def windows(ev, ledger, boundary):
    registered={(a,s):u for (a,s,t),u in ledger.items() if t==TARGETS[0]}
    rows={}; base='four_window_photometry/'
    if member(ev.directory,base+'receipt.json').is_file():
        manifest=ev.json(base+'receipt.json')
        listing=ev.csv(base+'source-files.csv',manifest['artifacts']['source-files.csv'])
        for source in listing:
            boundary()
            a,sha=source['animal'],source['czi']
            check(_identifier(sha), 'window CZI')
            rel='window-evidence/'+a+'/'+sha
            if not member(ev.directory,rel+'.json').is_file():
                continue
            rc=ev.json(rel+'.receipt.json')
            data=ev.json(rel+'.json',source['sha256'])
            check(rc['sha256']==source['sha256'] and rc['binding']['source']==data['source']==sha
                  and data['animal']==a and rc['scenes']==len(data['rows'])==int(source['scenes']), 'window evidence')
            for item in data['rows']:
                key=a,item['scene']
                if key not in registered:
                    continue
                u=registered[key]
                check(key not in rows and item['selectors']==u['selector'] and u['source_sha']==sha,'window field')
                w=item.get('window') or {}
                if not w.get('channels'):
                    rows[key]=dict(state='WAIT_PLANE_SCORES',channels={})
                    continue
                z=w['acquired_z']
                check(z==u['capture']['source_z'] and w['method']=='P03/0.7','window acquisition or policy')
                result=window_scores(z,w['admissible_starts'],{t:w['channels'][t]['P'] for t in TARGETS},
                                     u['grid']['core_source_z'],w.get('object_evidence'))
                check(w['chosen']==u['grid']['core_source_z'],'window source')
                if result['recommended'] is not None:
                    check(w['p03']==result['recommended'] and w['central']==result['central'],'window replay')
                for t,c in result['channels'].items():
                    archived=w['channels'][t]
                    check(len(c['h'])==len(archived['H']) and all(close(x,y) for x,y in zip(c['h'],archived['H']))
                          and (result['state']!='OBSERVED' or close(c['selected'],archived['chosen'])), 'H(s)')
                rows[key]=dict(result,evidence=source['sha256'],method=w['method'])
    return [dict(animal=a,scene=s,czi=u['source_sha'],**rows.get((a,s),dict(state='WAIT_PLANE_SCORES',channels={})))
            for (a,s),u in sorted(registered.items())]


def training(ev, animals, trains, weights):
    base='four_technical_'
    summaries=[];events=[];loss=[]
    if not member(ev.directory,base+'verification.json').is_file():
        return dict(summaries=[],events=[],loss=[],expected=3*len(animals),protocol=adaptive_protocol.protocol())
    manifest=ev.json(base+'verification.json')['outputs']
    def table(suffix):
        name=base+suffix+'.csv'
        return ev.csv(name,manifest['07_tables/data/'+name]['sha256'])
    for dest,suffix in [(summaries,'training_summary'),(events,'training_events'),(loss,'training_loss')]:
        for row in table(suffix):
            if row['animal'] in animals:
                check(row['target'] in TARGETS and row.get('CHECK_used','False')=='False','TRAIN history role')
                dest.append(row)
    keys={(s['animal'],s['target'],s['mode']) for s in summaries}
    check(len(keys)==len(summaries) and all((s['animal'],s['target'],s['mode']) in keys for s in events+loss),'TRAIN history keys')
    locations=({(r['path'],r['member']):r['sha256'] for r in table('sources')}
               if member(ev.directory,base+'sources.csv').is_file() else {})
    reports={}
    for s in summaries:
        src,_,frag=s['source'].partition('#/upstream/training/')
        path,_,item=src.partition('::')
        sha=locations.get((path,item))
        if not locations:
            s['source_sha256']=None
            continue
        check(_identifier(sha),'TRAIN source commitment')
        s['source_sha256']=sha
        reports.setdefault(sha,{})[frag]=None
    for sha,fragments in reports.items():
        name='training/original/'+sha+'.json'
        if member(ev.directory,name).is_file():
            raw=document(ev.path(name,sha),limit=128*1024**2)
            sub={entry['file']:entry['value'] for entry in raw.get('upstream',{}).get('training',[])}
            for frag in fragments:
                fragments[frag]=sub[frag] if frag else raw
            del raw,sub
    for s in summaries:
        a,t,m=s['animal'],s['target'],s['mode']
        check(m in ('FINETUNE_XY_ADAPTIVE','FINETUNE_XY_FIXED_100'),'TRAIN policy')
        s['released']=bool(s['model_sha256'] and s['model_sha256']==weights['LOCAL_'+a,t])
        s['baseline_folds']={}
        frag=s['source'].partition('#/upstream/training/')[2]
        v=reports.get(s['source_sha256'],{}).get(frag)
        if v is None:
            s['baseline_state']='WAIT_SOURCE_TRAIN_REPORT'
            continue
        check(v['target']==t and v['mode']==m,'TRAIN extent')
        model=v.get('model') or {}
        check(not model or model['sha256']==s['model_sha256'] and model['CHECK_used'] is False,'TRAIN released weights')
        ctrl=v.get('controller') or {}
        s['recorded_date']=v.get('created_at') or v.get('date')
        s['selection_details']=v.get('selection')
        s['baseline_folds']={scene:{k:obs[k] for k in ('AP50','AP75')} for scene,obs in (ctrl.get('baseline') or {}).items()}
        check(set(s['baseline_folds'])<=trains[a,t],'baseline includes a CHECK or foreign source')
        s['baseline_state']='OBSERVED' if s['baseline_folds'] else 'NO_BASELINE_RECORDED'
        original={e['id']:e for e in ctrl.get('events',[])}
        local=[e for e in events if (e['animal'],e['target'],e['mode'])==(a,t,m)]
        for e in local:
            saved=original[e['event_id']]
            obs=saved['folds'][e['fold']]
            check(e['role']=='TRAIN_INTERNAL_VALIDATION_NOT_CHECK' and
                  {e['gradient_source'],e['validation_source']}==trains[a,t] and e['gradient_source']==obs['gradient_source']
                  and e['validation_source']==obs['validation_source'] and int(e['epoch'])==saved['epoch']
                  and all(close(float(e[k]),obs[k]) for k in ('AP50','AP75')), 'TRAIN fold evidence')
            e['recorded_date']=saved.get('created_at') or saved.get('date')
        check({(e['event_id'],e['fold']) for e in local}=={(i,f) for i,vv in original.items() for f in vv['folds']},
              'missing TRAIN event')
    return dict(summaries=summaries,events=events,loss=loss,expected=len(animals)*3,
                protocol=adaptive_protocol.protocol())


def assembly(ev,cases,trains,weights,projects):
    path='four_technical_server_20261127_v2/check-methods/report.json'
    out=dict(choices=[],checks=[],transitions=[],transition_fields=[])
    if member(ev.directory,path).is_file():
        v=ev.json(path)
        check(v['scientific_qualification'] is False,'stitch CHECK authority')
        seen=set()
        for c in v['choices']:
            a,t=c['animal'],c['target']; key=a,t
            check(key not in seen and set(c['TRAIN_sources'])==trains[key] and c['CHECK_used_for_selection'] is False,'stitch TRAIN split')
            seen.add(key)
            folder='assembly/'+a+'/'+t+'/'
            if not member(ev.directory,folder+'method-report.json').is_file():
                out['choices'].append(dict(c,state='WAIT_TRAIN_CANDIDATES'));continue
            raw=ev.json(folder+'method-report.json',c['selection_sha256'])
            xy_volume_selection.validate_report(raw)
            profile=ev.json(folder+'profile.json',c['profile_file_sha256'])
            frozen=ev.json(folder+'selected-set.json',c['selected_set_sha256'])
            winner=raw['winner']; binding=raw['binding']
            check(binding['target']==t and set(binding['sources'])==trains[key] and
                  binding['project_id']==projects[a]['source_project_id']
                  and (binding['project_id']==projects[a]['project_id'] or _identifier(projects[a]['alias_id']))
                  and frozen['CHECK_used'] is False and frozen['project_id']==binding['project_id']
                  and frozen['selected'][t]['method']==winner==c['method'] and frozen['selected'][t]['selection_sha256']==c['selection_sha256']
                  and frozen['selected'][t]['profile_sha256']==c['profile_file_sha256']
                  and raw['methods'][winner]['profile']==profile and identity(profile)==c['profile_content_digest'],
                  'stitch frozen winner')
            candidates=[dict(method=m,guards=part['guards'],parameters=part['candidate_plan']['parameters'],
                             results=part['results'],chosen=part['chosen'],reason=part['reason']) for m,part in raw['methods'].items()]
            out['choices'].append(dict(c,state='TRAIN_FROZEN',parameters=profile['parameters'],binding=binding,
                                       candidates=candidates,decision=xy_volume_selection.decision(raw['methods'])))
        lookup={(c['animal'],c['scene']):case for case,c in cases.items()}
        choices={(r['animal'],r['target']):r for r in out['choices']}
        native=ev.csv('four_technical_check_native_fields.csv',v['native_table_sha256'])
        original={(r['animal'],r['scene_id'],r['target']):r for r in native if r['arm']=='LOCAL' and r['metric']=='AP50'}
        sample=v.get('example')
        if sample:
            check(sample['GT_source_sha256']==cases[sample['case']]['GT_source_sha256']
                  and sample['target'] in TARGETS and all(sample['checks'].values()),'3D reference example')
            out['id_example']=sample
        seen=set()
        for f in v['fields']:
            a,t=f['animal'],f['target']
            case=lookup[a,f['scene']]
            check((case,t) not in seen,'duplicate stitch CHECK')
            seen.add((case,t))
            choice=choices[a,t]
            src=original[a,f['scene'],t];c=cases[case]
            check(src['CHECK_used_to_select']=='False' and src['GT_identity']==f['GT_identity'] and src['CZI_SHA256']==c['CZI_SHA256']
                  and json.loads(src['source_z'])==c['core_z'] and src['profile_sha256']==f['CHECK_profile_digest']
                  and int(src['N_GT'])==f['N_GT'] and int(src['N_pred'])==f['N_pred'] and close(float(src['value']),f['AP50'])
                  and int(src['N_split_GT'])==f['split_candidates'] and int(src['N_merge_pred'])==f['merge_candidates'],
                  'archived CHECK native metric or domain')
            check(f['method']==choice['method'] and f['CHECK_profile_digest']==choice['profile_content_digest']
                  and f['frozen_profile_file_sha256']==choice['profile_file_sha256'],'CHECK frozen profile mismatch')
            state='ARCHIVED_PROFILE_ONLY' if not f['weights_sha256'] else 'ARCHIVED_PROFILE_AND_WEIGHTS'
            check(not f['weights_sha256'] or f['weights_sha256']==weights['LOCAL_'+a,t],'archived CHECK weights')
            out['checks'].append(dict(f,case=case,state=state,source_z=c['core_z'],prepared=src['prepared_input_sha256'],
                                      reference_status=src['reference_status'],gt_history=src['GT_bias']))
    trans='four_stitch_transitions/'
    if member(ev.directory,trans+'receipt.json').is_file():
        receipt=ev.json(trans+'receipt.json')
        check(receipt['gt_used_for_link_selection'] is False and receipt['model_input']=='W'
              and receipt['weights']=='LOCAL_FOR_RECIPIENT' and receipt['stages']==['CHECK'],'stitch transition source')
        fields=ev.csv(trans+'fields.csv',receipt['files']['fields.csv'])
        keys={}
        for f in fields:
            case=cases[f['case']]; key=(f['case'],f['target'],f['basis'])
            check(key not in keys and case['animal']==f['animal'] and case['CZI_SHA256']==f['source_sha256']
                  and _identifier(f['xy_sha256']) and _identifier(f['mask_pair_sha256'])
                  and f['weights_sha256']==weights['LOCAL_'+f['animal'],f['target']] and json.loads(f['core_z'])==case['core_z'],
                  'stitch XY lineage')
            keys[key]=f
        records=ev.csv(trans+'object-transitions.csv',receipt['files']['object-transitions.csv'])
        for obj in records:
            parent=keys[obj['case'],obj['target'],obj['basis']]
            obj['animal']=parent['animal']
        out.update(transition_fields=fields,transitions=records,transition_source=receipt['source_sha256'])
    return out


def extents(ev,cases,guard):
    name='four_technical_server_20261127/check-extent-report.json'
    if not member(ev.directory,name).is_file():
        return []
    proof=ev.json('four_technical_extent_verification.json')
    report=ev.json(name,proof['source_report_sha256'])
    check(report['scientific_qualification'] is False,'extent scientific scope')
    rows=[];seen=set()
    for r in report['rows']:
        case=cases[r['case']];key=r['case'],r['target']
        check(key not in seen and r['target'] in TARGETS and case['animal']==r['animal'] and
              r['core_z']==case['core_z'] and r['GT_sha256']==case['GT_source_sha256']
              and r['CHECK_used_for_selection'] is False and r['accuracy_outside_nine'] is None,'extent shared nine')
        seen.add(key)
        p=r['P10_on_shared_nine']
        nine,extended=p['nine'],p['extended']
        check(nine['guard_id']==extended['guard_id']==guard and nine['frame']==extended['frame']
              and close(nine['V_um3'],extended['V_um3']),'extent P10')
        m=r['metrics_on_shared_nine']
        rows.append(dict(animal=r['animal'],case=r['case'],target=r['target'],state=r['state'],z=r['z'],
                         acquired=r['full_acquired_z'],core_z=r['core_z'],gt=r['GT_sha256'],mask=r['masks_sha256'],
                         observed=r['observed'],accuracy_outside=None,reason=r['accuracy_outside_reason'],
                         n9=nine['N'],nextended=extended['N'],volume=nine['V_um3'],
                         AP9=m['nine']['AP50'],APextended=m['extended']['AP50'],recipe=r['recipe9']['recipe_sha256']))
    return rows
