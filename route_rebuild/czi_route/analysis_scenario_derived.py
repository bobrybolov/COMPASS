"""Reuse frozen per-ID evidence and compute count-only sensitivity surfaces."""
from collections import Counter, defaultdict
import math
from pathlib import Path

from .analysis_check_sensitivity import MANUAL, USER
from .analysis_contracts import TARGETS, check_binding, file_binding, identity, read, require
from .analysis_dataset_math import DEPTHS, number, ratio, z_summary

Z_PARENT = dict(CORE='CORE',GUARD='CORE',EDGE='CORE',COMMON_CORE='COMMON_CORE',
    COMMON_ROI='COMMON_CORE',COMMON_EDGE='COMMON_CORE',T_COMMON_CORE='T_COMMON_CORE',
    T_COMMON='T_COMMON_CORE',T_COMMON_EDGE='T_COMMON_CORE')
FEATURES=('volume_um3','equivalent_diameter_um','axis_ratio_L1_L2','axis_ratio_L2_L3')


def assembly_evidence(provenance,objects,boundary):
    result={}
    for key,u in provenance.items():
        boundary()
        ref=u.get('upstream')
        if not ref or not Path(ref['path']).is_file():continue
        path=check_binding(ref);unit=read(path);files=unit.get('files',{})
        required=('diagnostics.json','candidates.json','nodes.json','profile.json')
        if not set(required)<=set(files) or not all((path.parent/n).is_file() for n in required):
            continue
        def load(name):
            binding=file_binding(path.parent/name)
            require(binding['sha256']==files[name],'SCENARIO_ASSEMBLY_BINDING','Граф сборки изменён.')
            return read(path.parent/name)
        diag=load('diagnostics.json');profile=load('profile.json')
        require(profile.get('id')==u['profile_sha256'] or files['profile.json']==u['profile_sha256'],
                'SCENARIO_ASSEMBLY_BINDING','Профиль графа относится к другому результату.')
        mapping=diag.get('local_global_map')
        # U0 overlap correspondence is a diagnostic rather than a candidate graph.
        if not isinstance(mapping,list):continue
        nodes={n['id']:n for n in load('nodes.json')};edges=load('candidates.json')
        degree=Counter()
        for e in edges:
            a,b=nodes[e['a']],nodes[e['b']]
            degree[a['id'],'out']+=1
            degree[b['id'],'in']+=1
        eligible={o['id'] for o in objects.get(key,())}
        global_degree={}
        for m in mapping:
            gid,nid=m['global_id'],m['node_id']
            require(nid in nodes,'SCENARIO_ASSEMBLY_BINDING','Неизвестный узел в отображении ID.')
            if gid in eligible:
                global_degree[gid]=max(global_degree.get(gid,0),degree[nid,'out'],degree[nid,'in'])
        result[key]=global_degree
    return result


def _morphometry(data,recipe,active,retained):
    from .analysis_scenarios import _dist
    values=defaultdict(list)
    for rows in data['objects'].values():
        for obj in rows:
            if obj['scene_id'] not in active or obj['object_key'] not in retained:continue
            for f in FEATURES:
                if number(obj['context'].get(f)):
                    values[obj['target'],f].append(obj['context'][f])
            d=obj['domains'][recipe['domain']]
            raw_v=d.get('V_RAW_um3',d['V_um3'])
            signal=d.get('J_raw_covered',d.get('J_raw'))
            if number(signal) and number(raw_v) and raw_v>0:
                values[obj['target'],'OBJECT_RAW_MEAN',obj['acquisition_family']].append(signal/raw_v)
    for key,vals in sorted(values.items(),key=lambda item:str(item[0])):
        yield dict(target=key[0],feature=key[1],family=key[2] if len(key)==3 else None,
            state='OBSERVED',scope='RETAINED_ORIGINAL_ID',**_dist(vals))


def _clusters(data,recipe,active,retained):
    objects={r['object_key']:r for rows in data['objects'].values() for r in rows if r['scene_id'] in active}
    counters=defaultdict(Counter)
    for r in data['clusters']:
        o=objects.get(r['object_key'])
        if not o or not (o['domains'].get(recipe['domain']) or {}).get('P10'):continue
        if recipe['variant'] and o['variant']!=recipe['variant'] or recipe['family'] and o['acquisition_family']!=recipe['family']:
            continue
        key=tuple(r[k] for k in ('target','mode','family','reference_model_id','cluster_id'))
        counters[key]['assigned_parent']+=1
        counters[key]['retained']+=r['object_key'] in retained
    for key,c in sorted(counters.items(),key=lambda item:str(item[0])):
        yield dict(zip(('target','mode','family','reference_model_id','cluster_id'),key),
            N=c['retained'],parent_assignments=c['assigned_parent'],lost=c['assigned_parent']-c['retained'],
            retained_fraction=ratio(c['retained'],c['assigned_parent']),state='OBSERVED',
            frozen_model_refit=False,scope='P10_ASSIGNMENTS_IN_SELECTED_DOMAIN')


def _z_rows(data,recipe,active,retained):
    domain=recipe['domain']
    anchors={r['object_key'] for rows in data['objects'].values() for r in rows
             if r['scene_id'] in active and r['object_key'] in retained and
             (r['domains'].get(domain) or {}).get('anchor') is True}
    for row in data['z']:
        if row['scene_id'] not in active or row['domain']!=Z_PARENT[domain]:continue
        objects=[r for r in row['objects'] if r['object_key'] in anchors]
        state='OBSERVED' if objects else 'VALID_EMPTY'
        extra=z_summary(objects)
        if row['state']=='UNSUPPORTED':
            extra=dict(N=None,O=None,E=None,observed=None,expected=None,ER=None,delta_pp=None)
            state='UNSUPPORTED'
        yield dict(target=row['target'],scene_id=row['scene_id'],unit_key=row['unit_key'],domain=domain,
            parent_domain=row['domain'],object_keys=[r['object_key'] for r in objects],**extra,
            state=state,reason=row.get('reason'),scope='ACQUIRED_SOURCE_Z_ONLY')


def derived(data,recipe,active,retained):
    z=list(_z_rows(data,recipe,active,retained))
    for target in TARGETS:
        eligible=[r for r in z if r['target']==target and number(r['N'])]
        n=sum(r['N'] for r in eligible);o=sum(r['O'] for r in eligible)
        e=math.fsum(r['E'] for r in eligible)
        z.append(dict(target=target,domain=recipe['domain'],scope='AGGREGATE_ACQUIRED_SOURCE_Z_ONLY',
            N=n if eligible else None,O=o if eligible else None,E=e if eligible else None,
            ER=ratio(o,e),observed=ratio(o,n),expected=ratio(e,n),
            delta_pp=100*(o-e)/n if n else None,coverage=dict(expected=len(active),numeric=len(eligible)),
            state='OBSERVED' if eligible else 'UNSUPPORTED',reason=None if eligible else 'FROZEN_Z_EVIDENCE_UNAVAILABLE'))
    p18=[r for r in data['p18'] if r['scene_id'] in active]
    for target in TARGETS:
        for scope in sorted({r['scope'] for r in p18 if r['target']==target}):
            eligible=[r for r in p18 if r['target']==target and r['scope']==scope and number(r.get('delta_H'))]
            p18.append(dict(target=target,scope=scope+'_AGGREGATE',state='OBSERVED' if eligible else 'UNSUPPORTED',
                reason=None if eligible else 'P18_PAIRED_RATINGS_UNAVAILABLE',scene_ids=[r['scene_id'] for r in eligible],
                delta_H=math.fsum(r['delta_H'] for r in eligible)/len(eligible) if eligible else None,
                coverage=dict(expected=len(active),numeric=len(eligible))))
    changed=bool(recipe['risk'] or recipe['p16']!='ALL_IDS' or recipe['censor']!='KEEP')
    return dict(SCENARIO_Z=z,SCENARIO_P18=p18,SCENARIO_CLUSTERS=_clusters(data,recipe,active,retained),
        SCENARIO_MORPHOMETRY=_morphometry(data,recipe,active,retained),
        SCENARIO_DISTRIBUTION_STATE=[dict(endpoint='SPATIAL_CURVES',
            state='NOT_RECOMPUTED' if changed or recipe['scene_rule']!='FACTUAL' else 'PARENT_REFERENCE',
            reason='SCENE_OR_ID_MEMBERSHIP_MAY_CHANGE' if changed or recipe['scene_rule']!='FACTUAL' else None),
            dict(endpoint='NATIVE_RAW_HISTOGRAMS',
                state='NOT_COMPUTED' if recipe['risk'] or changed or recipe['scene_rule']!='FACTUAL' else 'PARENT_REFERENCE',
                reason='EXACT_HISTOGRAM_REQUIRES_NATIVE_PASS' if changed or recipe['scene_rule']!='FACTUAL' else None)])


def depth_rows(data,recipe,supports):
    """Weighted per-plane signal on the actually acquired source-Z lattice."""
    allowed={r['unit_key'] for r in supports if number(r['V_RAW'])}
    grouped=defaultdict(list)
    # Whole RAW is invariant under the ID filter. The committed whole
    # profile is valid for every mask membership on the same scene support.
    for scene,target,family,z,v,j,unit in data['profiles'].get((recipe['domain'],'ALL_IDS'),()):
        if unit in allowed and family:
            grouped[target,family,z].append((scene,v,j,unit))
    for (target,family,z),parts in sorted(grouped.items()):
        v=math.fsum(p[1] for p in parts);j=math.fsum(p[2] for p in parts)
        yield dict(target=target,family=family,source_z=z,domain=recipe['domain'],unit='ADU',
            value=ratio(j,v),numerator=j,denominator=v,formula='ΣJ whole / ΣV native RAW',
            scene_ids=[p[0] for p in parts],unit_keys=[p[3] for p in parts],
            scope='ACQUIRED_PLANES_ONLY',state='OBSERVED' if v else 'VALID_EMPTY',
            reason=None if v else 'ZERO_NATIVE_PLANE_VOLUME')


def _axis(bounds,steps=16,*,integer=False):
    lo,hi=bounds
    if lo==hi:return [lo]
    return sorted({round(lo+(hi-lo)*(i/steps)) if integer else lo+(hi-lo)*(i/steps)
                   for i in range(steps+1)})


def coefficient_value(a,b,k_a,k_b):
    x,y=a*k_a,b*k_b
    d=x-y;r=ratio(x,y)
    require(all(number(v) for v in (x,y,d)) and (r is None or number(r)),
            'SCENARIO_COEFFICIENT_OVERFLOW','Гипотеза вышла за численный диапазон.')
    return dict(N_A=x,N_B=y,delta=d,ratio=r)


def maps(recipe,sensitivity):
    spec=recipe['correction'];mode=spec['mode']
    for row in sensitivity:
        if row['kind']!='PAIR' or row['state'] not in ('ESTIMATED','PARTIAL'):continue
        a,b=row['target'].split('/')
        A,B=spec.get('channels',{}).get(a),spec.get('channels',{}).get(b)
        if not A or not B:continue
        if mode==USER:
            n_a,n_b=row['N_A_matched_observed'],row['N_B_matched_observed']
            points=[dict(x=x,y=y,**coefficient_value(n_a,n_b,x,y))
                for x in _axis(A['bounds']) for y in _axis(B['bounds'])]
            yield dict(target=row['target'],kind='COEFFICIENT',x_label='k A',y_label='k B',
                declared=[A['k'],B['k']],baseline=[1,1],N_A=n_a,N_B=n_b,equality='k_A·N_A = k_B·N_B',
                points=points,state='ESTIMATED',value_kind='SCENARIO_ESTIMATE')
        elif mode==MANUAL and recipe['depth']==DEPTHS[0]:
            n_a,n_b=row['N_A_observed'],row['N_B_observed']
            # Net count errors are the exact projection of the four declared
            # independent integer intervals. Keep original ranges as evidence.
            def error(x):return [x['m'][0]-x['u'][1],x['m'][1]-x['u'][0]]
            points=[dict(x=x,y=y,N_A=n_a+x,N_B=n_b+y,delta=n_a+x-n_b-y,ratio=ratio(n_a+x,n_b+y))
                for x in _axis(error(A),integer=True) for y in _axis(error(B),integer=True)]
            yield dict(target=row['target'],kind='MANUAL',x_label='m A − u A',y_label='m B − u B',
                declared=None,baseline=[0,0],N_A=n_a,N_B=n_b,equality='N_A + m_A − u_A = N_B + m_B − u_B',
                channels={a:A,b:B},points=points,state='ESTIMATED',value_kind='SCENARIO_ESTIMATE')
