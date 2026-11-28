"""Capture logits beside (never inside) the strict neutral assembly input."""
import os,shutil
from pathlib import Path
import numpy as np
from .analysis_contracts import *
from .analysis_xy_qc_contracts import DIAGNOSTICS,binding,ROUTE

SOURCE='compass.xy-qc-source/1'
SOURCE_FILES=('source.json','cellprob.npy','commit.json')
ASSEMBLED_FILES=tuple('qc_diagnostics/'+n for n in ('manifest.json','commit.json','cellprob.npy','source.json'))


def atomic_array(path,array):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);temp=path.with_name('.'+path.name+'.part')
    with temp.open('wb') as f:np.save(f,array,allow_pickle=False);f.flush();os.fsync(f.fileno())
    temp.replace(path)


def source_folder(neutral):
    folder=Path(neutral).parent
    return folder.with_name(folder.name+'.qc')


def source_files(neutral,prefix):
    """Optional committed extension, outside the strict GT-free input folder."""
    folder=source_folder(neutral)
    if not folder.exists():return {}
    require(not folder.is_symlink() and all(p.is_file() and not p.is_symlink() for p in folder.iterdir()),
            'QC_CAPTURE_CHANGED','Диагностический источник должен быть замкнутыми файлами.')
    read_source(neutral)
    require({p.name for p in folder.iterdir()}==set(SOURCE_FILES),
            'QC_CAPTURE_CHANGED','Незамкнутый диагностический источник.')
    return {str(Path(prefix).parent/(Path(prefix).name+'.qc')/n):folder/n for n in SOURCE_FILES}


def copy_source(neutral,destination):
    """Publish the sidecar last; retries cannot silently replace accepted bytes."""
    files=source_files(neutral,'neutral')
    if not files:return None
    require(file_hash(neutral)==file_hash(destination),'QC_CAPTURE_BINDING','Другой скопированный input.')
    dest=source_folder(destination);dest.mkdir(parents=True,exist_ok=True)
    for name in SOURCE_FILES:
        src=source_folder(neutral)/name;out=dest/name
        if out.exists():require(file_hash(out)==file_hash(src),'QC_CAPTURE_CHANGED','В копии другая диагностика.')
        else:
            temp=dest/('.'+name+'.part');shutil.copyfile(src,temp);temp.replace(out)
    read_source(destination)
    return dest/'source.json'


def capture(neutral,planes,*,origin='ORIGINAL_INFERENCE',destination=None):
    """Old cached planes without logits remain missing; opening never re-runs a net."""
    from .xy_volume_input import read as read_input
    value,arrays=read_input(neutral);target=value['target']
    if value['provenance']['model_runtime'].get('state')!='KNOWN':return None
    from .xy_protocol import PROFILE
    fields=[];refs=[]
    b=read(Path(planes)/'binding.json')
    expected_image=identity(dict(shape=list(arrays['image'].shape),bytes_hash=__import__('hashlib').sha256(arrays['image'].tobytes()).hexdigest()))
    require(b.get('weights')==value['provenance']['weights_sha256'] and b.get('source')==value['scene_id']
            and b.get('target')==target and b.get('source_z')==value['grid']['source_z']
            and b.get('image_sha256')==expected_image and b.get('profile_sha256')==identity(PROFILE)
            and value['provenance']['inference_profile_sha256']==identity(PROFILE)
            and value['provenance']['model_runtime']==dict(state='KNOWN',runtime=b.get('runtime')),
            'QC_CAPTURE_BINDING','Плоскости другой сцены/модели.')
    for i,z in enumerate(value['grid']['source_z']):
        p=Path(planes)/(f'z{i:03d}.npz');meta=read(p.with_suffix('.json'))
        require(meta.get('sha256')==file_hash(p) and meta.get('binding_sha256')==identity(b)
                and meta.get('source_z')==z and meta.get('plane_index')==i,'QC_CAPTURE_BINDING','Повреждена XY-плоскость.')
        with np.load(p,allow_pickle=False) as data:
            require(np.array_equal(data['labels'],arrays['labels'][i]),'REPLAY_LABEL_MISMATCH','XY labels не совпали.')
            if 'cellprob' not in data:return None
            field=data['cellprob']
            require(field.dtype==np.float32 and field.shape==arrays['labels'][i].shape
                    and meta.get('cellprob_threshold')==PROFILE['inference']['cellprob_threshold'],
                    'QC_CAPTURE_GRID','Неверные XY-logits/порог.')
            fields.append(field.copy());refs.append(dict(plane_index=i,source_z=z,sha256=meta['sha256']))
    folder=Path(destination) if destination else source_folder(neutral);folder.mkdir(exist_ok=True)
    p=folder/'source.json'
    result=sealed(dict(schema=SOURCE,neutral_sha256=file_hash(neutral),provenance=value['provenance'],
        grid=value['grid'],target=target,project_id=value['project_id'],scene_id=value['scene_id'],
        threshold=PROFILE['inference']['cellprob_threshold'],origin=origin,planes=refs,
        file='cellprob.npy',dtype='float32',axes='ZYX',sigmoid_applied=False))
    if (folder/'commit.json').exists():
        old=read_source(neutral,source_directory=folder);require({k:v for k,v in old.items() if k not in ('id','field_sha256')}=={k:v for k,v in result.items() if k!='id'},'QC_CAPTURE_CHANGED','Нельзя переписать подтверждённую диагностику.');return p
    atomic_array(folder/'cellprob.npy',np.stack(fields));result['field_sha256']=file_hash(folder/'cellprob.npy');result=sealed(result)
    atomic_json(p,result);atomic_json(folder/'commit.json',dict(schema=SOURCE,sha256=file_hash(p)))
    return p


def validate_source_manifest(neutral,source,commit,*,neutral_sha256,source_sha256,field_sha256):
    v=verify_sealed(source,SOURCE)
    require(commit==dict(schema=SOURCE,sha256=source_sha256)
            and v.get('neutral_sha256')==neutral_sha256 and v.get('field_sha256')==field_sha256
            and v.get('file')=='cellprob.npy' and v.get('dtype')=='float32' and v.get('axes')=='ZYX'
            and v.get('sigmoid_applied') is False,
            'QC_CAPTURE_CHANGED','Изменён XY диагностический источник.')
    require(all(k in v and k in neutral and v[k]==neutral[k] for k in ('project_id','scene_id','target','grid','provenance')),
            'QC_CAPTURE_BINDING','Чужой нейтральный input.')
    return v


def read_source(neutral,*,source_directory=None):
    from .xy_volume_input import read as read_input
    folder=Path(source_directory) if source_directory else source_folder(neutral);p=folder/'source.json'
    v=validate_source_manifest(read_input(neutral,False),read(p),read(folder/'commit.json'),
                               neutral_sha256=file_hash(neutral),source_sha256=file_hash(p),
                               field_sha256=file_hash(folder/'cellprob.npy'))
    field=np.load(folder/'cellprob.npy',allow_pickle=False,mmap_mode='r')
    require(field.dtype==np.float32 and list(field.shape)==v['grid']['shape_zyx'],
            'QC_CAPTURE_GRID','Неверные dtype/shape logits.')
    return v


def publish(neutral,destination,unit,*,source_directory=None):
    src=Path(source_directory) if source_directory else source_folder(neutral)
    source=read_source(neutral,source_directory=src);destination=Path(destination);destination.mkdir(parents=True,exist_ok=True)
    if (destination/'commit.json').exists():
        from .analysis_xy_qc_contracts import diagnostics
        existing=diagnostics({**unit,'qc_diagnostics':file_binding(destination/'manifest.json')},arrays=False)
        require(existing['origin']==source['origin'] and existing['files']['source.json']==file_hash(src/'source.json')
                and existing['files']['cellprob.npy']==file_hash(src/'cellprob.npy'),'QC_DIAGNOSTICS_CHANGED','Другой источник диагностики.');return destination/'manifest.json'
    for name in ('cellprob.npy','source.json'):
        shutil.copyfile(src/name,destination/name)
    v=sealed(dict(schema=DIAGNOSTICS,binding=binding(unit),cellprob_threshold=source['threshold'],
        axes='ZYX',dtype='float32',origin=source['origin'],sigmoid_applied=False,
        files={n:file_hash(destination/n) for n in ('cellprob.npy','source.json')},
        source_z=source['grid']['source_z'],qualification='ENGINEERING_NOT_ACCURACY'))
    atomic_json(destination/'manifest.json',v)
    atomic_json(destination/'commit.json',dict(schema=DIAGNOSTICS,sha256=file_hash(destination/'manifest.json')))
    return destination/'manifest.json'


def attach_assembly(neutral,folder,unit):
    """Optional closed extension; masks without diagnostics keep their file set."""
    if not source_folder(neutral).exists():return []
    from .analysis_sources import _xy_grid
    from .xy_volume_input import read as read_input
    p=read_input(neutral,False)['provenance'];labels='labels_context.ome.tif' if unit['grid']['extent']=='OBSERVED_CONTEXT' else 'labels_core.ome.tif'
    u=dict(project_id=unit['project_id'],scene_id=unit['scene_id'],target=unit['target'],route=ROUTE,
        grid=_xy_grid(unit['grid']),labels=file_binding(Path(folder)/labels),model_sha256=p['weights_sha256'],
        preparation_sha256=p['preparation_sha256'],prepared_input_sha256=p['model_input_sha256'],runtime=p['model_runtime'],
        profile_sha256=unit['binding']['profile_sha256'],inference_profile_sha256=p['inference_profile_sha256'],
        model_input_contract_sha256=identity(dict(dtype='float32',axes='ZYX',normalization='EXPLICIT_PROJECT_W')))
    publish(neutral,Path(folder)/'qc_diagnostics',u)
    return ASSEMBLED_FILES
