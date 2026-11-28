"""Recount actual paired z assemblies and profile transitions from the registered SRC-017 archive."""
from study_inputs import study_value
import argparse
import csv
import gzip
import hashlib
import io
import json
from collections import Counter
from pathlib import Path
import zipfile

import numpy as np
from czi_route.transfer_metrics import matching

SOURCE_SHA = study_value('stitch_transitions.l15c13')
PRIMARY = {'647_soma':'MORPHOLOGY', 'DAPI_nucleus':'RELATIVE_RAW_RANKS'}


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def write_csv(path,rows):
    with path.open('w',newline='',encoding='utf8') as f:
        writer=csv.DictWriter(f,fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


def compare_masks(a,b):
    if not np.array_equal(a>0,b>0):
        raise ValueError('Foreground changed with z assembly')
    ids, inv=np.unique(a,return_inverse=True)
    jds, jnv=np.unique(b,return_inverse=True)
    assert ids[0]==jds[0]==0
    table=np.bincount(inv.ravel()*len(jds)+jnv.ravel(),minlength=len(ids)*len(jds)).reshape(len(ids),len(jds))
    v,w=table.sum(1)[1:,None],table.sum(0)[None,1:]
    shared=table[1:,1:]
    iou=shared/(v+w-shared)
    support=shared>=.20*np.minimum(v,w)
    paired=matching(iou,.5)
    by_id={int(ids[i+1]):(int(jds[j+1]),float(iou[i,j])) for i,j in paired}
    identical=sum(iou[i,j]==1 and support[i].sum()==1 and support[:,j].sum()==1 for i,j in paired)
    return dict(n_all_masks_before=len(ids)-1,n_all_masks_after=len(jds)-1,matched_any=len(paired),
                n_split_overlaps=int((support.sum(1)>1).sum()),n_merge_overlaps=int((support.sum(0)>1).sum()),
                identical_one_to_one=int(identical)),by_id


def main(inputs,out):
    archive=inputs/'COMPASS-SNc-followup-20261124.zip'
    if sha(archive)!=SOURCE_SHA:
        raise ValueError('Source differs from SRC-017')
    out.mkdir(parents=True,exist_ok=True)
    fields=[];traces=[];example=None
    with zipfile.ZipFile(archive) as z:
        table=list(csv.DictReader(io.TextIOWrapper(z.open('Profile-transitions-fields.csv'),encoding='utf-8-sig')))
        rows=[v for v in table if v['stage']=='CHECK' and v['from_arm']=='W/FT/G0' and v['to_arm']=='W/FT/G1'
              and v['basis']==PRIMARY[v['target']]]
        assert len(rows)==study_value('stitch_transitions.l59c26')
        objects=[json.loads(line) for line in gzip.decompress(z.read('Profile-transitions-masks.jsonl.gz')).splitlines()]
        for row in sorted(rows,key=lambda r:(r['case'],r['target'])):
            case,target=row['case'],row['target']
            audit=json.loads(z.read('model-rows/CHECK/'+case+'-'+target+'.json'))
            model='W-'+case.split('-')[0]
            path=inputs/'paired-assembly/CHECK'/case/target/(model+'.json')
            assert sha(path)==audit['input_sha'][model]
            meta=json.loads(path.read_bytes())
            assert meta['sha']==sha(path.with_suffix('.npz')) and audit['source_sha']==meta['metadata']['source_sha256']
            ix=[meta['context'].index(zz) for zz in meta['core']]
            with np.load(path.with_suffix('.npz'),allow_pickle=False) as data:
                first=data['G0'][ix];second=data['G1'][ix]
            metrics,pairs=compare_masks(first,second)
            assert all(int(row[k])==v for k,v in metrics.items() if k!='identical_one_to_one')
            subset=[v for v in objects if v['stage']=='CHECK' and v['case']==case and v['target']==target and v['basis']==row['basis']
                    and v['from_arm']==row['from_arm'] and v['to_arm']==row['to_arm']]
            counts=Counter(v['transition'] for v in subset)
            for v in subset:
                if v['geometry']=='IOU_MATCHED':
                    other,iou=pairs[v['ID_before']]
                    assert v['ID_after']==other and abs(v['IoU']-iou)<1e-12
                if v['transition'] in ('SAME_PROFILE','SWITCHED_PROFILE'):
                    assert v['component_before'] is not None and v['component_after'] is not None
                    assert (v['component_before']==v['component_after'])==(v['transition']=='SAME_PROFILE')
            assert all(int(row[k] or 0)==v for k,v in counts.items())
            exact=row['exact_mode']=='True'
            fields.append(dict(case=case,animal=row['animal'],target=target,basis=row['basis'],exact_mode=exact,source_sha256=audit['source_sha'],
                weights_sha256=meta['metadata']['weights_sha256'],xy_sha256=meta['metadata']['labels_sha256'],mask_pair_sha256=meta['sha'],
                core_z=json.dumps(meta['core']),**metrics,retained_before=row['n_from_retained'],retained_after=row['n_to_retained'],
                same_profile=counts['SAME_PROFILE'] if exact else None,switched_profile=counts['SWITCHED_PROFILE'] if exact else None,
                assigned_comparable=counts['SAME_PROFILE']+counts['SWITCHED_PROFILE'] if exact else None,
                profile_status='OBSERVED' if exact else 'PROFILE_MODE_NOT_REPRESENTED'))
            for v in subset:
                traces.append({k:v[k] for k in ('case','target','basis','ID_before','ID_after','IoU','geometry','transition','component_before','component_after',
                    'retained_before','retained_after','significant_neighbours_before','significant_neighbours_after')})
            if example is None and exact and target=='647_soma':
                example=dict(case=case,target=target,selection='FIRST_LEXICAL_CHECK_WITH_EXACT_MODE_FOR_NEUN',source_file=audit['source_file'])
                np.savez_compressed(out/'example.npz',G0=first,G1=second,source_z=np.array(meta['core']),spacing_zyx_um=audit['grid']['spacing_zyx_um'])
    assert len({(x['case'],x['target']) for x in fields})==study_value('stitch_transitions.l98c59') and example
    write_csv(out/'fields.csv',fields);write_csv(out/'object-transitions.csv',traces)
    files={k:sha(out/k) for k in ('fields.csv','object-transitions.csv','example.npz')}
    (out/'receipt.json').write_text(json.dumps(dict(source='SRC-017',source_sha256=SOURCE_SHA,files=files,case_targets=16,
        fields=study_value('stitch_transitions.l102c15'),stages=['CHECK'],model_input='W',weights='LOCAL_FOR_RECIPIENT',gt_used_for_link_selection=False,example=example),
        ensure_ascii=False,indent=2)+'\n')
    print('Reproduced',len(fields),'paired assemblies and',len(traces),'profile transitions',example)


if __name__=='__main__':
    import sys
    main(Path(sys.argv[1]),Path(sys.argv[2]))
