"""Stage only the declared 4×3 TRAIN and 8×3 CHECK assets for a separate run."""
from study_inputs import study_value
from hashlib import sha256
from pathlib import Path
import json
import shutil

import numpy as np
import tifffile

ROOT=Path(__file__).resolve().parent
S=Path(study_value('legacy_training/stage_inputs.l11c7'))
ARCH=S/'COMPASS-archival-comparison-20261123.pa4J6w'
PAIR=S/'COMPASS-AF488-pair-20261123.VrKdCMnm'
PREV=S/'COMPASS-SNc-6w8w-20261124.o6Vqoz'
OLD=S/'COMPASS_REAL_GT_300_20261102/input-with-releases'
UPSTREAM=Path(study_value('legacy_training/stage_inputs.l16c14'))
P24_W=Path(study_value('legacy_training/stage_inputs.l17c11'))
TARGETS=('488_soma','647_soma','DAPI_nucleus')
ANIMALS=(study_value('legacy_training/stage_inputs.l19c9'),study_value('legacy_training/stage_inputs.l19c20'))
PROJECT_IDS=(study_value('legacy_training/stage_inputs.l20c13'),study_value('legacy_training/stage_inputs.l20c52'))


def read(p):
    return json.loads(p.read_bytes())


def hash_file(p):
    with p.open('rb') as f:
        return __import__('hashlib').file_digest(f,'sha256').hexdigest()


def verified(p, expected):
    assert hash_file(p)==expected, (p,expected)
    return p


def save(p,v):
    p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_suffix('.tmp')
    tmp.write_text(json.dumps(v,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    tmp.replace(p)


def gt_release(row,target):
    v=row['GT'][target]
    assert v['state']=='FROZEN_AND_MATCHES_CURRENT_SAVED_ARRAYS' and v['reviewed_layers']==study_value('legacy_training/stage_inputs.l46c91')
    directory=ARCH/v['archive']
    manifest=read(verified(directory/'GT_manifest.json',v['manifest_sha256']))
    assert manifest['files']==v['files'] and manifest['id']==v['released_id'] and manifest['unknown_pixels']==0
    for n,d in manifest['files'].items():
        verified(directory/n,d)
    task=read(directory/'source_task.json')
    z=task['source_z']
    m=task['prepared']['manifest']
    spacing=[m['spacing_z_um'],*m['geometry']['target_spacing_yx_um']]
    assert z==v['source_z']==row['source_z']
    assert task['scene_key']==row['scene'] and task['source_sha256']==row['source_sha256']
    labels=tifffile.imread(directory/'labels.ome.tif')
    support=tifffile.imread(directory/'valid_support.ome.tif')
    assert labels.dtype==np.uint32 and np.isin(support,(0,1)).all() and support.all()
    return dict(GT_sha256=v['manifest_sha256'], GT_kind='SAVED_MATCHING_GT_RELEASE',
                origin_label_sha256=manifest['files']['labels.ome.tif'],declared_source_Z=z,
                GT_scope='ACQUIRED_XY_COMPLETE', reviewed_layers=9,
                annotation_task_id=v['task_id']),labels,support,spacing


def gt_archive(old_manifest,row,target):
    v=row['targets'][target];task=v['task'];z=task['source_Z']
    assert old_manifest['owner_completion']=='USER_STATED_2026_11_02'
    for n in ('snapshot','current'):
        verified(OLD/v[n]['file'],v[n]['sha256'])
    p=OLD/v['snapshot']['file']
    c=read(OLD/v['current']['file'])
    assert c['snapshot']['sha256']==v['snapshot']['sha256']
    with np.load(p,allow_pickle=False) as arrays:
        y,s,rev=[arrays[k] for k in ('labels','unknown','reviewed')]
    assert y.dtype==np.uint32 and not s.any() and len(z)==len(rev)==len(y)==study_value('legacy_training/stage_inputs.l77c76')
    return dict(GT_sha256=v['snapshot']['sha256'],GT_kind='PUBLISHED_OWNER_DECLARED_XY_ARCHIVE_20261102',
                archive_sha256=hash_file(OLD/'bundle.json'),declared_source_Z=z,
                GT_scope='ACQUIRED_XY_COMPLETE_PER_OWNER_LEGACY_BUNDLE', reviewed_layers=int(rev.sum()),
                completion_declaration=old_manifest['owner_completion'],
                annotation_task_id=task['id']),y,np.ones(y.shape,np.uint8),task['spacing_zyx_um']


def save_train(row, animal, name, w, native_z, publication, loader):
    assert publication['manifest']['source_z']==native_z and publication['manifest']['source_sha256']==row['source_sha256']
    for target in TARGETS:
        gt,labels,support,spacing=loader(target)
        z=gt['declared_source_Z']
        assert labels.shape==support.shape==(study_value('legacy_training/stage_inputs.l90c45'),study_value('legacy_training/stage_inputs.l90c47'),study_value('legacy_training/stage_inputs.l90c51')) and set(z)<=set(native_z)
        assert np.any(labels), (animal,name,target)
        path=ROOT/'train-intake'/'truth'/(animal+'-'+name+'-'+target+'.npz')
        path.parent.mkdir(parents=True,exist_ok=True)
        with path.open('wb') as h:np.savez_compressed(h,labels=labels,support=support.astype(np.uint8))
        yield dict(role='TRAIN',animal=animal,name=name,project_id=row['project_id'],target=target,
            scene=row['scene'],source_sha256=row['source_sha256'], native_z=native_z,
            select=row['selectors'],z=z,spacing=spacing,W=w,GT=gt,
            GT_array_file=str(path.relative_to(ROOT/'train-intake')),GT_array_sha256=hash_file(path),
            foreground_voxels=int(np.count_nonzero(labels)),
            positive_planes=sum(bool(np.any(mask)) for mask in labels))


def stages():
    old=read(OLD/'bundle.json')
    train_8={a['scene_name']:a for a in old['sources'] if a['role']=='TRAIN_DEVELOPMENT'}
    bind_6=read(ARCH/study_value('legacy_training/stage_inputs.l106c21'))['rows']
    case_p24,=read(ARCH/study_value('legacy_training/stage_inputs.l107c24'))['rows']
    rows=[]
    for a in [r for r in bind_6 if r['role']=='TRAIN']+[case_p24]:
        animal=study_value('legacy_training/stage_inputs.l110c15') if a['project_id']==PROJECT_IDS[0] else study_value('legacy_training/stage_inputs.l110c66')
        name=a['name']
        kind=study_value('legacy_training/stage_inputs.l112c13') if animal==study_value('legacy_training/stage_inputs.l112c35') else study_value('legacy_training/stage_inputs.l112c51')
        d=ARCH/'bindings'/kind/name
        b=a['P05']
        p=read(verified(d/'publication.json',b['publication_sha256']))
        w_sha=b['canonical_W_artifact']['sha256']
        w_path=UPSTREAM/'recovered-canonical-1p5'/(w_sha+'.npz') if animal==study_value('legacy_training/stage_inputs.l117c76') else P24_W
        if animal==study_value('legacy_training/stage_inputs.l118c19'):
            snapshot=train_8[name]
            meta=read(verified(OLD/snapshot['preparation_manifest']['file'],snapshot['preparation_manifest']['sha256']))
            assert meta['source_file_sha256']==a['source_sha256'] and snapshot['scene_key']==a['scene']
        select=(lambda t:gt_release(a,t)) if animal==study_value('legacy_training/stage_inputs.l122c53') else (
            lambda t:gt_release(a,t) if t=='488_soma' else gt_archive(old,snapshot,t))
        rows+=list(save_train(a,animal,name,dict(path=str(w_path),sha256=w_sha,
                              publication_sha256=b['publication_sha256'],plan_sha256=b['plan_sha256'],
                              protocol_pin=b['P05_pin']),p['manifest']['source_z'],p,select))
    rdir=PAIR/study_value('legacy_training/stage_inputs.l127c14')
    r=read(rdir/'READY.json');p=read(verified(rdir/'publication.json',r['publication_receipt_sha256']))
    snapshot=train_8[study_value('legacy_training/stage_inputs.l129c21')]
    meta=read(verified(OLD/snapshot['preparation_manifest']['file'],snapshot['preparation_manifest']['sha256']))
    assert r['status']=='W_READY' and meta['source_file_sha256']==r['CZI_sha256'] and snapshot['scene_key']==r['scene_id']
    a=dict(project_id=PROJECT_IDS[1],scene=r['scene_id'],source_sha256=r['CZI_sha256'],selectors=r['selectors'])
    rows+=list(save_train(a,study_value('legacy_training/stage_inputs.l133c28'),study_value('legacy_training/stage_inputs.l133c37'),dict(path=r['result_path'],sha256=r['W_publication_sha256'],
                         publication_sha256=r['publication_receipt_sha256'],plan_sha256=r['plan_sha256'],
                         protocol_pin=r['P05_policy_identity']),r['acquired_source_z'],p,lambda t:gt_archive(old,snapshot,t)))
    assert len(rows)==study_value('legacy_training/stage_inputs.l136c22') and len({r['source_sha256'] for r in rows})==study_value('legacy_training/stage_inputs.l136c70')
    cp=read(PREV/'CHECK_INPUTS.json')
    w=read(PREV/'W_CASES.json')
    assert len(cp['fields'])==len(w)==study_value('legacy_training/stage_inputs.l139c38')
    check=[]
    for a in cp['fields']:
        b=next(c for c in w if c['id']==a['id'])
        assert all(a[k]==b[k] for k in ('id','animal','scene','core_z','native_z','spacing'))
        t=a['checks'][TARGETS[0]]['raw_archive_row']
        assert t['sha256']==b['source_sha256'] and a['w']['archive_sha']==b['W_sha256']
        # Source identity includes the selector because distinct fields can share a CZI.
        assert not {(r['source_sha256'],json.dumps(r['select'],sort_keys=True)) for r in rows} & {
            (t['sha256'],json.dumps(t['axes'],sort_keys=True))}
        input_path=verified(PREV/'ground-truth'/(a['id']+'.npz'),a['gt_npz_sha'])
        dest=ROOT/'check-intake'/'truth'/(a['id']+'.npz')
        dest.parent.mkdir(parents=True,exist_ok=True)
        with np.load(input_path,allow_pickle=False) as z:
            arrays={k:z[k] for c in TARGETS for k in (c,'valid_'+c)}
        assert all(arrays[c].shape==(study_value('legacy_training/stage_inputs.l154c37'),study_value('legacy_training/stage_inputs.l154c39'),study_value('legacy_training/stage_inputs.l154c43')) and arrays[c].dtype==np.uint32
                   and arrays['valid_'+c].all() for c in TARGETS)
        with dest.open('wb') as stream:np.savez_compressed(stream,**arrays)
        row=dict(case=a['id'], animal=a['animal'], name=a['name'],scene=a['scene'], core_z=a['core_z'],
                 native_z=a['native_z'], spacing=a['spacing'], geometry=a['geometry'], source_sha256=t['sha256'],
                 selectors=t['axes'],GT_source_archive_sha256=a['gt_npz_sha'],
                 GT_file=str(dest.relative_to(ROOT/'check-intake')),GT_file_sha256=hash_file(dest),
                 W=b,reference={c:dict(GT=a['checks'][c]['GT'],pitch=a['checks'][c]['raw_archive_row']['pitch'])
                                 for c in TARGETS})
        check.append(row)
    save(ROOT/'train-intake'/'TRAIN.json',dict(route='XY', fixed_epochs=100, seed=42, protocol='D04_V2',
         scientific_qualification=False, rows=rows))
    save(ROOT/'check-intake'/'CHECK.json',dict(read_only_metrics=True, source_CZI_checks=study_value('legacy_training/stage_inputs.l166c89'),
         GT_scope='ARCHIVED_OWNER_MASKS_ON_ACQUIRED_CORE', CHECK_used_for_SELECTION=False,
         P10=cp['p10'], rows=check, assembly_policy='FIXED_G0_ALL_ARMS_FOR_COMPARABILITY'))
    for r in rows:
        print(r['animal'],r['name'],r['target'],r['z'],r['GT']['GT_kind'],r['foreground_voxels'])


if __name__=='__main__':
    stages()
