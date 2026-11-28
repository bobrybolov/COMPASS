"""Bounded per-object calibrated geometry; old P10 kernels keep their definitions."""
import numpy as np
from scipy import ndimage
from .measurement_geometry import _shape
from .measurement_mesh import build_surface
from .analysis_contracts import require

def validate(labels,support,grid,max_voxels=134217728):
    p=np.asarray(grid.get('spacing_zyx_um',[]),float);o=np.asarray(grid.get('origin_xyz_um',[]),float);z=grid.get('context_source_z',[]);c=grid.get('core_source_z',[])
    require(labels.ndim==3 and labels.dtype==np.uint32 and support.shape==labels.shape and labels.size<=max_voxels and np.isin(support,[0,1]).all() and not np.any(labels[support==0]),'ANALYSIS_GEOMETRY','Нужны uint32 ZYX и известный support в пределах RAM-профиля.')
    require(p.shape==(3,) and o.shape==(3,) and np.isfinite(p).all() and np.isfinite(o).all() and (p>0).all() and grid.get('axes')=='ZYX' and grid.get('coordinate_convention')=='VOXEL_EDGE_ORIGIN_CENTER_PLUS_HALF' and list(labels.shape[1:])==grid.get('shape_yx'),'ANALYSIS_GEOMETRY','Неизвестны физические координаты.')
    require(len(z)==len(labels) and z and all(type(q) is int and q>=0 for q in z+c) and z==list(range(z[0],z[0]+len(z))) and c and c==list(range(c[0],c[0]+len(c))) and set(c)<=set(z),'ANALYSIS_SOURCE_Z','Нужны точные acquired source Z без интерполяции.')
    inds=[z.index(q) for q in c];require(np.any(support[inds]),'ANALYSIS_NO_SUPPORT','Ненаблюдаемая область не является пустой маской.')
    return p,o,inds

def measure(labels,support,grid,*,max_voxels=134217728,max_mesh_voxels=2000000):
    p,o,inds=validate(labels,support,grid,max_voxels);vv=float(np.prod(p));core=labels[inds];ids=np.unique(core);ids=ids[ids!=0]
    # find_objects cannot index sparse uint32 IDs; compact only for this diagnostic map.
    all_ids=np.unique(labels);compact=np.empty(labels.shape,np.int32)
    for i in range(len(labels)):compact[i]=np.searchsorted(all_ids,labels[i]).astype(np.int32)
    boxes=ndimage.find_objects(compact)
    valid=support.astype(bool);edge=~ndimage.binary_erosion(valid,structure=ndimage.generate_binary_structure(3,1),border_value=0)
    rows=[];lo=np.array([o[0],o[1],o[2]+grid['core_source_z'][0]*p[0]]);hi=lo+np.array([core.shape[2]*p[2],core.shape[1]*p[1],len(inds)*p[0]])
    for value in ids:
        index=int(np.searchsorted(all_ids,value));bbox=boxes[index-1] if all_ids[0]==0 else None
        if bbox is None:
            positions=np.nonzero(labels==value);bbox=tuple(slice(int(x.min()),int(x.max())+1) for x in positions)
        expanded=tuple(slice(max(0,s.start-1),min(n,s.stop+1)) for s,n in zip(bbox,labels.shape));mask=labels[expanded]==value
        crop_origin=o.copy();crop_origin[0]+=expanded[2].start*p[2];crop_origin[1]+=expanded[1].start*p[1]
        zs=grid['context_source_z'][expanded[0].start:expanded[0].stop];context=_shape(mask,p,crop_origin[::-1],zs)
        cz0=max(bbox[0].start,inds[0]);cz1=min(bbox[0].stop,inds[-1]+1);cy,cx=bbox[1:];cm=labels[cz0:cz1,cy,cx]==value;co=o.copy();co[0]+=cx.start*p[2];co[1]+=cy.start*p[1];cr=_shape(cm,p,co[::-1],grid['context_source_z'][cz0:cz1])
        complete=not bool(np.any(mask & edge[expanded]));anchor=np.array(context['anchor_xyz_um']);inside=bool(np.all(anchor>=lo) and np.all(anchor<hi))
        components,n=ndimage.label(mask,structure=ndimage.generate_binary_structure(3,1));sizes=np.bincount(components.ravel())[1:];largest=float(sizes.max()/mask.sum()) if len(sizes) else None
        flags=[]
        if not complete:flags.append('OBSERVED_BOUNDARY_OR_INVALID_SUPPORT')
        if len(context['occupied_source_z'])<3:flags.append('LOW_AXIAL_SUPPORT')
        if p[0]>min(p[1:]):flags.append('COARSE_AXIAL_SAMPLING')
        if cz0==inds[0] and np.any(cm[0]) or cz1==inds[-1]+1 and np.any(cm[-1]):flags.append('CORE_BOUNDARY_CONTACT_NOT_CONTEXT_TRUNCATION')
        surface=build_surface(mask,p,complete,support=valid[expanded])[0] if mask.size<=max_mesh_voxels else dict(area_um2=None,sphericity=None,reason='SURFACE_RESOURCE_BUDGET')
        rows.append(dict(id=int(value),context=context,core=cr,observed_complete=complete,anchor_in_core=inside,flags=flags,surface=surface,QC_components_6=int(n),largest_component_fraction_6=largest))
    full=float(np.count_nonzero(support[inds])*vv);occupied=float(np.count_nonzero(core)*vv)
    return rows,dict(N_intersect=len(rows),N_anchor=sum(r['anchor_in_core'] for r in rows),N_censored=sum(not r['observed_complete'] for r in rows),V_full_um3=full,V_mask_core_um3=occupied,V_complement_core_um3=full-occupied,valid_empty=not rows,nominal_core_z_support_um=len(inds)*float(p[0]),first_last_core_center_span_um=(len(inds)-1)*float(p[0]),count_scope='FIELD_INSTANCE',component_connectivity=26,QC_component_connectivity=6,biological_n=1)
