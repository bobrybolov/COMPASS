"""Read the published COMPASS artifacts and freeze two reproducible counting populations."""
from study_inputs import study_value
from collections import Counter,defaultdict
from itertools import chain
from pathlib import Path
from math import fsum,isclose,prod,isfinite
import gzip
import json
import sys
import numpy as np

from czi_route.core import TARGETS,file_hash,atomic_json
from czi_route.analysis_object_risk import evidence
from czi_route.analysis_contracts import verify_sealed

ROOT=Path(__file__).resolve().parent
SRC=Path(study_value('legacy_paired/object_inputs.l16c9'))
REPORT=SRC/study_value('legacy_paired/object_inputs.l17c11')
SNAPSHOT=SRC/study_value('legacy_paired/object_inputs.l18c13')
P10=SRC/study_value('legacy_paired/object_inputs.l19c8')
NATIVE=SRC/'COMPASS-archival-comparison-20261123.pa4J6w'
D030=SRC/study_value('legacy_paired/object_inputs.l21c9')
STRICT=study_value('legacy_paired/object_inputs.l22c7')
BEFORE=study_value('legacy_paired/object_inputs.l23c7')
RULES=('GEOMETRY_FRAGMENTED','LOW_AXIAL_SUPPORT','LOW_CONTRAST','LOW_MARGIN')
CHANNELS={'488_soma':'TH','647_soma':'NeuN','DAPI_nucleus':'DAPI'}

def read(path):
    return json.loads(path.read_bytes())

def jsonl(path):
    with path.open() as stream:
        for line in stream:
            yield json.loads(line)

class Archive:
    def __init__(self,animal):
        self.root=SNAPSHOT/animal/'snapshot'
        self.snapshot=verify_sealed(read(self.root/'snapshot.json'),'compass.dataset-analysis-snapshot/1')
        self.commit=verify_sealed(read(self.root/'commit.json'),'compass.analysis-commit/1')
        assert file_hash(self.root/'snapshot.json')==self.commit['files']['snapshot.json']

    def table(self, table):
        for shard in self.snapshot['tables'][table]['shards']:
            path=self.root/'tables'/shard['file']
            assert shard['sha256']==self.commit['files']['tables/'+shard['file']]==file_hash(path)
            yield from jsonl(path)

def history():
    c=verify_sealed(read(D030/'commit.json'),'compass.analysis-commit/1')
    out={}
    for label,h in [('ALL_IDS',BEFORE),('UNION_4',STRICT)]:
        totals={}
        variant={}
        for kind in ('supports','objects','metrics'):
            rows=[]
            for f in sorted((D030/'tables').glob(h+'-scenario_'+kind+'-*.jsonl')):
                assert file_hash(f)==c['files']['tables/'+f.name]
                rows.extend(jsonl(f))
            variant[kind]=rows
        for t in TARGETS:
            fields=[r for r in variant['supports'] if r['target']==t and r['included']]
            assert len(fields)==study_value('legacy_paired/object_inputs.l62c32')
            objects=[r for r in variant['objects'] if r['target']==t and r['counted_before']]
            assert len({(r['scene_id'],r['id']) for r in objects})==len(objects)
            n=sum(r['N_P10'] for r in fields)
            assert n==sum(not r['removed'] for r in objects)
            v=fsum(r['V'] for r in fields)
            assert isclose(v,study_value('legacy_paired/object_inputs.l68c29'),abs_tol=1e-5)
            for metric,expected in [('N',n),('V',v)]:
                match=[r for r in variant['metrics'] if r['metric_id']==metric and r['target']==t
                       and r.get('family') in (None,'ALL')]
                if len(match)==1:
                    assert isclose(match[0]['value'],expected,rel_tol=1e-11)
            totals[t]=dict(N=n,V_um3=v,density_mm3=1e9*n/v)
        out[label]=dict(recipe_id=h,totals=totals)
    assert [out['UNION_4']['totals'][t]['N'] for t in TARGETS]==[study_value('legacy_paired/object_inputs.l76c65'),study_value('legacy_paired/object_inputs.l76c69'),study_value('legacy_paired/object_inputs.l76c74')]
    assert [out['ALL_IDS']['totals'][t]['N'] for t in TARGETS]==[study_value('legacy_paired/object_inputs.l77c65'),study_value('legacy_paired/object_inputs.l77c70'),study_value('legacy_paired/object_inputs.l77c75')]
    return dict(commit=c['id'],table=out)

def feature_values(o):
    c=o['context']
    fl=o['fluorescence']
    f=(fl.get('context') or {})
    b=fl.get('background') or {}
    net=(fl.get('net') or {}).get('context') or {}
    c_raw=f.get('median')
    contrast=(c_raw-b['median'])/(1.4826*b['MAD']) if c_raw is not None and b.get('MAD') and b.get('state')=='OBSERVED' else None
    spread=f['P90']-f['P10'] if f.get('P90') is not None and f.get('P10') is not None else None
    return dict(volume_um3=c['volume_um3'],axis_ratio_L1_L2=c['axis_ratio_L1_L2'],
        axis_ratio_L2_L3=c['axis_ratio_L2_L3'],bbox_extent=c['bbox_extent'],
        acquired_Z=len(c.get('occupied_source_z',[])),sphericity=o['surface'].get('sphericity'),
        q_net=net.get('q_net'),internal_spread=spread,background_contrast=contrast,
        raw_ADU=f.get('mean'),raw_valid_um3=f.get('V_um3'),background_ADU=b.get('median'),
        raw_digital_top=f.get('digital_endpoint_fraction'),obj_QC_contrast=(o.get('P16_evidence') or {}).get('contrast'))

def write_jsonl_gz(path,rows):
    tmp=path.with_suffix('.part')
    with gzip.open(tmp,'wt',encoding='utf-8',compresslevel=5) as f:
        for row in rows:
            f.write(json.dumps(row,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n')
    tmp.replace(path)

def build(animal,raw_records,check_scenes,check_locations):
    snapshot=Archive(animal)
    ans=read(P10/(animal+'-common-P10.json'))['summary']
    readback=read(REPORT/(animal+'-geometry.json'))
    assert readback['p10']==ans['input']['guard_profile']['id']
    scope=ans['input']['group']
    original=read(REPORT/(animal+'-results.json'))
    cases={(row['target'],row['mode_id']):row for row in original['clusters'] if row.get('mode_id')}
    canonical=readback['rosters']['ALL_EXPECTED']
    data={}
    for filename in readback['files']:
        v=read(REPORT/'measured'/animal/filename)
        assert v['fingerprint']==readback['fingerprint']
        k=v['scene_id']
        assert k not in data
        data[k]=v
    assert set(data)==set(canonical)==set(ans['fields'])
    sources={}
    for row in snapshot.table('SUPPORTS'):
        if (row['analysis_group'],row['domain'],row['filter'],row['depth'])!=(scope,'COMMON_CORE','ALL_IDS','OBSERVED_CORE'):
            continue
        s,t=row['scene_id'],row['target']
        assert (s,t) not in sources
        sources[s,t]=row
    assert set(sources)=={(s,t) for s in canonical for t in TARGETS}
    existing={(s,r['target'],r['profile']):r for s,y in data.items() for r in y['spatial']}
    fields={}
    for s,t in sorted(sources):
        fld=ans['fields'][s]
        group=fld['source_channels'][t]
        x=raw_records[animal,s,t]
        y=data[s]['parent']
        assert group['unit_key']==sources[s,t]['unit_key']
        assert np.isclose(y['V_um3'],x['volume'],rtol=1e-9)
        frame=y['shared_guard']['frame']
        v=y['shared_guard']['V_um3']
        lo,hi=frame['lower_xyz_um'],frame['upper_xyz_um']
        assert not frame['empty'] and isclose(v,prod(np.subtract(hi,lo)),rel_tol=2e-9)
        check=(s in check_scenes or (x['sha256'],x['axes']['S']) in check_locations)
        fields[s,t]=dict(animal=animal,scene=s,caption=fld['caption'],target=t,source_file=x['filename'],
            source_sha=x['sha256'],native_S=x['axes']['S'],mode=x['mode'],is_CHECK=check,
            frame=frame,volume_um3=v,CORE_um3=y['V_um3'],
            channel_frame_um3=existing[s,t,'ALL_IDS']['P10']['volume_um3'],
            recorded_p10_ids=existing[s,t,'ALL_IDS']['P10']['anchor_ids'],
            recorded_scalar_ids=existing[s,t,'STRICT_SCALARS']['P10']['anchor_ids'],
            native_rails=x['digital_top_fraction'],native_raw_mode=x['family'])
    objs=[]
    by_id={}
    seen=defaultdict(set)
    for o in snapshot.table('OBJECTS'):
        s,t=o['scene_id'],o['target']
        if o['analysis_group']!=scope or sources[s,t]['unit_key']!=o['source_unit_key']:
            continue
        if not (o['domains'].get('COMMON_CORE') or {}).get('V_um3'):
            continue
        row=fields[s,t]
        i=o['id']
        assert i not in seen[s,t]
        seen[s,t].add(i)
        point=o['context']['anchor_xyz_um']
        inside=bool(point and all(lo<=p<hi for p,lo,hi in zip(
            point,row['frame']['lower_xyz_um'],row['frame']['upper_xyz_um'],strict=True)))
        p10=i in row['recorded_p10_ids']
        elig=inside and p10
        if elig:
            assert o['observed_complete'] is True
        states={r['feature_id']:r['state'] for r in evidence(o) if r['feature_id'] in RULES}
        assert set(states)==set(RULES)
        selected=not any(val=='TRUE' for val in states.values())
        scl=i in row['recorded_scalar_ids']
        assert not scl or p10
        b=cases.get((t,row['mode']),{}).get('membership',{}).get(o['object_key'])
        item=dict(animal=animal,target=t,scene=s,source_file=row['source_file'],native_S=row['native_S'],
            mode=row['mode'],object_id=i,key=o['object_key'],P16=o['P16'],censored=o['censored'],
            is_CHECK=row['is_CHECK'],observed_complete=o['observed_complete'],native_source_sha=row['source_sha'],
            point=point,rule=states,P10_channel=p10,COMMON_P10=elig,UNION_4=elig and selected,
            STRICT_SCALARS=elig and scl,STRICT_SCALARS_CHANNEL=scl,archived_component=b,
            flags=o.get('flags',[]),values=feature_values(o),z=o['context']['occupied_source_z'])
        assert item['key'] not in by_id
        by_id[item['key']]=item
        objs.append(item)
    for k, s in sources.items():
        assert seen[k]==set(s['source_ids'])
        assert set(fields[k]['recorded_p10_ids'])<=seen[k]
    links=[]
    for t in ('NEUN_DAPI_LINKS','TH_IN_NEUN'):
        for link in snapshot.table(t):
            key=link.get('neun_object_key') or link.get('nucleus_object_key')
            if key in by_id:
                links.append(dict(table=t,**link))
    print(animal,'fields',len(canonical),'masks',len(objs),'links',len(links),flush=True)
    for t in TARGETS:
        p=[r for r in objs if r['target']==t]
        v=fsum(f['volume_um3'] for f in fields.values() if f['target']==t)
        print(CHANNELS[t], v,[(k,sum(r[k] for r in p)) for k in ('COMMON_P10','UNION_4','STRICT_SCALARS','STRICT_SCALARS_CHANNEL')],flush=True)
    return fields,objs,links,dict(analysis=snapshot.commit['id'],summary=ans['id'],p10=readback['p10'])

def main():
    hist=history()
    native={}
    for f in chain([NATIVE/'raw-fields.jsonl'],*(sorted(NATIVE.glob('raw-'+a+'-*.jsonl')) for a in (study_value('legacy_paired/object_inputs.l203c100'),study_value('legacy_paired/object_inputs.l203c111')))):
        for x in jsonl(f):
            key=(x['project'],x['scene'],x['target'])
            assert key not in native or native[key]==x
            native[key]=x
    manual=read(REPORT/'manual-CHECK.json')
    input_roster=read(ROOT/'W_CASES.json')
    raw_locations={v['source_sha256']:v for v in input_roster if v['animal']==study_value('legacy_paired/object_inputs.l210c78')}
    fields=[];objs=[];links=[];pins={}
    for animal in (study_value('legacy_paired/object_inputs.l212c19'),study_value('legacy_paired/object_inputs.l212c30')):
        check_scenes={x['scene_id'] for x in manual['animals'][animal]}
        source_hashes={x['measurements'][0]['source']['source_sha256'] for x in manual['animals'][animal]}
        # For the two archives the exact scene identifier matches directly. A file may contain multiple FOVs.
        assert len(check_scenes)==study_value('legacy_paired/object_inputs.l216c34') and len(source_hashes)<=study_value('legacy_paired/object_inputs.l216c60')
        valid={(native[animal,s,TARGETS[0]]['sha256'],native[animal,s,TARGETS[0]]['axes']['S']) for s in check_scenes}
        tables,objects,edges,pin=build(animal,native,check_scenes,valid)
        assert sum(row['is_CHECK'] for row in tables.values())==study_value('legacy_paired/object_inputs.l219c64')
        fields.extend(tables.values())
        objs.extend(objects)
        links.extend(edges)
        pins[animal]=pin
    assert pins[study_value('legacy_paired/object_inputs.l224c16')]['p10']==pins[study_value('legacy_paired/object_inputs.l224c41')]['p10']
    write_jsonl_gz(ROOT/'objects.jsonl.gz',objs)
    write_jsonl_gz(ROOT/'stored-links.jsonl.gz',links)
    atomic_json(ROOT/'fields.json',fields)
    atomic_json(ROOT/'source-receipt.json',dict(biological_n=2,expected_fields=study_value('legacy_paired/object_inputs.l228c79'),
        historical_D030_2m=hist,source_pins=pins,frame_rule='INTERSECTION_OF_THREE_P10_GUARDS_PLUS_COMPLETE_CONTEXT',
        flags=list(RULES),files={p:file_hash(ROOT/p) for p in ('objects.jsonl.gz','fields.json','stored-links.jsonl.gz')}))
if __name__=='__main__':
    main()
