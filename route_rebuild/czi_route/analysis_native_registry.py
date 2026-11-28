"""Direct native binding from exact published preparation and committed masks.

This does not edit an old project/catalog or claim missing input.json was found.
The external publication is data/provenance; none of its producer code executes.
"""
import copy
from pathlib import Path
import numpy as np
from .analysis_contracts import *


def preparation_index(folder):
    folder=Path(folder);result={}
    for path in sorted(folder.rglob('image_preparation_manifest.json')):
        if path.is_symlink() or path.stat().st_size>8*1024**2:continue
        value=read(path)
        if value.get('schema')!='external-p05-scene-publication/1':continue
        key=file_binding(path)['sha256']
        if key in result:continue  # byte-independent path alias, same sealed content
        result[key]=(path,value)
    return result


def match_preparation(unit, manifest, *, manifest_sha256):
    require(manifest_sha256==unit.get('preparation_sha256'),'NATIVE_PREPARATION_SHA','Другая редакция подготовки.')
    item=manifest['source_item'];grid=unit['grid'];pitch=np.asarray(grid['spacing_zyx_um'],float)
    require(manifest['scene_key']==unit['scene_id']==item['scene_key'] and
            manifest['source_file_sha256']==unit['source_file_id'] and
            manifest.get('new_masks') is False and unit['target'] in manifest['target_channels'],
            'NATIVE_PREPARATION_SOURCE','Manifest относится к другой сцене/каналу.')
    source_pitch=np.asarray(item['native_spacing_zyx_um'],float)
    native_shape=np.asarray(item['native_shape_zyx'],int)
    require(item['native_axes']=='ZYX_PER_SEMANTIC_CHANNEL' and
            np.allclose(pitch,item['output_spacing_zyx_um'],rtol=0,atol=1e-10) and
            np.allclose(pitch[1:]*grid['shape_yx'],source_pitch[1:]*native_shape[1:],rtol=0,atol=1e-6) and
            np.allclose(grid['origin_xyz_um'],[0.,0.,0.],rtol=0,atol=1e-10) and
            set(grid['context_source_z'])<=set(item['observed_source_z_0based']) and
            grid['core_source_z']==item['provisional_core_source_z_0based'],
            'NATIVE_PREPARATION_GEOMETRY','Не совпадают physical grid/source Z/core.')
    return item


def binding(unit, manifest_path, imported):
    manifest=read(manifest_path);item=match_preparation(unit,manifest,manifest_sha256=file_binding(manifest_path)['sha256']);file=imported['file']
    require(file['content_sha256']==manifest['source_file_sha256'],'NATIVE_SOURCE_SHA','Другой исходный CZI.')
    candidates=[s for s in imported['scenes'] if s['selectors'].get('S',0)==manifest['native_scene_index']]
    require(len(candidates)==1,'NATIVE_SCENE','Native scene неоднозначна; дополнительные оси требуют явной привязки.')
    scene=candidates[0];p=item['native_spacing_zyx_um']
    require(scene['shape_yx']==item['native_shape_zyx'][1:] and scene['source_z']==item['observed_source_z_0based'] and
            np.allclose(scene['spacing_xyz_um'],list(reversed(p)),atol=1e-10,rtol=0),
            'NATIVE_SOURCE_GEOMETRY','Не совпала геометрия исходного CZI.')
    channels={r['semantic_target']:r['native_channel_index'] for r in item['channels']}
    require(all(scene['channel_map'].get(t)==i for t,i in channels.items()),'NATIVE_CHANNEL_AUTHORITY','Порядок каналов не совпал с подготовкой.')
    source=file_binding(file['path']);require(source['sha256']==file['content_sha256'],'NATIVE_SOURCE_SHA','Источник изменился.')
    selected=next(r for r in item['channels'] if r['semantic_target']==unit['target'])
    return dict(kind='ORIGINAL_CZI',file=source,raw_reason=None,
                file_record={k:file[k] for k in ('id','path','identity','mosaic')},
                scene=dict(id=unit['scene_id'],selectors=scene['selectors'],shape_yx=scene['shape_yx'],
                           channel_map=channels,source_z=scene['source_z'],spacing_xyz_um=scene['spacing_xyz_um']),
                target=unit['target'],registration='VERIFIED_SAME_SOURCE_SCENE_AXES',
                coordinate_error_xyz_um=[0.,0.,0.],role='NATIVE_RAW',unit='ADU',
                acquisition_family=selected.get('acquisition_stratum'),
                acquisition=dict(metadata_sha256=file['metadata_sha256'],settings={k:v for k,v in file.get('field_dictionary',{}).items() if not isinstance(v.get('values'),list) or len(v.get('values',[]))<20}),
                spacing_zyx_um=p,origin_xyz_um=[0.,0.,0.],source_z=scene['source_z'],axes='ZYX',
                transform='VERIFIED_AXIS_ALIGNED_PHYSICAL_FOOTPRINTS',
                coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF',
                preparation_manifest=file_binding(manifest_path),preparation_sha256=unit['preparation_sha256'],
                preparation_binding='VERIFIED_PUBLISHED_PREPARATION_CZI_PHYSICAL_GRID',
                proof=dict(schema='compass.analysis-native-registration/1',unit_sha256=unit['upstream']['sha256'],
                           preparation_file_sha256=file_binding(manifest_path)['sha256'],preparation_logical_sha256=identity(manifest),source_sha256=source['sha256'],
                           original_input_manifest='NOT_RECONSTRUCTED',source_W_arrays='NOT_READ_FOR_NATIVE_MEASUREMENT'),
                scientific_qualification=False)


def attach(descriptors, preparation_folder, czi_paths, *, progress=lambda **kw:None, importer=None):
    """Explicit GUI registration; all paths are provided, never auto-picked by name."""
    from .czi import import_czi
    importer=importer or import_czi;index=preparation_index(preparation_folder);catalog={}
    for i,path in enumerate(czi_paths):
        progress(phase='NATIVE',completed=i,total=len(czi_paths));value=importer(Path(path));key=value['file']['content_sha256']
        require(key not in catalog,'NATIVE_SOURCE_DUPLICATE','Один CZI выбран дважды.');catalog[key]=value
    output=[]
    for descriptor in descriptors:
        verify_sealed(descriptor,'compass.analysis-descriptor/1');d=copy.deepcopy(descriptor)
        for i,unit in enumerate(d['units']):
            if unit['state']!='READY':continue
            prepared=index.get(unit.get('preparation_sha256'));imported=catalog.get(unit.get('source_file_id'))
            if not prepared or not imported:
                unit['native_binding_reason']='PREPARATION_MANIFEST_NOT_FOUND' if not prepared else 'ORIGINAL_CZI_NOT_SELECTED';continue
            path,manifest=prepared;unit['native']=binding(unit,path,imported)
            unit['native_channels']={}
            for target in TARGETS:
                if target in unit['native']['scene']['channel_map']:
                    sibling=copy.deepcopy(unit);sibling['target']=target
                    unit['native_channels'][target]=binding(sibling,path,imported)
            unit['native_binding_reason']=None
            unit['native_preparation_binding']=unit['native']['preparation_binding']
            unit['source_files'].append(file_binding(path));unit['key']=identity({k:v for k,v in unit.items() if k!='key'})
            progress(phase='NATIVE',completed=i+1,total=len(d['units']))
        d['evidence'].extend(file_binding(p) for h,(p,m) in index.items() if any(u.get('preparation_sha256')==h for u in d['units']))
        d['native_registration']=dict(schema='compass.analysis-native-registry/1',sources=len(catalog),source_project_edited=False)
        output.append(sealed({k:v for k,v in d.items() if k!='id'}))
    return output
