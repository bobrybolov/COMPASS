"""Numerical readback of accepted masks, never RAW, W, logits or inference."""
from __future__ import annotations

import math
import numpy as np
import tifffile

from .analysis_contracts import require
from .analysis_anatomical_qc_contracts import grid_facts
from .analysis_anatomical_qc_inputs import lattice_rows
from .analysis_received import recover_support


def _stack(store,ref,shape,dtype,boundary):
    boundary()
    with store.open(ref['file']) as stream,tifffile.TiffFile(stream) as tf:
        require(len(tf.series)==1 and tf.series[0].shape in (tuple(shape),tuple(shape[1:]) if shape[0]==1 else tuple(shape))
                and tf.series[0].dtype==np.dtype(dtype),'AQ03_MASK_GEOMETRY','TIFF не соответствует закреплённой физической сетке.')
        a=tf.series[0].asarray()
    return a[None] if a.ndim==2 else a


def _unit_geometry(context,store,unit,boundary):
    cache=context.setdefault('geometry_cache',{});key=unit['source_unit_key']
    if key in cache:return cache[key]
    m=unit['mask'];g=m['grid'];facts=grid_facts(g)
    shape=(len(g['context_source_z']),*g['shape_yx']);inds=facts['relative_core'];core_shape=(len(inds),*g['shape_yx'])
    maximum=min(134217728,int(context['report']['source_plan']['resources']['RAM_MiB']*1024**2)//48)
    require(math.prod(shape)<=maximum,'AQ03_MASK_GEOMETRY','Сетка маски превышает бюджет RAM проверки.')
    labels=_stack(store,m['source_bindings']['labels'],shape,np.uint32,boundary)
    core=_stack(store,m['members']['labels_core.ome.tif'],core_shape,np.uint32,boundary)
    observed=_stack(store,m['members']['observation_support.ome.tif'],core_shape,np.uint8,boundary)
    if m['source_bindings'].get('support'):
        support=_stack(store,m['source_bindings']['support'],shape,np.uint8,boundary)
    elif m.get('support_recovery'):support=recover_support(m['support_recovery'])
    elif shape==core_shape:support=observed
    else:raise ValueError('missing context support proof')
    require(np.array_equal(labels[inds],core) and np.array_equal(support[inds],observed),
            'AQ03_MASK_GEOMETRY','Маски CORE и CONTEXT или опора не согласованы.')
    rows,geometry=lattice_rows(labels,support,g,max_voxels=maximum,boundary=boundary)
    # Reconcile the immutable original committed measurement counts, then
    # use the AQ01 anchor definition (including zero-intersection anchors).
    source=next(r for r in context['report']['units'] if r['key']==key)
    n_intersect=sum(r['core']['voxel_count']>0 for r in rows);volume=geometry['observed_voxels']*facts['voxel_um3']
    require(source['N']==n_intersect and math.isclose(source['volume_um3'],volume,rel_tol=1e-11,abs_tol=1e-8),
            'AQ03_MASK_GEOMETRY','Сохранённый Analysis не совпадает с геометрией масок.')
    result=dict(N=sum(r['anchor_in_core'] for r in rows),V_um3=volume,geometry=geometry,
                objects={r['id']:dict(anchor_xyz_um=r['context']['anchor_xyz_um'],anchor_in_core=r['anchor_in_core'],
                    observed_complete=r['observed_complete'],context_voxels=r['context']['voxel_count'],
                    core_voxels=r['core']['voxel_count'],occupied_source_z=r['context']['occupied_source_z']) for r in rows})
    cache[key]=result;return result


def verify_overlay_geometry(context,store,walk,accounting,evidence,boundary):
    """On an exact base, reject a resealed but false count or object geometry."""
    by={u['source_unit_key']:u for s in walk['scenes'] for u in s['units']}
    for row in accounting['rows']:
        boundary()
        if row['state'] not in ('OBSERVED','VALID_EMPTY'):continue
        u=by[row['unit_key']];g=_unit_geometry(context,store,u,boundary)
        require(row['N']==g['N'] and math.isclose(row['V_um3'],g['V_um3'],rel_tol=1e-11,abs_tol=1e-8),
                'AQ03_MASK_GEOMETRY','Поканальная сводка не совпадает с принятыми масками.')
        if row['target']==walk['diagnostic_target']:
            e=evidence[row['scene_id']]
            require(e['geometry']==g['geometry'] and {r['id'] for r in e['objects']}==set(g['objects']),
                    'AQ03_MASK_GEOMETRY','Доказательство не совпадает с ID и геометрией исходной маски.')
            for r in e['objects']:
                expected=g['objects'][r['id']]
                require(all(r[k]==expected[k] for k in expected if k!='anchor_xyz_um')
                        and np.allclose(r['anchor_xyz_um'],expected['anchor_xyz_um'],rtol=1e-12,atol=1e-9),
                        'AQ03_MASK_GEOMETRY','Доказательство не совпадает с ID и геометрией исходной маски.')
