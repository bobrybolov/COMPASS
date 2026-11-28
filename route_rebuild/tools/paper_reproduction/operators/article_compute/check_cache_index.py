"""Index already committed early-project XY masks without new inference."""
import argparse
from pathlib import Path
from czi_route.core import atomic_json,file_hash
from czi_route.remote_contracts import digest
from czi_route.xy_protocol import PROFILE
from intake import EARLY,read,checked


def index(run):
    inputs=read(run/'check/inputs.json');cases={(r['animal'],r['scene']):r for r in inputs['cases']}
    models={(r['animal'],r['target']):r for r in inputs['local_models']};rows=[]
    for animal,root in EARLY.items():
        for path in sorted((root/'analysis/project/units').glob('*/unit.json')):
            unit=read(path)
            if (animal,unit['scene_id']) not in cases:continue
            p=path.parent/'input/input.json';data=read(checked(p,unit['files']['input/input.json']))
            target=unit['target'];provenance=data['provenance']
            if provenance['weights_sha256']!=models[animal,target]['sha256']:continue
            assert provenance['inference_profile_sha256']==digest(PROFILE)
            case=cases[animal,unit['scene_id']]
            assert data['grid']['source_z']==case['source_z'] and data['grid']['spacing_zyx_um']==case['spacing']
            rows.append(dict(case=case['case'],target=target,input_manifest=str(p),input_sha256=file_hash(p),
                image=str(checked(p.parent/'image.ome.tif',data['files']['image.ome.tif'])),image_sha256=data['files']['image.ome.tif'],
                labels=str(checked(p.parent/'labels.ome.tif',data['files']['labels.ome.tif'])),labels_sha256=data['files']['labels.ome.tif'],
                weights_sha256=provenance['weights_sha256'],profile_sha256=provenance['inference_profile_sha256'],runtime=provenance['model_runtime']))
    assert len({(r['case'],r['target']) for r in rows})==len(rows)
    value=dict(schema='article.existing-check-xy/1',inputs_id=inputs['id'],rows=rows,operator_sha256=file_hash(Path(__file__)))
    value['id']=digest(value);atomic_json(run/'check/existing-xy.json',value);print('EXISTING_XY_INDEX',len(rows),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);index(p.parse_args().run)
