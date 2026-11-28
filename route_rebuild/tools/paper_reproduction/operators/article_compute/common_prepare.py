"""Freeze all 2046 BASE/W/G0 fields; retain historical W, P05 and physical grids."""
from study_inputs import study_value
import argparse
from collections import Counter
from pathlib import Path
from czi_route.core import TARGETS,MODEL_SHA256,atomic_json,file_hash
from czi_route.remote_contracts import digest
from czi_route import xy_protocol,xy_volume_profiles
from czi_route.server.qualification import code_identity
from intake import SOURCE,EARLY,read,checked

ROOTS={**{a:r/('one-week' if a==study_value('common_prepare.l11c32') else 'four-week')/'application' for a,r in EARLY.items()},
       study_value('common_prepare.l12c7'):Path(study_value('common_prepare.l12c23'))}
OLD=Path(study_value('common_prepare.l13c9'))
PINPUT=Path(study_value('common_prepare.l14c12'))


def prepare(run):
    assert code_identity()==SOURCE
    catfile=run/'catalog/catalog.json';catalog=read(catfile)
    assert len(catalog)==study_value('common_prepare.l20c25') and len({(r['animal'],r['scene'],r['target']) for r in catalog})==study_value('common_prepare.l20c96')
    oldindex=read(OLD/'PROJECT_IMAGES.json');old={(r['scene_id'],r['target']):r for r in oldindex['rows']}
    ps={r['scene_id']:r for r in read(PINPUT)['scenes']}
    imagefiles={}
    for a,root in ROOTS.items():
        for path in root.glob('*/W/*/*/image.json'):
            v=read(path);key=a,v['scene_id'],v['target'];assert key not in imagefiles
            imagefiles[key]=path
    rows=[]
    for c in catalog:
        key=c['animal'],c['scene'],c['target'];eight=c['animal']==study_value('common_prepare.l30c66')
        if eight:
            archived=old[c['scene'],c['target']];path=checked(Path(archived['image']),archived['image_manifest_sha256'])
            source=ps[c['scene']];assert source['W_context_sha256']==archived['W_sha256'] and source['source_sha256']==c['source_sha']
            w=run/'eight-week-W'/c['scene']/'exports/working_images512_context.ome.tif'
            preparation=checked(PINPUT.parent/source['preparation_server_file'],source['preparation_sha256'])
            prep=read(preparation);assert prep['source_file_sha256']==c['source_sha']
            recovery=dict(path=str(w),sha256=source['W_context_sha256'],normalization=archived['normalization'],
                observed_z=prep['source_item']['observed_source_z_0based'],preparation=str(preparation),
                qualification=oldindex['qualification'],native_P05_qualified=oldindex['native_P05_qualified'])
        else:
            path=imagefiles[key];recovery=None
        v=read(path);g=c['grid']
        assert v['scene_id']==c['scene'] and v['target']==c['target'] and v['role']=='PROJECT'
        assert v['grid']['source_z']==g['context_source_z'] and [v['grid']['source_z'][i] for i in v['grid']['core_indices']]==g['core_source_z']
        assert v['grid']['spacing_zyx_um']==g['spacing_zyx_um'] and v['grid']['shape_zyx'][1:]==g['shape_yx']
        row=dict(animal=c['animal'],scene=c['scene'],target=c['target'],catalog=c,
            image_manifest=str(path),image_manifest_sha256=file_hash(path),image_sha256=v['image_sha256'],
            preparation_sha256=v['preparation_sha256'],project_id=v['project_id'],grid=v['grid'],recover=recovery)
        row['key']=digest({k:row[k] for k in ('animal','scene','target','image_sha256','grid','preparation_sha256')});rows.append(row)
    assert Counter(r['animal'] for r in rows)==dict(zip([study_value('common_prepare.l50c57'),study_value('common_prepare.l50c66'),study_value('common_prepare.l50c75'),study_value('common_prepare.l50c86')],[study_value('common_prepare.l50c97'),study_value('common_prepare.l50c101'),study_value('common_prepare.l50c105'),study_value('common_prepare.l50c109')]))
    order={study_value('common_prepare.l51c11'):0,study_value('common_prepare.l51c22'):1,study_value('common_prepare.l51c33'):2,study_value('common_prepare.l51c46'):3}
    rows.sort(key=lambda r:(order[r['animal']],r['scene'],TARGETS.index(r['target'])))
    plan=dict(schema='article.common-base-plan/1',source=SOURCE,model='BASE',input='W',assembly='G0',
        weights=read(run/'inputs.json')['base'],weights_sha256=MODEL_SHA256,
        guard_id=read(run/'common-profile-verified.json')['id'],guard_sha256=file_hash(run/'common-profile-verified.json'),
        catalog_sha256=file_hash(catfile),old_images_sha256=file_hash(OLD/'PROJECT_IMAGES.json'),
        project_inputs_sha256=file_hash(PINPUT),inference_profile=xy_protocol.PROFILE,
        assembly_recipe_sha256=xy_volume_profiles.RECIPE_SHA,roster=rows,
        operators={p.name:file_hash(p) for p in sorted(run.glob('common*.py'))},
        CHECK_used_for_selection=False,scientific_qualification=False,
        input_policy='EXACT_ARCHIVED_MODEL_INPUT_HASH_WITH_HISTORICAL_LINEAR_P1_P99_8_CONTEXT_NORMALIZATION',
        support_policy='REGISTERED_FINITE_FULL_W_RECTANGLE',raw_missing_policy='EXPLICIT_MISSING_NOT_SUBSTITUTED_BY_W')
    plan['id']=digest(plan);out=run/'common';out.mkdir(exist_ok=True)
    if (out/'plan.json').exists():assert read(out/'plan.json')==plan,'Changed common plan requires new generation'
    else:atomic_json(out/'plan.json',plan)
    atomic_json(out/'ready.json',dict(plan_id=plan['id'],sha256=file_hash(out/'plan.json'),fields=study_value('common_prepare.l66c98'),scenes=study_value('common_prepare.l66c110'),
        by_animal=dict(Counter(r['animal'] for r in rows))))
    print('COMMON_PLAN_READY',plan['id'],len(rows),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);prepare(p.parse_args().run)
