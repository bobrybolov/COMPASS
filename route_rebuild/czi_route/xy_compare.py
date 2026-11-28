"""Read-only same-grid comparisons. Completed 3D masks are only sliced here."""
from pathlib import Path
import numpy as np
import tifffile
from .core import atomic_json,file_hash
from .remote_contracts import require,digest,read_json
from .remote_receive import safe_path
from .xy_data import components
from .xy_metrics import evaluate

def preview(root,row):
    p=safe_path(root,row['relative_directory']+'/preview.npz')
    require(file_hash(p)==row['files']['preview.npz'],'XY_PREVIEW_CHANGED','Изменился принятый просмотр.')
    with np.load(p,allow_pickle=False) as a:return {k:a[k] for k in a.files}

def same_grid(left,right):
    a,b=left[1],right[1]
    require(a['scene_id']==b['scene_id'] and a['target']==b['target'] and a['geometry']==b['geometry']
        and a['environment_kind']==b['environment_kind'] and a['binding']['profile_sha256']==b['binding']['profile_sha256'],
        'XY_COMPARE_GRID','Нужны те же сцена,канал,W,GT,source Z и XY профиль.')
    x,y=preview(*left),preview(*right)
    require(all(np.array_equal(x[k],y[k]) for k in ('image','truth','support')),'XY_COMPARE_GRID','Сравниваемые W/GT/support отличаются.')

def project_3d(root,row,acceptance):
    from .operation_return import reopen
    from .full_route_data import save_npz
    value,received=reopen(acceptance)
    require(value['environment_kind']==row['environment_kind'],'XY_COMPARE_ENVIRONMENT','Разные типы данных.')
    matches=[p for p in value.get('predictions',[]) if p['scene_id']==row['scene_id'] and p['target']==row['target']
        and p.get('arm_id') in (None,'C_FT3ORI_PREPARED')]
    require(len(matches)==1,'XY_3D_NOT_READY','Нет одного завершённого prepared3D результата той же сцены/канала.')
    p=matches[0];grid=p['grid'];g=row['geometry'];reference=preview(root,row)
    require(grid['core_source_z']==g['source_z'] and grid['spacing_zyx_um']==g['spacing_zyx_um']
        and grid['shape_yx']==list(reference['image'].shape[1:]),'XY_COMPARE_GRID','Сетка3D и acquired XY различается.')
    manifest=read_json(safe_path(received,p['manifest_file']))
    comparison=manifest['binding'].get('comparison',{})
    plan=read_json(Path(root)/'launch-plan.json')
    require(comparison.get('project_id')==plan['project_id'] and comparison.get('scope')=='CHECK'
        and (comparison.get('GT') or {}).get('snapshot_sha256')==g['GT_snapshot_sha256'],
        'XY_COMPARE_GT','Нужен CHECK3D того же проекта и GT snapshot.')
    # The committed model input proves that preprocessing is identical, not just its label.
    input_path=safe_path(received,str(Path(p['manifest_file']).parent/'model_input.ome.tif'))
    require(input_path.is_file() and file_hash(input_path)==manifest['files'].get('model_input.ome.tif'),
        'XY_3D_INPUT_UNAVAILABLE','Нет hash-проверенного фактического3D model input для сопоставления W.')
    indices=[grid['context_source_z'].index(z) for z in g['source_z']]
    image=tifffile.imread(input_path)[indices]
    require(np.array_equal(image,reference['image']),'XY_COMPARE_W','Фактические обработанные/нормализованные входы различаются.')
    labels=np.stack([components(a)[0] for a in tifffile.imread(safe_path(received,p['core_file']))])
    key=digest(dict(core=p['core_sha256'],GT=g['GT_snapshot_sha256'],profile=row['binding']['profile_sha256']))
    destination=Path(root)/'comparisons/3d'/key;destination.mkdir(parents=True,exist_ok=True)
    save_npz(destination/'preview.npz',dict(reference,labels=labels))
    result=dict(row,variant='PROJECTED_3D',metrics=evaluate(reference['truth'],labels,reference['support'],g['spacing_zyx_um'][1:]),
        files={'preview.npz':file_hash(destination/'preview.npz')},relative_directory=str(destination.relative_to(root)),
        original_3D_core_sha256=p['core_sha256'],space='ACQUIRED_CORE_XY_2D',source_3D_AP_unchanged=True)
    atomic_json(destination/'result.json',result);return result
