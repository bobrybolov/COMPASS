"Study-dependent module description is in the Dataset."
from study_inputs import study_value
import argparse
from collections import Counter, defaultdict
import csv
import gzip
import json
import math
import os
from pathlib import Path

from czi_route.core import TARGETS, file_hash, atomic_json
from czi_route.measurement_guard import point_inside
from biology_fields import RULES, REFERENCE
from intake import read

MARK=dict(zip(TARGETS,('TH','NeuN','DAPI')))
WEEKS={study_value('biology_tables.l17c7'):1,study_value('biology_tables.l17c18'):4,study_value('biology_tables.l17c29'):6,study_value('biology_tables.l17c42'):8}
DONOR={'488_soma':'647_soma','647_soma':'DAPI_nucleus'}
PROFILES=('ALL_IDS',*RULES,'UNION_4')
ZONES=('whole','inner','edge')

def keep(o,profile,minz):
    truth=dict(o['rules'])
    truth['LOW_AXIAL_SUPPORT']=('TRUE' if len(o['z'])<minz else 'FALSE') if o['z'] else 'UNKNOWN'
    keys=RULES if profile=='UNION_4' else () if profile=='ALL_IDS' else (profile,)
    return not any(truth[k]=='TRUE' for k in keys), any(truth[k]=='UNKNOWN' for k in keys)

def zone(o,key):
    return o['core'] if key=='whole' else o['inner'] if key=='inner' else o['core'] and not o['inner']

def quantity(volumes,zone_name,ids=None):
    def number(p):
        if ids is None:return p['volume_um3']
        return math.fsum(v for k,v in p['mask_um3'].items() if int(k) in ids)
    if zone_name=='edge':
        return max(0.,number(volumes['whole'])-number(volumes['inner']))
    return number(volumes[zone_name])

def eligible(objects,profile,minz):
    return {o['id'] for o in objects if keep(o,profile,minz)[0]}

def save(path,rows):
    if not rows: return
    temp=path.with_suffix('.tmp')
    with temp.open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(rows[0]),lineterminator='\n');writer.writeheader();writer.writerows(rows)
    os.replace(temp,path)

def close(a,b):
    if not math.isclose(a,b,rel_tol=2e-9,abs_tol=2e-5):raise ValueError(f'Conservation failure {a} {b}')

def field_records(d):
    a=d['animal']; scene=d['scene'];g=d['grid']
    z=g['core_source_z']
    depth=len(z)*g['spacing_zyx_um'][0]
    if z!=list(range(z[0],z[0]+study_value('biology_tables.l56c31'))) or not math.isclose(depth,22.5):raise ValueError('Unexpected native depth')
    ch=d['channels']
    bases=dict(animal=a,week=WEEKS[a],scene=scene,czi=d['source_sha256'])
    for t,c in ch.items():
        objs=c['objects']; donor=DONOR.get(t); partner=ch.get(donor)
        for k in (2,3,4):
            for prof in PROFILES if k==3 else ('UNION_4',):
                accepted=eligible(objs,prof,k)
                flags={o['id']:keep(o,prof,k)[1] for o in objs}
                for target_domain in ('GEOMETRIC','TISSUE',*(['DONOR_MASK','DONOR_FRAME'] if partner else [])):
                    for donor_qc in (('ALL_IDS',prof) if partner and target_domain=='DONOR_MASK' and prof!='ALL_IDS' else ('ALL_IDS',)):
                        donor_ids=eligible(partner['objects'],donor_qc,k) if target_domain=='DONOR_MASK' else None
                        dframe=d['frames']['channel'][donor] if target_domain=='DONOR_FRAME' else None
                        for zn in ZONES if dframe is None else ('whole',):
                            options=[o for o in objs if o['id'] in accepted and zone(o,zn)]
                            vol=None;why=None;own_depth=None
                            if target_domain=='GEOMETRIC':
                                vol=quantity(c['volumes'],zn)
                                if zn=='inner':
                                    frame=d['frames']['inner']; own_depth=max(0.,frame['upper_xyz_um'][2]-frame['lower_xyz_um'][2])
                            elif target_domain=='TISSUE':
                                if c.get('tissue') is None:why=d['tissue_reason'] or 'TISSUE_SUPPORT_UNKNOWN'
                                else:vol=quantity(c['tissue'],zn)
                                options=[o for o in options if o['tissue'] is True]
                            elif target_domain=='DONOR_MASK':
                                vol=quantity(partner['volumes'],zn,donor_ids)
                                options=[o for o in options if o['at_anchor'].get(donor) in donor_ids]
                            else:
                                full=c['volumes']['whole']['volume_um3']
                                if not math.isclose(full,d['frames']['whole']['volume_um3'],rel_tol=1e-10):
                                    why='DONOR_FRAME_OBSERVED_SUPPORT_UNKNOWN'
                                else:vol=dframe['volume_um3']
                                options=[o for o in options if point_inside(o['point'],dframe)]
                                own_depth=max(0.,dframe['upper_xyz_um'][2]-dframe['lower_xyz_um'][2])
                            n=len(options) if vol is not None else None
                            factor=40/depth
                            # Historical donor frame is a stand-alone rectangular column.
                            if dframe is not None and own_depth: factor=40/own_depth
                            yield dict(**bases,channel=MARK[t],domain=target_domain,
                                 donor=MARK[donor] if target_domain.startswith('DONOR_') else '',
                                 zone=zn,min_z=k,qc=prof,donor_qc=donor_qc,N=n,V_um3=vol,
                                 unknown_objects=sum(flags[o['id']] for o in options) if n is not None else None,
                                 complete_objects=sum(o['complete'] for o in options) if n is not None else None,
                                 density_mm3=n*1e9/vol if vol else None,
                                 factor40=factor,N40=n*factor if n is not None else None,V40_um3=vol*factor if vol is not None else None,
                                 independent_frame_factor40=40/own_depth if own_depth else None,
                                 independent_frame_N40=n*40/own_depth if n is not None and own_depth else None,
                                 independent_frame_V40_um3=vol*40/own_depth if vol is not None and own_depth else None,
                                 state=why or ('VALID_EMPTY_DOMAIN' if vol==0 else 'OBSERVED'))

def main():
    ap=argparse.ArgumentParser();ap.add_argument('run',type=Path);ap.add_argument('--partial',action='store_true')
    ap.add_argument('--branch',choices=['LOCAL','BASE'],default='LOCAL')
    ap.add_argument('--expanded',action='store_true');args=ap.parse_args()
    run=args.run;out=run/('article-tables-preview' if args.partial else 'article-tables')
    if args.expanded or args.branch=='BASE':
        out=run/'domain-tables'/(args.branch+(study_value('biology_tables.l112c46') if args.expanded else study_value('biology_tables.l112c75')))
    out.mkdir(exist_ok=True,parents=True)
    cat=read(run/'catalog/catalog.json')
    expected={(x['animal'],x['scene']) for x in cat}
    roots=[run/('biology' if args.branch=='LOCAL' else 'common/biology')]
    if args.expanded:
        checkpoint=read(run/'receipts/extra-gpu-complete.json')
        extra=run/'extra-prepared/roster.json'
        if checkpoint['state']!='COMPLETE' or checkpoint['roster']!=file_hash(extra):
            raise ValueError('Unverified passport field roster')
        decisions=run/'extra-scoring/eligible-fields.json'
        if file_hash(decisions)!=checkpoint['eligibility']:raise ValueError('Eligibility changed')
        accepted={row['scene'] for row in read(decisions)['fields'] if row['eligible']}
        if not accepted <= {r['scene'] for r in read(extra)['rows']}:raise ValueError('Foreign additional scene')
        expected.update((study_value('biology_tables.l126c25'),sid) for sid in accepted)
        roots.append(run/'extra-biology'/args.branch)
        assert len(expected)==study_value('biology_tables.l128c30')+checkpoint['scenes']
        out=run/'domain-tables'/(args.branch+'-'+str(len(expected)));out.mkdir(parents=True,exist_ok=True)
    seen=set();agg=defaultdict(Counter); totals=Counter();quality=Counter();raw=[];cross=[];inputs=[]
    temp=out/'field-domains.csv.gz.part'
    with gzip.open(temp,'wt',encoding='utf-8',newline='') as stream:
        writer=None
        for rec in sorted(p for root in roots for p in root.glob('*/*.receipt.json')):
            proof=read(rec);key=(proof['animal'],proof['scene']);p=rec.with_name(proof['scene']+'.json.gz')
            if key in seen or key not in expected or file_hash(p)!=proof['sha256']:raise ValueError('Unbound input '+str(key))
            seen.add(key);d=json.load(gzip.open(p));inputs.append(dict(animal=key[0],scene=key[1],sha256=proof['sha256']))
            if d['guard']!=REFERENCE:raise ValueError('Foreign P10')
            field={}
            for r in field_records(d):
                if writer is None:
                    writer=csv.DictWriter(stream,fieldnames=list(r),lineterminator='\n');writer.writeheader()
                writer.writerow(r)
                dims=tuple(r[k] for k in ('animal','channel','domain','donor','min_z','qc','donor_qc'))
                field[dims,r['zone']]=r
                v=agg[dims+(r['zone'],)]
                v['fields_expected']+=1
                if r['N'] is None: continue
                v['fields_observed']+=1
                for col in ('N','V_um3','unknown_objects','complete_objects','N40','V40_um3','independent_frame_N40','independent_frame_V40_um3'):
                    if r[col] is not None:v[col]+=r[col]
            for (dims,zn),r in field.items():
                if zn=='whole' and (dims,'inner') in field and r['N'] is not None:
                    for col in ('N','V_um3','N40','V40_um3'):
                        close(r[col],field[dims,'inner'][col]+field[dims,'edge'][col])
            for t,c in d['channels'].items():
                o=c['objects']; totals[d['animal'],t,'objects']+=len(o)
                totals[d['animal'],t,'background_observed']+=sum(i['background']['state']=='OBSERVED' for i in o)
                totals[d['animal'],t,'q_net_observed']+=sum(i['q_net'] is not None for i in o)
                for i in o:
                    if not i['core']: continue
                    for zn in ('whole','inner' if i['inner'] else 'edge'):
                        yes='|'.join(k for k in RULES if i['rules'][k]=='TRUE') or 'NONE'
                        unk='|'.join(k for k in RULES if i['rules'][k]=='UNKNOWN') or 'NONE'
                        quality[d['animal'],MARK[t],zn,yes,unk]+=1
                whole=c['raw'].get('whole_core') or {}
                for prof in ('ALL_IDS','UNION_4'):
                    rows=[i['core_raw'] for i in o if keep(i,prof,3)[0] and i['core_raw'].get('V_um3') is not None]
                    v=math.fsum(i['V_um3'] for i in rows);j=math.fsum(i['J_raw'] for i in rows)
                    if c['raw'].get('state')=='MISSING':
                        v,j=None,None
                    elif prof=='ALL_IDS':
                        close(v,sum(c['volumes']['whole']['mask_um3'].values()))
                    vw,jw=whole.get('V_um3'),whole.get('J_raw')
                    raw.append(dict(animal=d['animal'],scene=d['scene'],czi=d['source_sha256'],channel=MARK[t],qc=prof,
                         V_window_um3=vw,J_window=jw,V_masks_um3=v,J_masks=j,window_ADU=jw/vw if vw else None,
                         masks_ADU=j/v if v else None,mask_contribution_ADU=j/vw if vw and j is not None else None))
                if t!='DAPI_nucleus':continue
                for zn in ZONES:
                    for prof in ('ALL_IDS','UNION_4'):
                        selected=[i for i in o if zone(i,zn) and keep(i,prof,3)[0]]
                        for donor_cut in ('ALL_IDS','UNION_4'):
                            related=set()
                            for donor in TARGETS[:2]:
                                ok=eligible(d['channels'][donor]['objects'],donor_cut,3)
                                related.update(j for i,j,n in d['overlaps'][donor+'|'+t] if n and i in ok)
                            zero=sum(i['id'] not in related for i in selected)
                            cross.append(dict(animal=d['animal'],scene=d['scene'],czi=d['source_sha256'],zone=zn,qc=prof,donor_qc=donor_cut,
                                              nuclei=len(selected),no_common_core_voxel=zero,volume_um3=quantity(c['volumes'],zn)))
    if seen!=expected and not args.partial:raise ValueError(f'Missing {len(expected-seen)} fields')
    os.replace(temp,out/'field-domains.csv.gz')
    summary=[]
    for key,v in sorted(agg.items()):
        a,t,domain,donor,k,qc,dqc,zn=key
        ok=v['fields_observed']>0
        n,vol=v['N'],v['V_um3']
        summary.append(dict(animal=a,week=WEEKS[a],channel=t,domain=domain,donor=donor,min_z=k,qc=qc,donor_qc=dqc,zone=zn,
                     fields_observed=v['fields_observed'],fields_expected=v['fields_expected'],N=n if ok else None,V_um3=vol if ok else None,
                     density_mm3=n*1e9/vol if ok and vol else None,N40=v['N40'] if ok else None,V40_um3=v['V40_um3'] if ok else None,
                     independent_frame_N40=v.get('independent_frame_N40'),independent_frame_V40_um3=v.get('independent_frame_V40_um3'),
                     unknown_objects=v['unknown_objects'] if ok else None,complete_objects=v['complete_objects'] if ok else None,
                     state='OBSERVED' if ok and v['fields_observed']==v['fields_expected'] else 'PARTIAL' if ok else 'MISSING'))
    save(out/'animal-domains.csv',summary)
    save(out/'qc-intersections.csv',[dict(animal=a,channel=t,zone=z,true_flags=y,unknown_flags=u,N=n) for (a,t,z,y,u),n in sorted(quality.items())])
    save(out/'raw-fields.csv',raw);save(out/'overlap-fields.csv',cross)
    save(out/'field-sha256.csv',inputs)
    atomic_json(out/'receipt.json',dict(roster=len(expected),fields=len(seen),objects=[[*x,v] for x,v in sorted(totals.items())],
                state=('OBSERVED_PASSPORT_EXPANDED' if args.expanded else 'OBSERVED_REGISTERED_ROSTER') if seen==expected else 'PARTIAL',
                model_branch=args.branch,common_guard=REFERENCE,
                files={p.name:file_hash(p) for p in out.iterdir() if p.name!='receipt.json' and not p.name.endswith('.part')}))
if __name__=='__main__': main()
