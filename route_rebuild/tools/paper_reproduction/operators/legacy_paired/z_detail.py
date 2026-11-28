"""Check actual axial loss and native intensity on full and cropped predicted masks."""
from collections import defaultdict
from math import prod
from pathlib import Path
import csv,json
import numpy as np
from scipy import ndimage
from czi_route.core import atomic_json,file_hash,TARGETS
from check_measurements import ids_counts,measurement,q

ROOT=Path(__file__).resolve().parent
def read(p):
    return json.loads(p.read_bytes())

def main():
    cat=read(ROOT/'CHECK_INPUTS.json')
    groups=defaultdict(list)
    for case in cat['fields']:
        raw=ROOT/'check-native'/(case['id']+'.npz')
        assert file_hash(raw)==case['raw_sha']
        own=case['id'][:2]
        with np.load(raw,allow_pickle=False) as intensities:
            for target in TARGETS:
                asmb=ROOT/'assembled/W'/target/own/case['id']
                score=ROOT/'check-scores'/case['id']/target/('W-'+own+'.json')
                if not score.exists():
                    continue
                win=read(score)['scores'].get('Z9_vs_Z18')
                if not win:
                    continue
                p=asmb/'volumes.npz'
                m=read(asmb/'assembly.json')
                assert m['archive_sha']==file_hash(p)
                full_z=m['certificates']['Z18']['z'];z=case['core_z']
                indices=[full_z.index(k) for k in z]
                with np.load(p,allow_pickle=False) as v:
                    lab=v['Z18']; short=v['Z9']
                native=intensities[target]
                assert native.shape==lab.shape and lab[indices].shape==short.shape
                full_grid=ids_counts(lab)
                full=np.bincount(full_grid[1].ravel(),weights=native.ravel(),minlength=len(full_grid[0]))
                total_vox=full_grid[2]
                core=lab[indices];native= native[indices]
                core_i,core_shape,vc=ids_counts(core)
                core_raw=np.bincount(core_shape.ravel(),weights=native.ravel(),minlength=len(core_i))
                s_i,s_grid,vs=ids_counts(short)
                s_raw=np.bincount(s_grid.ravel(),weights=native.ravel(),minlength=len(s_i))
                row_ix=np.searchsorted(full_grid[0],core_i)
                assert np.array_equal(full_grid[0][row_ix],core_i)
                assert (vc[1:]<=total_vox[row_ix[1:]]).all()
                assert np.array_equal(short>0,core>0)
                voxel=prod(case['spacing'])
                for row in win['objects']:
                    i=int(np.searchsorted(core_i,row['broad_id']))
                    j=int(row_ix[i]);assert core_i[i]==row['broad_id']
                    fraction=float(vc[i]/total_vox[j])
                    projected=core_raw[i]/vc[i]
                    broad=full[j]/total_vox[j]
                    matched=row['short_id'] is not None
                    short_ad=None
                    if matched:
                        k=int(np.searchsorted(s_i,row['short_id']));assert s_i[k]==row['short_id']
                        short_ad=float(s_raw[k]/vs[k])
                    lost=bool(row['z0']<z[0] or row['z1']>z[-1])
                    assert bool(fraction<1.)==lost
                    groups[case['animal'],target].append(dict(case=case['id'],target=target,animal=case['animal'],
                        broad_complete=row['wide_complete'],anchor_in_window=row['anchor_in_9'],
                        broad_ID=row['broad_id'],short_ID=row['short_id'],extent_Z_um=row['z_extent_um'],
                        core_contact=row['cuts_or_contacts_9_boundary'],beyond_core_Z=lost,
                        V18_um3=float(total_vox[j]*voxel),V9_intersection_um3=float(vc[i]*voxel),
                        fraction_V_retained=fraction,raw_18_ADU=float(broad),raw_9_intersection_ADU=float(projected),
                        delta_native_mean_ADU_window_only=float(projected-broad),
                        delta_native_mean_ADU_link_only=short_ad-float(projected) if matched else None,
                        short_match_IoU=row['matched_IoU']))
    out=[]
    for (a,t),rows in groups.items():
        primary=[r for r in rows if r['broad_complete'] and r['anchor_in_window']]
        size=[]
        if primary:
            cuts=np.quantile([r['V18_um3'] for r in primary],[.25,.5,.75])
            cuts=sorted(set(float(x) for x in cuts))
            for i in range(len(cuts)+1):
                group=[x for x in primary if np.searchsorted(cuts,x['V18_um3'],side='right')==i]
                size.append(dict(lower_um3=cuts[i-1] if i else None,upper_um3=cuts[i] if i<len(cuts) else None,
                                 N=len(group),extends=sum(x['beyond_core_Z'] for x in group),
                                 size_fraction=q(x['fraction_V_retained'] for x in group)))
        out.append(dict(animal=a,target=t,fields=len({x['case'] for x in rows}),N=len(primary),
            extends=sum(x['beyond_core_Z'] for x in primary),
            touches_without_loss=sum(x['core_contact'] and not x['beyond_core_Z'] for x in primary),
            lost_match=sum(x['short_ID'] is None for x in primary),
            total_physical_fraction=sum(x['V9_intersection_um3'] for x in primary)/sum(x['V18_um3'] for x in primary) if primary else None,
            median_retained_fraction=q(x['fraction_V_retained'] for x in primary),
            raw_window_ADU=q(x['delta_native_mean_ADU_window_only'] for x in primary),
            raw_linking_ADU=q(x['delta_native_mean_ADU_link_only'] for x in primary),
            by_volume_quartile=size,objects=rows))
    atomic_json(ROOT/'Z-detail.json',dict(summary=out,qualification='OBSERVED_PREDICTION_SENSITIVITY_ON_ACQUIRED_Z',
              wide_manual_GT=False))
    print('expanded axial check',sum(r['fields'] for r in out),flush=True)
if __name__=='__main__':
    main()
