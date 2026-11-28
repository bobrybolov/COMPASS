"""Export the committed eight-week per-ID logit measurements with their original bindings."""
from study_inputs import study_value
import gzip
import hashlib
import json
import math
from pathlib import Path

def sha(p):
    h=hashlib.sha256()
    with p.open('rb') as stream:
        for block in iter(lambda:stream.read(1<<20),b''):h.update(block)
    return h.hexdigest()


def main(base,out):
    delivery=json.loads((base/'DELIVERY_VERIFIED.json').read_bytes())
    assert delivery['state']=='SHA256_VERIFIED' and delivery['scenes']==study_value('margin_eight.l17c72')
    d=base/'snapshot';seal=json.loads((d/'commit.json').read_bytes())
    assert seal['binding']['snapshot_id']==delivery['snapshot_id'] and sha(d/'snapshot.json')==seal['files']['snapshot.json']
    manifest=json.loads((d/'snapshot.json').read_bytes())
    rows=manifest['tables']['OBJECTS']['shards']
    objects={};files={}
    for part in rows:
        p=d/'tables'/part['file']
        assert sha(p)==part['sha256']==seal['files']['tables/'+p.name]
        files[p.name]=part['sha256']
        with p.open() as stream:
            for line in stream:
                v=json.loads(line);assert v['snapshot_id']==delivery['snapshot_id']
                ev=v['P16_evidence']
                val=ev.get('logit_minus_threshold_median')
                ok=v['observed_complete'] and ev.get('diagnostics_id') and val is not None and math.isfinite(val)
                key=v['object_key'];assert key not in objects
                objects[key]=dict(id=v['id'],animal=study_value('margin_eight.l34c52'),target=v['target'],scene=v['scene_id'],unit=v['source_unit_key'],
                    complete=v['observed_complete'],value=val if ok else None,diagnostics=ev.get('diagnostics_id'),
                    origin=ev.get('diagnostics_origin'),reason=None if ok else ev.get('cp_reason') or 'ARCHIVED_MARGIN_UNAVAILABLE')
    assert len(objects)==manifest['tables']['OBJECTS']['rows']
    out.mkdir(exist_ok=True,parents=True);p=out/'objects.json.gz'
    with gzip.open(p,'wt',compresslevel=5) as f:json.dump(objects,f,separators=(',',':'),allow_nan=False)
    (out/'receipt.json').write_text(json.dumps(dict(snapshot=delivery['snapshot_id'],snapshot_commit=sha(d/'commit.json'),delivery=sha(base/'DELIVERY_VERIFIED.json'),
            inputs=files,objects=len(objects),numeric=sum(v['value'] is not None for v in objects.values()),sha256=sha(p)),indent=2)+'\n')
    print(len(objects),'objects,',sum(v['value'] is not None for v in objects.values()),'observed margin')

if __name__=='__main__':
    import sys
    main(*map(Path,sys.argv[1:]))
