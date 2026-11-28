"""Read-only physical secondary surfaces; no capping, repair or mask changes."""
from __future__ import annotations

import math
import numpy as np
from scipy import ndimage
from skimage.measure import marching_cubes, mesh_surface_area
from .core import RouteError


def mesh_metrics(vertices, faces):
    if (vertices.ndim!=2 or vertices.shape[1]!=3 or vertices.dtype!=np.float64
            or faces.ndim!=2 or faces.shape[1]!=3 or faces.dtype!=np.int32
            or not len(vertices) or not len(faces) or not np.isfinite(vertices).all()
            or np.any(faces<0) or np.any(faces>=len(vertices))):raise ValueError('mesh_layout')
    directed=np.concatenate([faces[:,[0,1]],faces[:,[1,2]],faces[:,[2,0]]])
    edges,inverse,counts=np.unique(np.sort(directed,axis=1),axis=0,return_inverse=True,return_counts=True)
    winding=np.bincount(inverse,weights=np.where(directed[:,0]<directed[:,1],1,-1))
    if np.any(counts!=2) or np.any(winding!=0):raise ValueError('mesh_not_closed_or_oriented')
    local=vertices-vertices.mean(axis=0);tri=local[faces]
    signed=float(np.einsum('ij,ij->i',tri[:,0],np.cross(tri[:,1],tri[:,2])).sum()/6)
    area=float(mesh_surface_area(local,faces));volume=abs(signed)
    psi=math.pi**(1/3)*(6*volume)**(2/3)/area if area>0 else float('nan')
    if not(area>0 and volume>0 and math.isfinite(psi) and 0<psi<=1+1e-6):raise ValueError('mesh_metric_invalid')
    return {'area_um2':area,'enclosed_volume_um3':volume,'signed_volume_um3':signed,'sphericity':psi,
            'vertices':len(vertices),'faces':len(faces),'closed_edges':len(edges)}


def build_surface(mask,pitch,complete,*,support=None):
    absent={'area_um2':None,'enclosed_volume_um3':None,'sphericity':None}
    def missing(reason):return dict(absent,state='UNAVAILABLE',reason=reason),None,None
    if not complete:return missing('OBSERVED_BOUNDARY_OR_INVALID_SUPPORT')
    coords=np.argwhere(mask)
    if len(np.unique(coords[:,0]))<3:return missing('LOW_AXIAL_SUPPORT')
    # Every marching-cubes cell samples eight corners: face-neighbour validity
    # alone cannot qualify its diagonal background samples.
    if support is not None:
        stencil=ndimage.binary_dilation(mask,structure=np.ones((3,3,3),bool))
        if np.any(stencil&~support.astype(bool)):return missing('MESH_BACKGROUND_SUPPORT_UNKNOWN')
    lo=coords.min(axis=0)-1;hi=coords.max(axis=0)+2
    if np.any(lo<0) or np.any(hi>mask.shape):return missing('OBSERVED_BOUNDARY_OR_INVALID_SUPPORT')
    patch=mask[tuple(slice(a,b) for a,b in zip(lo,hi))]
    try:
        vertices,faces,_,_=marching_cubes(patch.astype(np.float32),level=.5,spacing=tuple(pitch),
                                         gradient_direction='ascent',allow_degenerate=False)
        vertices=vertices.astype(np.float64);faces=faces.astype(np.int32)
        result=mesh_metrics(vertices,faces)
        result.update(state='OBSERVED_SECONDARY',reason=None,representation='LEVEL_0_5_TRIANGLES_NOT_VOXEL_VOLUME',repaired=False)
        # Coordinates here are relative ZYX sampled centres. Exporter adds the
        # exact source-Z origin and half-pitch; scalar metrics are translation-invariant.
        return result,vertices+(lo+.5)*pitch,faces
    except (ValueError,RuntimeError) as error:
        return dict(absent,state='UNAVAILABLE',reason='INVALID_MESH',detail=str(error)),None,None


def physical_mesh(vertices_zyx,faces,grid):
    origin=np.array(grid['origin_xyz_um'],float)[::-1]
    origin[0]+=grid['context_source_z'][0]*grid['spacing_zyx_um'][0]
    # Reversing ZYX -> XYZ changes handedness; reverse face winding with it.
    return np.ascontiguousarray((vertices_zyx+origin)[:,::-1],dtype=np.float64),np.ascontiguousarray(faces[:,::-1],dtype=np.int32)
