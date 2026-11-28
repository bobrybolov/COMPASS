"""Subdivide the same field estimands by source file and recorded mode."""
import csv,gzip,json
from pathlib import Path
from collections import Counter,defaultdict
import numpy as np
from window_publish import table,read,checksum,MARK,WEEKS
def main(tables,windows,out):
    out.mkdir(exist_ok=True,parents=True)
    with (windows/'modes.csv').open() as f:mode={(v['animal'],v['scene'],v['channel']):v['mode'] for v in csv.DictReader(f)}
    agg=defaultdict(Counter)
    source=tables/'field-domains.csv.gz';rc=read(tables/'receipt.json');assert checksum(source)==rc['files'][source.name]
    with gzip.open(source,'rt') as f:
        for r in csv.DictReader(f):
            if r['min_z']!='3' or r['qc'] not in ('ALL_IDS','UNION_4'):continue
            ch=r['channel'];a=r['animal'];m=mode[a,r['scene'],ch]
            for group,label in [('CZI',r['czi']),('MODE',m)]:
                key=tuple(r[k] for k in ('animal','channel','domain','donor','zone','qc','donor_qc'))+(group,label)
                v=agg[key];v['expected']+=1
                if r['N']!='':
                    v['observed']+=1
                    for k in ['N','V_um3','N40','V40_um3']:v[k]+=float(r[k])
    rows=[]
    for k,v in sorted(agg.items()):
        cov=v['observed'];vol=v['V_um3']
        rows.append(dict(zip(('animal','channel','domain','donor','zone','qc','donor_qc','group','member'),k),
            fields_observed=cov,fields_expected=v['expected'],N=int(v['N']) if cov else None,V_um3=vol if cov else None,
            density_mm3=v['N']*1e9/vol if cov and vol else None,N40=v['N40'] if cov else None,V40_um3=v['V40_um3'] if cov else None))
    table(out/'strata.csv',rows)
    photo=defaultdict(Counter)
    for r in csv.DictReader((tables/'raw-fields.csv').open()):
        v=photo[r['animal'],r['channel'],mode[r['animal'],r['scene'],r['channel']],r['qc']]
        if all(r[x]!='' for x in ['V_window_um3','J_window']):
            v['window_fields']+=1;v['window_V']+=float(r['V_window_um3']);v['window_J']+=float(r['J_window'])
        if all(r[x]!='' for x in ['V_masks_um3','J_masks']):
            v['mask_fields']+=1;v['mask_V']+=float(r['V_masks_um3']);v['mask_J']+=float(r['J_masks'])
        if all(r[x]!='' for x in ['V_window_um3','J_masks']):
            v['both_fields']+=1;v['window_for_mask']+=float(r['V_window_um3']);v['mask_for_window']+=float(r['J_masks'])
    table(out/'native-ADU-modes.csv',[dict(animal=k[0],channel=k[1],mode=k[2],qc=k[3],window_fields=v['window_fields'],mask_fields=v['mask_fields'],
        paired_fields=v['both_fields'],window_ADU=v['window_J']/v['window_V'] if v['window_V'] else None,
        mask_ADU=v['mask_J']/v['mask_V'] if v['mask_V'] else None,
        mask_contribution_ADU=v['mask_for_window']/v['window_for_mask'] if v['window_for_mask'] else None)
        for k,v in sorted(photo.items())])
    (out/'receipt.json').write_text(json.dumps(dict(coverage=rc['fields'],branch=rc.get('model_branch','LOCAL'),field_domain_sha256=checksum(source),
        modes_sha256=checksum(windows/'modes.csv'),files={k:checksum(out/k) for k in ('strata.csv','native-ADU-modes.csv')}),indent=2)+'\n')
if __name__=='__main__':
    import sys;main(*map(Path,sys.argv[1:]))
