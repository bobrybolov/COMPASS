"""Complete the same saved-logit sensitivity on newly computed masks as cohorts close."""
from study_inputs import study_value
import csv
import gzip
import json
import math
import sys
import time
from collections import Counter,defaultdict
from pathlib import Path
from czi_route.core import atomic_json,file_hash
from biology_tables import field_records,save
from extra_gpu import boundary
from intake import checked,read


def main(run):
    root=run/'margin-followup';root.mkdir(exist_ok=True)
    while True:
        boundary(run)
        entries=[(p,read(p)) for p in sorted((run/'receipts').glob('tables-*.json'))]
        for stamp,cohort in entries:
            if cohort.get('state')!='COMPLETE':continue
            branch,n=cohort['branch'],cohort['fields'];tag=branch+'-'+str(n)
            if tag==study_value('margin_followup.l24c20'):continue
            out=root/tag;out.mkdir(exist_ok=True)
            if (out/'receipt.json').exists():continue
            dset=Path(cohort['evidence']['domains']['path'])
            checked(dset,cohort['evidence']['domains']['sha256'])
            counts=Counter();diff=defaultdict(Counter);sources={}
            original=run/'margin-sensitivity'
            if branch=='LOCAL':
                signed=read(original/'receipt.json')
                with checked(original/'margin-coverage.csv',signed['files']['margin-coverage.csv']).open() as f:
                    for x in csv.DictReader(f):
                        counts[x['animal'],x['target'],x['zone'],x['archived'],x['direct'],x['origin']]+=int(x['N'])
                with checked(original/'animal-domains.csv',signed['files']['animal-domains.csv']).open() as f:
                    for x in csv.DictReader(f):
                        key=tuple(x[k] for k in KEYS)
                        if x['delta_N']:
                            diff[key]['N']+=int(x['delta_N'])
                            diff[key]['V']+=float(x['direct_V_um3'])-float(x['archived_V_um3'])
                sources['registered_margin_revision']=file_hash(original/'receipt.json')
            dirs=[] if branch=='LOCAL' else [run/'common/biology']
            if n>study_value('margin_followup.l44c17'):dirs.append(run/'extra-biology'/branch)
            num=0
            for folder in dirs:
                for f in sorted(folder.glob('*/*.json.gz')):
                    boundary(run)
                    stamp_field=read(f.with_suffix('.receipt.json'))
                    d=json.loads(gzip.decompress(checked(f,stamp_field['sha256']).read_bytes()))
                    sources[d['animal']+'/'+d['scene']]=stamp_field['sha256'];num+=1
                    changed=False
                    for t,c in d['channels'].items():
                        for obj in c['objects']:
                            q=obj['logit_evidence'];value=q['logit_minus_threshold_median'];old=obj['rules']['LOW_MARGIN']
                            ok=obj['complete'] and bool(q.get('diagnostics_id')) and value is not None and math.isfinite(value)
                            new='TRUE' if ok and value<0 else 'FALSE' if ok else 'UNKNOWN'
                            if old!='UNKNOWN' and old!=new:raise ValueError('Conflicting known margin in new field')
                            changed |= (new=='TRUE')!=(old=='TRUE')
                            zone='inner' if obj['inner'] else 'edge' if obj['core'] else 'outside'
                            counts[d['animal'],t,zone,old,new,'PER_ID_LOGIT_STATISTICS' if ok else 'NO_COMPLETE_BOUND_DIAGNOSTICS']+=1
                            obj['_direct']=new
                    if not changed:continue
                    def selected_rows():
                        return {tuple(v[k] for k in KEYS):v for v in field_records(d) if v['min_z']==3 and v['qc'] in ('UNION_4','LOW_MARGIN') and v['domain'] in ('GEOMETRIC','DONOR_MASK','DONOR_FRAME')}
                    previous=selected_rows()
                    for c in d['channels'].values():
                        for obj in c['objects']:obj['rules']['LOW_MARGIN']=obj['_direct']
                    updated=selected_rows()
                    assert previous.keys()==updated.keys()
                    for key,v in updated.items():
                        b=previous[key]
                        if b['N'] is not None:
                            diff[key]['N']+=v['N']-b['N']
                            diff[key]['V']+=v['V_um3']-b['V_um3']
            assert num+(study_value('margin_followup.l76c24') if branch=='LOCAL' else 0)==n
            rows=[]
            dom=read(dset)
            with checked(dset.parent/'animal-domains.csv',dom['files']['animal-domains.csv']).open() as f:
                for row in csv.DictReader(f):
                    if row['min_z']!='3' or row['qc'] not in ('LOW_MARGIN','UNION_4') or row['domain'] not in ('GEOMETRIC','DONOR_MASK','DONOR_FRAME'):continue
                    key=tuple(row[k] for k in KEYS);delta=diff[key]
                    den=float(row['V_um3'])+delta['V'] if row['V_um3'] else None
                    number=int(row['N'])+int(delta['N']) if row['N'] else None
                    rows.append(dict(row,archived_N=row['N'],archived_density_mm3=row['density_mm3'],direct_N=number,direct_V_um3=den,
                                     direct_density_mm3=number*1e9/den if den else None,delta_N=int(delta['N']) if number is not None else None))
            save(out/'animal-domains.csv',rows)
            save(out/'margin-coverage.csv',[dict(zip(('animal','target','zone','archived','direct','origin'),where),N=v) for where,v in sorted(counts.items())])
            atomic_json(out/'receipt.json',dict(branch=branch,fields=n,source_receipt=file_hash(stamp),operators=[file_hash(Path(__file__))],
                field_inputs=sources,files={k:file_hash(out/k) for k in ('animal-domains.csv','margin-coverage.csv')}))
        if (run/'receipts/biological-tables-complete.json').exists():
            extra=read(run/'receipts/extra-gpu-complete.json')
            expected={study_value('margin_followup.l93c22'),'BASE-'+str(study_value('margin_followup.l93c45')+extra['scenes']),'LOCAL-'+str(study_value('margin_followup.l93c79')+extra['scenes'])}-{study_value('margin_followup.l93c102')}
            if all((root/t/'receipt.json').exists() for t in expected):
                atomic_json(root/'complete.json',dict(state='COMPLETE',cohorts=sorted(expected),original=file_hash(run/'margin-sensitivity/receipt.json')));return
        time.sleep(45)

KEYS=('animal','channel','domain','donor','zone','qc','donor_qc')
if __name__=='__main__':main(Path(sys.argv[1]))
