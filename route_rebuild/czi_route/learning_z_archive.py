"""Read-only verification of the historical experimental multi-n /1 format.

It predated the explicit observed support and operational hold policy. Do not
rewrite it or implicitly treat its recorded winner as a current /2 release.
"""
from collections import defaultdict
import math
from .remote_contracts import digest,require,read_json,sha256
from .core import TARGETS,MODEL_SHA256
from . import xy_volume_profiles as P,xy_volume_selection as S

ROSTER='compass.experiment-z-train-roster/1'
REPORT='compass.experiment-z-method-selection/1'
PROFILE='compass.experiment-z-profile/1'
SET='compass.experiment-z-selected-set/1'
POLICY=dict(schema='compass.experiment-z-selection-policy/1',scope='ALL_ACTIVE_PROJECT_TRAIN',
    reference='BASE_W_ORIGINAL_VOLUME_GT',objective='EQUAL_MOUSE_MEAN_TRAIN_3D_AP50',
    guard='FIXED_G0_ON_EVERY_TRAIN',families=['G0','G1','U0'],tie_tolerance=1e-8,CHECK_used=False)
ERRORS=('XV_PARTIAL_SCORE','XV_GRAPH_BUDGET','USEG_UNSUPPORTED_FOREGROUND','NO_CONFIRMED_TRAIN_LINKS')


def verified(v):
    require(v.get('sha256')==digest({k:x for k,x in v.items() if k!='sha256'}),
            'XZ_ARCHIVE_CHANGED','Изменён исторический отчёт общего Z.')
    return v


def roster(r):
    verified(r);fields=r['fields'];members=r['members']
    require(r['schema']==ROSTER and r['target'] in TARGETS and r['experiment_id']
            and members and len(set(members.values()))==len(members) and len(fields)>=2
            and set(members)=={f['project_id'] for f in fields}
            and fields==sorted(fields,key=lambda s:(s['project_id'],s['scene_id'])),
            'XZ_ARCHIVE_CHANGED','Неверный исторический TRAIN roster.')
    require(len({(f['project_id'],f['scene_id']) for f in fields})==len(fields)
            and len({f['native_identity'] for f in fields})==len(fields)
            and len({f['source_id'] for f in fields})==len(fields),'XZ_ARCHIVE_CHANGED','Повторный TRAIN.')
    for f in fields:
        require(f['role']=='TRAIN' and f['target']==r['target'] and f['biological_unit_id']==members[f['project_id']],
                'CHECK_CALIBRATION_FORBIDDEN','Чужая роль/канал.')
        for k in ('source_id','GT_sha256','preparation_sha256'):sha256(f[k])
    return r


def candidate(i,obs,guards,fields):
    require(len(obs)==len(guards)==len(fields),'XZ_ARCHIVE_CHANGED','Неполная историческая оценка.')
    failed=[];totals=defaultdict(list);cfg=P.RECIPE['calibration']
    for f,x,g in zip(fields,obs,guards):
        S.finite_score(g);require(x['source_id']==f['source_id'],'XZ_ARCHIVE_CHANGED','Чужой TRAIN score.')
        if 'error' in x:
            require(set(x)=={'source_id','error'} and x['error'] in ERRORS,'XZ_ARCHIVE_CHANGED','Чужая ошибка.')
            failed.append(dict(source_id=f['source_id'],reasons=[x['error']]));continue
        require(set(x)=={'source_id','score'},'XZ_ARCHIVE_CHANGED','Неверная строка.')
        s=x['score'];S.finite_score(s);totals[f['biological_unit_id']].append(s['AP50'])
        reasons=['AP75'] if s['AP75']<g['AP75']-cfg['AP75_max_regression_to_G0'] else []
        reasons.extend(k for k in ('split','merge','count') if s[k]>g[k]*cfg['topology_count_max_multiplier_to_G0']+cfg['topology_count_max_additive_to_G0'])
        if reasons:failed.append(dict(source_id=f['source_id'],reasons=reasons))
    mean=sum(sum(v)/len(v) for _,v in sorted(totals.items()))/len(totals) if sum(map(len,totals.values()))==len(fields) else None
    return dict(candidate=i,observations=obs,admitted=not failed,failed=failed,mean_AP50=mean)


def report(v):
    verified(v);b=verified(v['binding']);r=roster(b['roster']);f=r['fields'];scales=v['scales']
    require(v['schema']==REPORT and v['CHECK_used'] is False and v['scientific_qualification'] is False
            and b['policy_sha256']==digest(POLICY) and b['recipe_sha256']==P.RECIPE_SHA and b['environment'] in ('REAL','SYNTHETIC')
            and len(b['inputs'])==len(v['guards'])==len(v['distributions'])==len(f)
            and set(v['methods'])==set(v['parameters'])==set(b['runtimes'])==set(S.METHODS),
            'XZ_ARCHIVE_CHANGED','Неполный исторический отчёт.')
    require(scales is None or len(scales)==3 and all(math.isfinite(x) and x>=0 for x in scales) and scales==sorted(scales),
            'XZ_ARCHIVE_CHANGED','Неверные квантили.')
    for row,source,d in zip(f,b['inputs'],v['distributions']):
        pv=source['provenance']
        require(all(source[k]==x for k,x in row.items()) and d['source_id']==row['source_id']
                and d['scene_id']==row['scene_id'] and source['grid']['spacing_zyx_um']==b['spacing']
                and source['grid']['extent']=='CORE_ONLY' and pv['preparation_sha256']==row['preparation_sha256']
                and pv['mode']=='BASE' and (b['environment']=='SYNTHETIC' or pv['weights_sha256']==MODEL_SHA256),
                'XZ_ARCHIVE_CHANGED','Чужая привязка исторического TRAIN.')
    require(len({x['provenance']['inference_profile_sha256'] for x in b['inputs']})==1,'XZ_ARCHIVE_CHANGED','Разный XY inference.')
    for m in S.METHODS:
        tab=v['parameters'][m];out=v['methods'][m]
        require(tab==P.candidates(m,b['spacing'],scales) and len(out['results'])==len(tab),'XZ_ARCHIVE_CHANGED','Неполная таблица.')
        for j,row in enumerate(out['results']):
            if scales is None and m!='U0':require(all(x.get('error')=='NO_CONFIRMED_TRAIN_LINKS' for x in row['observations']),'XZ_ARCHIVE_CHANGED','Нет подтверждённых связей.')
            require(row==candidate(j,row['observations'],v['guards'],f),'XZ_ARCHIVE_CHANGED','Не воспроизводится историческая оценка.')
        require(out['chosen']==S.best_candidate(out['results']),'XZ_ARCHIVE_CHANGED','Неверный кандидат.')
    win=S.winner(v['methods']);decision=S.decision(v['methods'])
    if decision['reason']=='MAX_EQUAL_TRAIN_MEAN_AP50':decision['reason']='MAX_EQUAL_MOUSE_MEAN_TRAIN_AP50'
    require(win==v['winner'] and v['decision']==decision and v['state']==('SELECTED' if win else 'NO_ADMISSIBLE_METHOD'),
            'XZ_ARCHIVE_CHANGED','Не воспроизводится исторический выбор.')
    return v


def profile(v):
    r=report(v['calibration']['report']);b=r['binding'];t=b['roster'];m=r['winner']
    require(m,'XZ_ARCHIVE_CHANGED','Нет победителя.')
    j=r['methods'][m]['chosen'];expected=dict(schema=PROFILE,method=m,parameters=r['parameters'][m][j],
        environment_kind=b['environment'],calibration=dict(role='TRAIN',CHECK_used=False,target=t['target'],
        spacing_zyx_um=b['spacing'],binding=dict(runtime=b['runtimes'][m]),sources=[s['scene_id'] for s in t['fields']],report=r),
        scientific_qualification=False)
    require(v==expected,'XZ_ARCHIVE_CHANGED','Чужой исторический профиль.')
    return v


def read_set(path):
    v=verified(read_json(path));require(v['schema']==SET and v['targets']==[t for t in TARGETS if t in v['profiles']]
        and v['targets'] and set(v['targets'])==set(v['profiles']) and v['CHECK_used'] is False and v['scientific_qualification'] is False,
        'XZ_ARCHIVE_CHANGED','Чужой исторический комплект.')
    scope=None
    for t,p in v['profiles'].items():
        profile(p);r=p['calibration']['report']['binding']['roster']
        require(r['target']==t and r['experiment_id']==v['experiment_id'],
                'XZ_ARCHIVE_CHANGED','Чужой эксперимент или канал.')
        k=[r['members'],[(x['project_id'],x['scene_id']) for x in r['fields']],p['environment_kind']]
        if scope is None:scope=k
        require(k==scope,'XZ_ARCHIVE_CHANGED','Разный состав исторических TRAIN.')
    return v
