"""Individual field densities on matching acquisition settings, retaining physical denominators."""
import csv
import gzip
import json
from collections import defaultdict
from pathlib import Path

from window_publish import WEEKS,checksum,read,table


def main(domains,modes,out):
    manifest=read(domains/'receipt.json')
    path=domains/'field-domains.csv.gz'
    mode_source=read(modes.parent/'receipt.json')
    if checksum(path)!=manifest['files'][path.name] or checksum(modes)!=mode_source['artifacts'][modes.name]:
        raise ValueError('Domain table or acquisition settings changed')
    with modes.open() as f:
        settings={(v['animal'],v['scene'],v['channel']):v['mode'] for v in csv.DictReader(f)}
    grouped=defaultdict(list)
    with gzip.open(path,'rt') as f:
        for line in csv.DictReader(f):
            domain=line['domain']
            if line['min_z']!='3' or line['qc']!='UNION_4' or domain not in ('GEOMETRIC','DONOR_MASK'):continue
            if line['donor_qc']!=('UNION_4' if domain=='DONOR_MASK' else 'ALL_IDS'):continue
            animal,field,ch,donor=(line[k] for k in ('animal','scene','channel','donor'))
            modeset=(settings[animal,field,ch],)+( (settings[animal,field,donor],) if donor else () )
            grouped[animal,ch,domain,line['zone']].append((modeset,line))
    output=[];members=[];weeks=list(WEEKS)
    for tag,pair in [('1_4',weeks[:2]),('6_8',weeks[2:]),('1_4_6_8',weeks)]:
        for ch,domain in [('TH','GEOMETRIC'),('NeuN','GEOMETRIC'),('DAPI','GEOMETRIC'),('TH','DONOR_MASK'),('NeuN','DONOR_MASK')]:
            for zone in ('inner','edge','whole'):
                groups={a:grouped[a,ch,domain,zone] for a in pair}
                shared=set.intersection(*[{m for m,_ in rows} for rows in groups.values()])
                for animal,base in groups.items():
                    for frame,selected in [('ALL_FIELDS',base),('SHARED_MODE_SUBSET',[(m,r) for m,r in base if m in shared])]:
                        if frame=='SHARED_MODE_SUBSET' and zone=='whole':
                            members.extend(dict(comparison=tag,animal=animal,channel=ch,domain=domain,scene=r['scene'],czi=r['czi'],
                                             target_mode=m[0],donor_mode=m[1] if len(m)>1 else '') for m,r in selected)
                        census=[r for m,r in selected if r['N']!='' and r['V_um3']!='']
                        n=sum(int(r['N']) for r in census)
                        v=sum(float(r['V_um3']) for r in census)
                        output.append(dict(comparison=tag,week=WEEKS[animal],animal=animal,channel=ch,domain=domain,zone=zone,frame=frame,
                            common_settings=len(shared),included_fields=len(selected),total_fields=len(base),observed_fields=len(census),
                            unique_CZI=len({r['czi'] for r in census}),N=n if census else None,V_um3=v if census else None,
                            density_mm3=n*1e9/v if v>0 else None,
                            reason='' if v>0 else 'NO_SHARED_RECORDED_SETTINGS' if not selected else 'ZERO_OBSERVED_VOLUME' if census else 'MISSING_SUPPORT'))
    assert all(r['included_fields']==0 for r in output if r['common_settings']==0 and r['frame']=='SHARED_MODE_SUBSET')
    out.mkdir(exist_ok=True,parents=True)
    table(out/'densities.csv',output)
    table(out/'fields.csv',members)
    receipt=dict(fields=manifest['fields'],domain_family='strict UNION_4 at minimum 3 real planes',
                 rule='Geometric domains match target setting. Donor-mask domains match target AND donor acquisition settings jointly.',
                 purpose='Descriptive scope sensitivity; pooled numerator divided by pooled physical volume within each mouse.',
                 domain_sha256=checksum(path),modes_sha256=checksum(modes),files={n:checksum(out/n) for n in ('densities.csv','fields.csv')})
    (out/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print('Compared matching settings in both age pairs and all four mice',len(output),'rows')


if __name__=='__main__':
    import sys
    main(*map(Path,sys.argv[1:]))
