"""Replay SRC-017 and reconcile historical acquisition keys with the current native reader."""
from study_inputs import study_value
import argparse,csv,gzip,json,re,sys
from collections import Counter,defaultdict
from pathlib import Path
from scipy.stats import chi2
from czi_route.experiment_raw_metadata import IDENTITY_FIELDS
from czi_route.core import file_hash, atomic_json
from window_publish import table, read, MARK, WEEKS

def main(run,paper):
    sys.path.insert(0,str(paper/'tools'))
    from pair_guard_profiles import score, field_geometry
    root=Path(study_value('historical_profiles.l13c14'))
    pair=root/'COMPASS-SNc-6w8w-20261124.o6Vqoz'
    prior=root/'COMPASS-SNc-followup-20261124.N3I3Pv';reports=root/study_value('historical_profiles.l15c67')
    template=prior/'Frozen-profiles.json';archive=read(template);verified=read(prior/study_value('historical_profiles.l16c85'))['files']
    assert file_hash(template)==verified[template.name]
    inventory=root/'COMPASS-M05b.I4jF68i1/evidence/real-inventory-verified.json'
    old=read(inventory)['rows'];modes={};bridges=defaultdict(set);reverse=defaultdict(set)
    for proof in (run/'window-evidence').glob('*/*.receipt.json'):
        p=proof.with_name(proof.name.replace('.receipt',''));assert file_hash(p)==read(proof)['sha256']
        x=read(p)
        for v in x['rows']:
            if v['status']=='OBSERVED':
                for t,ph in v['photometry'].items():modes[x['animal'],v['scene'],t]=ph
    for v in old:
        key=v['biological_unit_id'],v['scene_id'],v['target'];ph=modes[key]
        for k,row in v['settings'].items():
            if k in IDENTITY_FIELDS:continue
            prev=row['value'];cur=ph['settings'].get(k,{}).get('value')
            if k=='detection_band' and isinstance(prev,str):
                prev=re.sub(r'^<Ranges>([^<>]+)</Ranges>$',r'\1',prev)
            if prev!=cur:raise ValueError(f'Descriptive settings differ for {key} {k}')
        bridges[v['mode_key']].add(ph['mode']);reverse[ph['mode']].add(v['mode_key'])
    assert len(old)==study_value('historical_profiles.l35c21') and all(len(s)==1 for s in (*bridges.values(),*reverse.values()))
    frozen=[]
    for p in archive['profiles']:
        t=dict(p);t['max_dist']=chi2.ppf(t['mahalanobis_quantile'],len(t['features']));frozen.append(t)
    fields,core,_=field_geometry(pair,reports)
    source=pair/'objects.jsonl.gz'
    assert file_hash(source)==archive['ledger_source_sha']==read(pair/'source-receipt.json')['files'][source.name]
    counts=defaultdict(Counter)
    with gzip.open(source,'rt') as f:
        for line in f:
            o=json.loads(line);a=o['animal'];tar=o['target'];s=o['scene']
            if o['object_id'] not in core[a,s,tar] or 'TRUE' in o['rule'].values():continue
            domains=['CORE_anchor']+(['P10_common'] if o['COMMON_P10'] else [])
            for t in frozen:
                if t['mode']!=o['mode'] or t['target']!=tar:continue
                component=score(t,o['values'])
                for d in domains:
                    counter=counts[a,t['animal'],tar,t['basis'],d]
                    counter['retained']+=1
                    if component is not None:counter['assigned']+=1;counter[component]+=1
    golden={}
    with (paper/'07_tables/data/pair_guard_profiles_20261125.csv').open() as f:
        for v in csv.DictReader(f):
            if v['qc']=='union4' and v['frame'] in ('CORE_anchor','P10_common'):
                golden[v['animal'],v['channel'],v['basis'],v['frame'],int(v['local_component'])]=v
    rows=[];hits=0
    for t in frozen:
        donor=t['animal'];target=t['target'];mode=next(iter(bridges[t['mode']]))
        for a in WEEKS:
            cover=sum(x['mode']==mode for (aa,s,tar),x in modes.items() if a==aa and target==tar)
            if cover and a not in (study_value('historical_profiles.l65c35'),study_value('historical_profiles.l65c44')):raise ValueError('New original-template receiver requires exact feature replay')
            for d in ('P10_common','CORE_anchor'):
                c=counts[a,donor,target,t['basis'],d]
                for idx,k in enumerate(t['candidate_components']):
                    if donor==a:
                        v=golden[a,MARK[target],t['basis'],d,k]
                        assert (int(v['N_profile']),int(v['N_retained']),int(v['N_assigned']))==(c[k],c['retained'],c['assigned'])
                        hits+=1
                    rows.append(dict(donor=donor,receiver=a,channel=MARK[target],basis=t['basis'],mode=t['mode'],current_mode=mode,
                        frame=d,candidate_pair=idx+1,donor_component=k,fields=cover,retained=c['retained'] if cover else None,
                        assigned=c['assigned'] if cover else None,profile_n=c[k] if cover else None,
                        fraction_retained=c[k]/c['retained'] if cover and c['retained'] else None,
                        fraction_assigned=c[k]/c['assigned'] if cover and c['assigned'] else None,
                        state='OBSERVED' if cover else 'ORIGINAL_PROFILE_NOT_EVALUABLE_ACQUISITION_MODE'))
    assert hits==len(golden)
    out=paper/'07_tables/data/four_historical_profiles';out.mkdir(parents=True,exist_ok=True)
    table(out/'transfer.csv',rows)
    table(out/'reader-bridge.csv',[dict(historical=o,current=next(iter(v))) for o,v in sorted(bridges.items())])
    atomic_json(out/'receipt.json',dict(inputs=dict(frozen=file_hash(template),inventory=file_hash(inventory),objects=file_hash(source)),
        verified_numeric_rows=hits,paired_native_rows=len(old),rule='ONE_TO_ONE_NEW_READER_NUMERIC_DETECTION_BAND_SAME_VALUES',
        receiver_scope='INCLUDES_32_PASSPORT_ACQUISITION_HEADERS_ONLY',results=file_hash(out/'transfer.csv')))
    print('historical',hits,'self-replicated;',len(rows),'applications')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('paper',type=Path);main(**vars(p.parse_args()))
