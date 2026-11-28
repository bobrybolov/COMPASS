"""Exact scenario histograms from the parent snapshot's committed scene measurements."""
from collections import defaultdict
import gzip
import json
from pathlib import Path

import numpy as np

from .analysis_contracts import file_hash, inside, require, verify_sealed
from .analysis_dataset_collect import _cdf_indices
from .analysis_dataset_math import DEPTHS, FILTERS, close, distribution, number
from .analysis_dataset_units import HIST_BINS, pack_hist, unpack_hist

PARTS=('WHOLE','MASK','COMPLEMENT')


def cache_path(parent,snapshot):
    measure=snapshot.get('measurement_id')
    if not measure:return None
    path=Path(parent).parent.parent/'.measurements'/measure
    return path if path.is_dir() else None


def _candidate(unit,domain,r):
    d=unit['domains'].get(domain)
    require(d and d.get('domain_id')==r['domain_id'] and unit['family']==r['family'],
            'SCENARIO_RAW_CACHE','Опора или семейство RAW расходятся с отчётом.')
    hist=d['raw_whole']['hist']
    if hist is None:return None,None
    candidates=[d['filters'][f] for f in FILTERS if f in d['filters'] and
                set(d['filters'][f]['source_ids'])==set(r['source_ids'])]
    mask=next((c['raw_mask']['hist'] for c in candidates if c['raw_mask']['hist'] is not None),None)
    return hist,mask


def _check(hist,v,j):
    require(number(v) and number(j),'SCENARIO_RAW_CACHE','Нужны закреплённые объём и интеграл RAW.')
    close(float(hist.sum()),v,'Масса гистограммы не совпала с физическим RAW-объёмом.')
    close(float(hist@np.arange(HIST_BINS)),j,'Интеграл гистограммы не совпал с закреплённым RAW.')


def measure(cache,snapshot,memberships,boundary):
    requested=defaultdict(list);result={}
    for mid,supports in memberships.items():
        for r in supports.values():
            if not r['family'] or not number(r['Jw']):continue
            axis=(mid,r['domain'],r['target'],r['family'],r['analysis_group'],r['variant'])
            requested[r['unit_key']].append((axis,r))
            result.setdefault(axis,{p:dict(expected=[],numeric=[],hist=None) for p in PARTS})
            for stats in result[axis].values():stats['expected'].append(r['unit_key'])
    for proof in snapshot['unit_commits']:
        boundary()
        units=proof['binding']['commits'].keys() & requested.keys()
        if not units:continue
        verify_sealed(proof)
        path=inside(cache,proof['file'])
        if not path.is_file():continue
        require(proof['binding']['measurement_id']==snapshot['measurement_id'] and
                path.stat().st_size==proof['bytes'] and file_hash(path)==proof['sha256'],
                'SCENARIO_RAW_CACHE','Изменилась контрольная точка исходного Analysis.')
        with gzip.open(path,'rt') as stream:value=json.load(stream)
        require(value['scene_id']==proof['scene_id'] and units<={u['unit_key'] for u in value['units']},
                'SCENARIO_RAW_CACHE','Контрольная точка относится к другой сцене или набору каналов.')
        for u in value['units']:
            decoded={}
            for axis,r in requested.get(u['unit_key'],()):
                whole,mask=_candidate(u,r['domain'],r)
                if whole is None:continue
                def decode(encoded,part):
                    key=(r['domain'],part,encoded)
                    if key not in decoded:decoded[key]=unpack_hist(encoded)
                    return decoded[key]
                w=decode(whole,'WHOLE')
                _check(w,r['V_RAW'],r['Jw'])
                parts={'WHOLE':w}
                if mask is not None:
                    m=decode(mask,'MASK')
                    _check(m,r['Vm_RAW'],r['Jm'])
                    c=w-m
                    require(float(np.min(c))>=-1e-8,'SCENARIO_RAW_CACHE','Маска превышает RAW-опору.')
                    c=np.maximum(c,0.)
                    _check(c,r['Vc_RAW'],r['Jc'])
                    parts.update(MASK=m,COMPLEMENT=c)
                for name,values in parts.items():
                    rec=result[axis][name]
                    rec['numeric'].append((r['unit_key'],proof['id']))
                    if rec['hist'] is None:rec['hist']=values.copy()
                    else:rec['hist']+=values
    for (mid,domain,target,family,group,variant),parts in result.items():
        for part,v in parts.items():
            h=v['hist'];n=len(v['numeric']);expected=len(v['expected'])
            state=('NOT_COMPUTED' if h is None else 'PARTIAL' if n<expected else
                   'VALID_EMPTY' if not np.any(h) else 'OBSERVED')
            axes=dict(membership_id=mid,domain=domain,target=target,family=family,analysis_group=group,variant=variant,
                      depth=DEPTHS[0],part=part,scope='OBSERVED_VOXEL_DISTRIBUTION',state=state,
                      reason='EXACT_HISTOGRAM_REQUIRES_NATIVE_PASS' if n<expected else None)
            hist=dict(axes,coverage=dict(expected=expected,numeric=n),expected_units=v['expected'],
                      source_receipts=v['numeric'],encoding='BASE64_ZLIB_FLOAT64_VOLUME',
                      hist=pack_hist(h) if h is not None else None,
                      **(distribution(h) if h is not None else {}))
            cdf=[]
            if h is not None and np.any(h):
                levels=np.flatnonzero(h);c=np.cumsum(h[levels])
                cdf=[dict(axes,level=int(levels[i]),cdf=float(c[i]/c[-1]),numerator=float(c[i]),denominator=float(c[-1]))
                     for i in _cdf_indices(c)]
            yield hist,cdf
