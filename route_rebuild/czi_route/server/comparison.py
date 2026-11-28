"""Exact A/B/C wrapper around the existing P09 and P14 numerical kernels."""
import copy
from pathlib import Path
import numpy as np
from ..core import atomic_json,file_hash
from ..remote_contracts import read_json,digest,require
from ..comparison_contracts import validate_unit
from .. import remote_prediction

def execute(ctx):
    args=ctx.request['request'];synthetic=ctx.request['environment_kind']=='SYNTHETIC'
    validate_unit(args,synthetic=synthetic);a,c=args['application'],args['comparison'];ctx.boundary()
    if synthetic:
        from ..comparison_synthetic import arrays
        from ..orthogonal_fields import ADAPTIVE,make_plan
        image,labels,truth,raw,grid,native=arrays(args)
        plan=make_plan(list(image.shape),grid['spacing_zyx_um'],ADAPTIVE,dict(source_role='CALIBRATION',frozen_before_CHECK=True,D_y_um=16.,D_x_um=16.))
        binding=dict(scene_id=a['scene_id'],target=a['target'],comparison=c,source_hash=ctx.request['source_hash'],fixture='ANALYTIC_NOT_CPSAM')
        unit=dict(key=digest(binding),binding=binding,grid=grid,route_plan=plan,role=a['role'],data_kind='SYNTHETIC_DEMONSTRATION')
        dest=ctx.folder/'prediction'
        predicted=remote_prediction.verify(dest,unit) if dest.exists() else remote_prediction.publish(dest,unit,image,labels,np.zeros((3,*image.shape),np.float32),image,dict(scope='SYNTHETIC_ANALYTIC'),dict(GPU_executed=False,full_CPSAM_executed=False))
        gt_support=np.ones(truth.shape,np.uint8);raw_support=np.ones(raw.shape,np.uint8)
    else:
        from .application import execute as apply
        if a['role'] in ('CHECK','CHECK_DEVELOPMENT'):
            exposure=ctx.folder/'check-exposure.json';bound=dict(schema='compass.check-exposure/1',comparison=c,scene_id=a['scene_id'],target=a['target'],checkpoint_sha256=a['checkpoint_sha256'],profile_sha256=a['profile_sha256'],state='INFERENCE_ATTEMPT',CHECK_tuning=False)
            if exposure.exists():require(read_json(exposure)==bound,'ABC_EXPOSURE_CHANGED','Изменилась история CHECK exposure.')
            else:atomic_json(exposure,bound)
        # A separate proxy preserves the immutable wrapper and the unit identity.
        proxy=copy.copy(ctx);proxy.request=dict(ctx.request,request=a)
        result=apply(proxy,_comparison=c);predicted=result['prediction'];grid=a['grid'];dest=ctx.folder/'prediction'
        labels=__import__('tifffile').imread(dest/'labels_context.ome.tif');truth=gt_support=raw=raw_support=native=None
        gt=c.get('GT') or {}
        if gt.get('file'):
            p=ctx.file(gt['file']);require(file_hash(p)==gt['sha256'],'ABC_GT_CHANGED','Изменилась frozen GT.')
            with np.load(p,allow_pickle=False) as f:truth,gt_support=f['truth'],f['support']
        rd=c.get('raw') or {}
        if rd.get('file'):
            p=ctx.file(rd['file']);require(file_hash(p)==rd['sha256'],'ABC_RAW_CHANGED','Изменился native raw.')
            with np.load(p,allow_pickle=False) as f:raw,raw_support=f['raw'],f['support']
            native=rd['native']
    ctx.boundary();support=np.ones(labels.shape,np.uint8);indices=[grid['context_source_z'].index(z) for z in grid['core_source_z']]
    from ..transfer_metrics import volume_metrics
    metrics=volume_metrics(truth,labels[indices],gt_support,grid['spacing_zyx_um']) if truth is not None else None
    from ..measurement_geometry import measure_geometry
    from ..measurement_raw import measure_raw,unavailable
    objects,geometry=measure_geometry(labels,support,grid)
    if raw is not None:
        try:fluorescence=measure_raw(labels,support,grid,objects,raw,raw_support,native)
        except Exception as e:
            # A raw limit cannot invalidate the already committed mask or geometry.
            fluorescence=unavailable(getattr(e,'code',type(e).__name__))
    else:fluorescence=unavailable('NATIVE_RAW_UNAVAILABLE')
    if fluorescence['state']=='UNAVAILABLE':
        for obj in objects:obj['fluorescence']=unavailable(fluorescence['reason'])
    from ..full_route_data import save_npz
    if not synthetic:image=__import__('tifffile').imread(dest/'model_input.ome.tif')
    preview=dict(image=image[indices],support=support[indices])
    if truth is not None:preview.update(truth=truth,truth_support=gt_support)
    save_npz(ctx.folder/'comparison-preview.npz',preview)
    measurement=dict(schema='compass.comparison-measurement/1',binding=predicted['binding'],grid=grid,objects=objects,geometry=geometry,fluorescence=fluorescence,scientific_qualification=False)
    atomic_json(ctx.folder/'measurement.json',measurement)
    value=dict(schema='compass.comparison-unit-result/1',scene_id=a['scene_id'],target=a['target'],arm_id=c['arm_id'],scope=c['scope'],comparison=c,prediction=predicted,metrics=metrics,
        metrics_reason=None if metrics is not None else (c.get('GT') or {}).get('unavailable','GT_NOT_IN_SCOPE'),measurement=dict(geometry=geometry,fluorescence=fluorescence),models=[],scientific_qualification=False,environment_kind=ctx.request['environment_kind'],full_CPSAM_executed=not synthetic)
    atomic_json(ctx.folder/'unit-report.json',value);ctx.checkpoint(dict(stage='ABC_METRICS_COMMITTED',completed=1,total=1));ctx.progress(stage='ABC_COMPLETE',completed=1,total=1,target=a['target'],arm_id=c['arm_id'])
    extra=[ctx.folder/n for n in ('unit-report.json','measurement.json','comparison-preview.npz','check-exposure.json') if (ctx.folder/n).is_file()]
    return dict(value,output_files=[ctx.output(p) for p in sorted(dest.iterdir()) if p.is_file()]+[ctx.output(p) for p in extra])
