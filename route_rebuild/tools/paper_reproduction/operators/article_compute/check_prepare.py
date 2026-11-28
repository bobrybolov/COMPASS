"""Freeze sixteen real CHECK fields, RAW/W inputs and existing local weights.

Only explicitly addressed CHECK pixels/GT are read; no training or CUDA calls.
The article intake and existing inputs remain immutable.
"""
from study_inputs import study_value
import argparse
import time
from pathlib import Path
import numpy as np
import tifffile

from intake import EARLY, PAIR, SOURCE, read, checked
from czi_route.core import TARGETS,MODEL_SHA256,atomic_json,file_hash
from czi_route.remote_contracts import digest
from czi_route.training_plan import explicit_normalization
from czi_route.geometry import area_resample
from czi_route.xy_data import source_manifest,volume
from czi_route.xy_volume_check import reference

ARCH=Path(study_value('check_prepare.l20c10'))
OLD8=Path(study_value('check_prepare.l21c10'))
GUARD_ID=study_value('check_prepare.l22c9')


def npz(path,**arrays):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.partial')
    with tmp.open('wb') as f:np.savez_compressed(f,**arrays)
    tmp.replace(path)


def normalize(a,z):
    assert a.dtype==np.float32 and np.isfinite(a).all()
    lo,hi=np.percentile(a.astype(np.float64),[1,99.8],method='linear')
    assert hi>lo
    return explicit_normalization(a,float(lo),float(hi),clip=True),dict(limits=[float(lo),float(hi)],percentile=[1.,99.8],source_Z_for_normalization=z)


def prepare(run):
    from czi_route.server.qualification import code_identity
    from czi_route.measurement_guard import validate_reference
    assert code_identity()==SOURCE
    guard=read(run/'common-profile-verified.json');validate_reference(guard);assert guard['id']==GUARD_ID
    intake=read(run/'inputs.json');assert intake['CHECK_used_for_selection'] is False
    def boundary():
        if time.time()>=read(run/'receipts/lease.json')['unix_deadline']-study_value('check_prepare.l46c73') or (run/'PAUSE').exists():
            raise SystemExit(75)
    boundary()
    folder=run/'check';folder.mkdir(exist_ok=True)
    mapfile=run/'check_source_map.json';mapping=read(mapfile)
    native={(r['animal'],r['scene'],r['target']):r for r in mapping['rows']}
    models={};cases=[]
    def add_model(animal,root,target):
        collection=root/'model-collection.json';c=read(collection);r=c['models'][target]
        checked(root/r['manifest_file'],r['manifest_sha256'])
        p=checked(root/r['checkpoint_file'],r['checkpoint_sha256'])
        models[animal,target]=dict(path=str(p),sha256=r['checkpoint_sha256'],mode=r['mode'],collection=str(collection),collection_sha256=file_hash(collection))
    for a,root in EARLY.items():
        sub='one-week' if a==study_value('check_prepare.l59c29') else 'four-week'
        for t in TARGETS:add_model(a,root/sub/'models',t)
    for t in TARGETS:
        add_model(study_value('check_prepare.l62c18'),Path(study_value('check_prepare.l62c34')),t)
        add_model(study_value('check_prepare.l63c18'),OLD8/'model-views'/t,t)
    old=read(PAIR/'check-intake/CHECK.json')
    for r in old['rows']:
        boundary()
        case=r['case'];fdir=folder/'inputs'/case;marker=fdir/'ready.json'
        if marker.exists():
            meta=read(marker);checked(fdir/'arrays.npz',meta['arrays_sha256']);cases.append(meta);continue
        z=[i for i in r['native_z'] if r['core_z'][0]-2<=i<=r['core_z'][-1]+2]
        w=r['W'];p=Path(w['W_path']) if not w['ready'] else Path(read(Path(w['ready']))['result_path'])
        checked(p,w['W_sha256']);rawp=ARCH/'check-native'/(case+'.npz');rawmeta=read(rawp.with_suffix('.json'));checked(rawp,rawmeta['raw_sha'])
        assert rawmeta['source']['sha256']==r['source_sha256']
        gt=checked(PAIR/'check-intake'/r['GT_file'],r['GT_file_sha256'])
        arrays={};norm={};native_pitch={}
        with np.load(p,allow_pickle=False) as wf,np.load(rawp,allow_pickle=False) as rf,np.load(gt,allow_pickle=False) as gf:
            for t in TARGETS:
                ix=[r['native_z'].index(i) for i in z]
                for mode,a in [('W',wf['W_'+t][ix]),('RAW',rf[t][ix])]:
                    arrays[mode+'_'+t],norm[mode+'_'+t]=normalize(a,z)
                arrays['GT_'+t]=gf[t].astype(np.uint32);arrays['SUPPORT_'+t]=gf['valid_'+t].astype(bool)
                native_pitch[t]=r['reference'][t]['pitch'][::-1]
        npz(fdir/'arrays.npz',**arrays)
        meta=dict(case=case,animal=r['animal'],scene=r['scene'],CZI_SHA256=r['source_sha256'],
            core_z=r['core_z'],source_z=z,spacing=r['spacing'],native_pitch=native_pitch,
            normalization=norm,W_source_sha256=w['W_sha256'],RAW_source_sha256=rawmeta['raw_sha'],
            GT_source_sha256=r['GT_file_sha256'],arrays_sha256=file_hash(fdir/'arrays.npz'),
            authority='HISTORICAL_OWNER_VOLUME_REFERENCE',raw_source=str(rawp),W_source=str(p))
        atomic_json(marker,meta);cases.append(meta);print('CHECK_INPUT_READY',case,flush=True)
    verified_czi=set()
    from aicspylibczi import CziFile
    for a,root in EARLY.items():
        p,manifest,sources=source_manifest(root/'intake/payload/check/input.json','CHECK')
        proof=read(root/'intake/VOLUME_GT_VERIFIED.json')
        assert proof['coverage']=={'check':study_value('check_prepare.l95c43'),'train':study_value('check_prepare.l95c54')}
        for s in sources:
            boundary()
            case=('1w' if a==study_value('check_prepare.l98c29') else '4w')+'-'+s['scene_name']
            fdir=folder/'inputs'/case;marker=fdir/'ready.json'
            if marker.exists():
                meta=read(marker);checked(fdir/'arrays.npz',meta['arrays_sha256']);cases.append(meta);continue
            prep=read(checked(p.parent/s['preparation_manifest']['file'],s['preparation_manifest']['sha256']))
            observed=prep['source_item']['observed_source_z_0based'];wfile=checked(p.parent/s['context_W']['file'],s['context_W']['sha256'])
            full=tifffile.imread(wfile);arrays={};norm={};native_pitch={};gtsha={}
            nz=None;core=None;spacing=None
            for ci,t in enumerate(TARGETS):
                image,truth,support,g=volume(p,s,t,connect_xy=False)
                core=g['source_z'];spacing=g['spacing_zyx_um'];nz=[i for i in observed if core[0]-2<=i<=core[-1]+2]
                arrays['W_'+t],norm['W_'+t]=normalize(full[ci,[observed.index(i) for i in nz]],nz)
                assert np.array_equal(image,arrays['W_'+t][[nz.index(i) for i in core]])
                desc=proof['references']['check/'+s['scene_key']+'/'+t];gp=checked(Path(desc['path']),desc['sha256'])
                assert desc['snapshot_sha256']==s['targets'][t]['snapshot']['sha256']
                gv,gt,sup=reference(gp,read(gp));assert np.array_equal(truth,gt) and np.array_equal(support,sup)
                arrays['GT_'+t]=gt;arrays['SUPPORT_'+t]=sup.astype(bool);gtsha[t]=desc['sha256']
                n=native[a,s['scene_key'],t]['native'];rawfile=Path(n['file']['path'])
                if str(rawfile) not in verified_czi:checked(rawfile,n['file']['sha256']);verified_czi.add(str(rawfile))
                assert n['file']['sha256']==s['source_sha256'] and n['scene']['selectors']==prep['original_p05']['source_selectors']
                czi=CziFile(str(rawfile));planes=[]
                for z in nz:
                    boundary()
                    q=dict(n['scene']['selectors'],C=n['scene']['channel_map'][t],Z=z)
                    data,axes=czi.read_image(**q);names=[name for name,size in axes]
                    for i in range(len(names)-1,-1,-1):
                        if names[i] not in ('Y','X'):
                            assert data.shape[i]==1;data=np.take(data,0,axis=i);names.pop(i)
                    assert names==['Y','X'] and data.dtype==np.uint16
                    planes.append(data)
                raw=np.stack(planes);reduced=area_resample(raw,(512,512)).astype(np.float32)
                arrays['RAW_'+t],norm['RAW_'+t]=normalize(reduced,nz);native_pitch[t]=n['spacing_zyx_um']
            npz(fdir/'arrays.npz',**arrays)
            meta=dict(case=case,animal=a,scene=s['scene_key'],CZI_SHA256=s['source_sha256'],core_z=core,source_z=nz,
                spacing=spacing,native_pitch=native_pitch,normalization=norm,W_source_sha256=s['context_W']['sha256'],
                RAW_source_sha256=s['source_sha256'],GT_source_sha256=gtsha,arrays_sha256=file_hash(fdir/'arrays.npz'),
                authority='VERIFIED_PERSISTENT_3D_REFERENCE_MATCHING_INTAKE',W_source=str(wfile),raw_source=n['file']['path'])
            atomic_json(marker,meta);cases.append(meta);print('CHECK_INPUT_READY',case,flush=True)
    assert len(cases)==study_value('check_prepare.l136c23') and len({r['case'] for r in cases})==study_value('check_prepare.l136c63')
    assert {r['animal'] for r in cases}=={study_value('check_prepare.l137c42'),study_value('check_prepare.l137c51'),study_value('check_prepare.l137c60'),study_value('check_prepare.l137c71')}
    assert not {r['CZI_SHA256'] for r in cases}&{r['provenance']['CZI_sha256'] for r in intake['sources']}
    data=dict(schema='article.check-inputs/1',source=SOURCE,article_intake_id=intake['id'],
        guard_id=guard['id'],guard_sha256=file_hash(run/'common-profile-verified.json'),cases=cases,
        base=dict(path=intake['base'],sha256=MODEL_SHA256),
        local_models=[dict(animal=a,target=t,**v) for (a,t),v in models.items()],
        operator_sha256=file_hash(Path(__file__)),source_map_sha256=file_hash(mapfile),
        CHECK_used_for_selection=False,reference_bias='ARCHIVAL_MODEL_ASSISTED_NOT_BLIND_V03')
    data['id']=digest(data);atomic_json(folder/'inputs.json',data)
    atomic_json(folder/'ready.json',dict(id=data['id'],sha256=file_hash(folder/'inputs.json'),fields=study_value('check_prepare.l146c101'),channels=48,source=SOURCE))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);prepare(p.parse_args().run)
