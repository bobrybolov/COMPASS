"""Explicit P10 bridge. W/display intensity is never native fluorescence."""
from pathlib import Path
import numpy as np
from .xy_volume_runtime import read
from .remote_contracts import require

def measurement_input(path):
    from .xy_volume_input import stack
    path=Path(path);u,a=read(path,True);require(u['state']=='COMPLETE','XV_PARTIAL_MEASUREMENT','Незавершённое решение не является primary P10 input.')
    g=u['grid'];labels=stack(path.parent/'labels_context.ome.tif',g['shape_zyx']) if g['extent']=='OBSERVED_CONTEXT' else a['labels']
    return labels,a['input']['observation_support'],*_grid_lineage(u)

def _grid_lineage(u):
    g=u['grid'];grid=dict(axes='ZYX',shape_yx=g['shape_zyx'][1:],context_source_z=g['source_z'],core_source_z=[g['source_z'][i] for i in g['core_indices']],spacing_zyx_um=g['spacing_zyx_um'],origin_xyz_um=[0.,0.,0.],coordinate_convention='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF')
    return grid,dict(source_schema=u['schema'],method=u['method'],input_sha256=u['binding']['input_sha256'],profile_sha256=u['binding']['profile_sha256'],extent=g['extent'],calibration_only=u['binding']['calibration_only'],identity='PREDICTED_OBJECTS_NOT_WHOLE_CELLS',biological_n=1)

def measure(path,*,native_raw=None,native_support=None,native=None):
    return _measure(*measurement_input(path),native_raw=native_raw,native_support=native_support,native=native)

def _measure(labels,support,grid,lineage,*,native_raw=None,native_support=None,native=None):
    from .measurement_geometry import measure_geometry
    from .measurement_raw import measure_raw,unavailable
    rows,summary=measure_geometry(labels,support,grid)
    for row in rows:row['fluorescence']=unavailable('NATIVE_RAW_NOT_AVAILABLE')
    transfer=None
    if native_raw is not None:
        require(native and native['role']=='NATIVE_RAW','NATIVE_RAW_AUTHORITY_REQUIRED','Флуоресценция принимается только от отдельного native raw.')
        transfer=measure_raw(labels,support,grid,rows,native_raw,native_support,native)
    return dict(schema='compass.xy-volume-measurements/1',lineage=lineage,objects=rows,geometry=summary,native_fluorescence=transfer,voxel_occupancy_is_measured_tissue=False,scientific_qualification=False)

def formats(value):
    import csv,html,io
    result=value['measurements'];out=io.StringIO();writer=csv.writer(out,lineterminator='\n')
    header=['global_id','core_voxels','core_occupancy_um3','context_occupancy_um3','observed_complete','anchor_in_core','flags','native_raw_mean','native_raw_reason'];writer.writerow(header);cells=[]
    for row in result['objects']:
        fields=[row['id'],row['core']['voxel_count'],row['core']['volume_um3'],row['context']['volume_um3'],row['observed_complete'],row['anchor_in_core'],';'.join(row['flags']),None,'NATIVE_RAW_NOT_AVAILABLE'];writer.writerow(fields)
        cells.append('<tr>'+''.join('<td>'+html.escape(str(x) if x is not None else '—')+'</td>' for x in fields[:7])+'</tr>')
    g=result['geometry'];source=value['source']
    page='<h2>Измерения объёма из XY</h2><p>'+html.escape(source['scene_id']+' · '+source['target']+' · '+source['mode']+' · '+source['method'])+'</p>'
    page+='<p>Объекты: '+str(g['N_intersect'])+'; касаются границы наблюдения: '+str(g['N_censored'])+'. Объём маски в core: '+format(g['V_mask_core_um3'],'.6g')+' мкм³. Область: '+html.escape(result['lineage']['extent'])+'.</p>'
    page+='<p>Это voxel occupancy предсказанных объектов, не объём ткани и не число целых клеток. Biological n=1. Нативная флуоресценция недоступна: W не заменяет raw. Guard и научная квалификация не установлены.</p>'
    page+='<table border="1" cellpadding="5"><tr>'+''.join('<th>'+x+'</th>' for x in ('Global ID','Voxels core','Core, мкм³','Контекст, мкм³','Полный','Anchor core','Флаги'))+'</tr>'+''.join(cells)+'</table>'
    return {'objects.csv':out.getvalue(),'report.html':'<!doctype html><html><meta charset="utf-8"><body>'+page+'</body></html>'}

def export(path,destination):
    """Portable P10 packet: original mask bytes, small provenance, derived values.

    No W, GT or model weights are duplicated. Opening never starts inference.
    """
    import shutil
    from .core import atomic_json,file_hash
    path=Path(path);u=read(path);require(u['state']=='COMPLETE','XV_PARTIAL_MEASUREMENT','Нужен завершённый объём.')
    names=['unit.json','commit.json','labels_core.ome.tif','observation_support.ome.tif','input/observation_support.ome.tif']
    if u['grid']['extent']=='OBSERVED_CONTEXT':names.append('labels_context.ome.tif')
    destination=Path(destination);destination.parent.mkdir(parents=True,exist_ok=True)
    require(shutil.disk_usage(destination.parent).free>=sum((path.parent/n).stat().st_size for n in names)*2+64*1024**2,'XV_DISK','Недостаточно места для проверяемого экспорта измерений.')
    destination.mkdir(exist_ok=False)
    for name in names:
        target=destination/'source'/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path.parent/name,target)
    source={k:u[k] for k in ('project_id','scene_id','target','mode','method','role','environment_kind')};source['unit_sha256']=file_hash(path)
    value=dict(schema='compass.xy-volume-measurement-export/1',source=source,measurements=_packet_measurement(destination,u))
    atomic_json(destination/'report.json',value)
    for name,text in formats(value).items():(destination/name).write_text(text)
    names=['source/'+n for n in names]+['report.json','report.html','objects.csv']
    atomic_json(destination/'measurement-commit.json',dict(schema=value['schema'],files={n:file_hash(destination/n) for n in names}))
    read_export(destination/'report.json');return destination/'report.json'

def _packet_measurement(folder,u):
    import numpy as np
    from .xy_volume_input import stack,grid
    from .xy_volume_runtime import checked
    folder=Path(folder);g=u['grid'];require(u['state']=='COMPLETE' and g==grid(g['shape_zyx'],g['source_z'],g['spacing_zyx_um'],g['core_indices']),'XV_MEASUREMENT_INPUT','Неизвестная сетка/состояние измерений.')
    core_shape=[len(g['core_indices']),*g['shape_zyx'][1:]]
    core=stack(checked(folder/'source','labels_core.ome.tif',u['files']['labels_core.ome.tif']),core_shape)
    support=stack(checked(folder/'source','input/observation_support.ome.tif',u['files']['input/observation_support.ome.tif']),g['shape_zyx'])
    labels=stack(checked(folder/'source','labels_context.ome.tif',u['files']['labels_context.ome.tif']),g['shape_zyx']) if g['extent']=='OBSERVED_CONTEXT' else core
    core_support=stack(checked(folder/'source','observation_support.ome.tif',u['files']['observation_support.ome.tif']),core_shape)
    require(labels.dtype==np.uint32 and np.array_equal(labels[g['core_indices']],core) and np.all(support==1) and np.array_equal(support[g['core_indices']],core_support),'XV_MEASUREMENT_INPUT','Изменены core/context labels или acquired support.')
    result=_measure(labels,support,*_grid_lineage(u));require(result['geometry']['N_intersect']==u['object_count_core'],'XV_MEASUREMENT_INPUT','Число ID не совпало с исходным объёмом.');return result

def read_export(path):
    from .remote_contracts import read_json
    from .core import file_hash
    from .xy_volume_runtime import checked
    from .measurement_contract import compare
    path=Path(path);root=path.parent;value=read_json(path);commit=read_json(root/'measurement-commit.json')
    require(value['schema']==commit['schema']=='compass.xy-volume-measurement-export/1','XV_MEASUREMENT_CHANGED','Неизвестный пакет измерений.')
    for name,h in commit['files'].items():checked(root,name,h)
    u=read_json(root/'source/unit.json');expected=['unit.json','commit.json','labels_core.ome.tif','observation_support.ome.tif','input/observation_support.ome.tif']
    if u['grid']['extent']=='OBSERVED_CONTEXT':expected.append('labels_context.ome.tif')
    require(set(commit['files'])=={'report.json','report.html','objects.csv',*['source/'+n for n in expected]} and read_json(root/'source/commit.json')==dict(schema=u['schema'],sha256=file_hash(root/'source/unit.json')),'XV_MEASUREMENT_CHANGED','Нет frozen исходной маски.')
    source={k:u[k] for k in ('project_id','scene_id','target','mode','method','role','environment_kind')};source['unit_sha256']=file_hash(root/'source/unit.json')
    require(value['source']==source and compare(_packet_measurement(root,u),value['measurements']) and all((root/name).read_bytes()==text.encode() for name,text in formats(value).items()),'XV_MEASUREMENT_CHANGED','Измерения/экспорт не воспроизводятся из неизменённых масок.')
    return value
