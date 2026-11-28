"""Assess the numerical effect of observed foreground margins beside the original P16 analysis."""
from study_inputs import study_value
import csv
import gzip
import json
import math
import sys
from collections import Counter,defaultdict
from pathlib import Path

from czi_route.core import atomic_json,file_hash
from biology_tables import field_records,save
from intake import read,checked
from extra_gpu import boundary


def main(run):
    out=run/'margin-sensitivity';out.mkdir(exist_ok=True)
    freq=Counter();records=[];totals=defaultdict(Counter)
    input8=run/'margin-evidence/eight-week'
    early=read(run/'margin-evidence/fields-complete.json');assert early['channel_volumes']==study_value('margin_sensitivity.l20c92')
    caught8=read(input8/'receipt.json')
    old8=json.loads(gzip.decompress(checked(input8/'objects.json.gz',caught8['sha256']).read_bytes()))
    data=run/'article-tables';meta=read(data/'receipt.json')
    keys=('animal','scene','channel','domain','donor','zone','min_z','qc','donor_qc')
    baseline_file=checked(data/'field-domains.csv.gz',meta['files']['field-domains.csv.gz'])
    def selected(v):
        return str(v['min_z'])=='3' and v['qc'] in ('LOW_MARGIN','UNION_4') and v['domain'] in ('GEOMETRIC','DONOR_MASK','DONOR_FRAME')
    with gzip.open(baseline_file,'rt') as f:
        before={tuple(str(row[k]) for k in keys):row for row in csv.DictReader(f) if selected(row)}
    nfields=0
    pins={}
    for field in sorted((run/'biology').glob('*/*.json.gz')):
        boundary(run)
        known=read(field.with_suffix('.receipt.json'));d=json.loads(gzip.decompress(checked(field,known['sha256']).read_bytes()))
        a=d['animal'];s=d['scene'];m=None
        if a!=study_value('margin_sensitivity.l36c14'):
            p=run/'margin-evidence/fields'/a/(s+'.json')
            e=read(p.with_suffix('.receipt.json'));m=read(checked(p,e['sha256']))
            assert m['source']==e['source']==known['sha256']
            pins[a+'/'+s]=e['sha256']
        for t,ch in d['channels'].items():
            if m is not None:
                c=m['channels'][t]
                assert (c['labels_sha256'],c['weights_sha256'],c['unit'])==(ch['labels'],ch['weights'],ch['unit'])
            for o in ch['objects']:
                if m is not None:
                    v=c['objects'][str(o['id'])];assert o['key']==v['key'] and o['complete']==v['observed_complete'] and o['rules']['LOW_MARGIN']==v['canonical_archived']
                    val=v['value'];origin=c['origin']
                else:
                    v=old8[o['key']];assert (o['id'],o['complete'],t,ch['unit'],s)==(v['id'],v['complete'],v['target'],v['unit'],v['scene'])
                    val=v['value'];origin=v['origin'] or 'MISSING'
                old=o['rules']['LOW_MARGIN'];new='UNKNOWN' if val is None else 'TRUE' if val<0 else 'FALSE'
                if old!='UNKNOWN' and old!=new:raise ValueError('Independent margin disagrees with known canonical flag')
                zgroup='inner' if o['inner'] else 'edge' if o['core'] else 'outside'
                freq[a,t,zgroup,old,new,origin]+=1
                records.append(dict(animal=a,scene=s,target=t,key=o['key'],mask_id=o['id'],zone=zgroup,complete=o['complete'],origin=origin,
                                    archived_LOW_MARGIN=old,logit_minus_threshold_median=val,direct_LOW_MARGIN=new))
                o['rules']['LOW_MARGIN']=new
        for v in field_records(d):
            if not selected(v):continue
            key=tuple(str(v[k]) for k in keys);b=before.pop(key)
            # The two estimands have identical geometry. A mask-domain volume may change through donor exclusion.
            if v['domain']!='DONOR_MASK':
                assert math.isclose(float(b['V_um3']),v['V_um3'],rel_tol=1e-10,abs_tol=1e-6)
            y=totals[tuple(v[k] for k in ('animal','channel','domain','donor','zone','qc','donor_qc'))]
            y['fields']+=1
            for name,source in [('archived',b),('direct',v)]:
                if source['N'] in ('',None):continue
                y[name+'_observed']+=1;y[name+'_N']+=int(source['N']);y[name+'_V_um3']+=float(source['V_um3'])
        nfields+=1
    assert not before and nfields==study_value('margin_sensitivity.l71c35') and len(pins)==study_value('margin_sensitivity.l71c54')
    summary=[]
    for k,v in sorted(totals.items()):
        row=dict(zip(('animal','channel','domain','donor','zone','qc','donor_qc'),k),fields=v['fields'])
        for name in ('archived','direct'):
            n=v[name+'_N'];vol=v[name+'_V_um3'];num=v[name+'_observed']
            row.update({name+'_fields':num,name+'_N':n if num else None,name+'_V_um3':vol if num else None,
                name+'_density_mm3':n*1e9/vol if vol else None})
        row['delta_N']=row['direct_N']-row['archived_N'] if None not in (row['direct_N'],row['archived_N']) else None
        pair=[row[n+'_density_mm3'] for n in ('archived','direct')]
        row['delta_density_mm3']=pair[1]-pair[0] if None not in pair else None
        summary.append(row)
    save(out/'animal-domains.csv',summary)
    save(out/'margin-coverage.csv',[dict(zip(('animal','target','zone','archived','direct','origin'),where),N=count) for where,count in sorted(freq.items())])
    with gzip.open(out/'objects.csv.gz','wt',newline='') as f:
        w=csv.DictWriter(f,fieldnames=records[0]);w.writeheader();w.writerows(records)
    atomic_json(out/'receipt.json',dict(state='COMPLETE',registered_fields=nfields,subjects=4,original_analysis=meta['fields'],
        input_domains=file_hash(baseline_file),original_field_margins=pins,archived_eight_week=caught8['sha256'],
        canonical_p16_train_readback=file_hash(run/'margin-evidence/trained.json'),operator=file_hash(Path(__file__)),files={
            n:file_hash(out/n) for n in ('animal-domains.csv','margin-coverage.csv','objects.csv.gz')},
        definition='DIRECT_BOUND_MARGIN_LT_ZERO, among complete objects. Input and target or donor objects retain original IDs and all other QC flags. Separate sensitivity; original P16 and historical pair remain identifiable.'))
    print('MARGIN_SENSITIVITY',nfields,len(records),len(summary),flush=True)


if __name__=='__main__':main(Path(sys.argv[1]))
