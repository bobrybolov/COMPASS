"""Exact distances to closed label cuboids on a commensurate native lattice.

The closest point of an axis-aligned cuboid has, on every axis, either the
query coordinate or a cuboid edge. When both are on the half-native lattice,
the Euclidean distance transform of the CLOSED occupied cuboids is exact at
native midpoints. Noncommensurate geometry retains the general reference path.
"""
from itertools import product
import numpy as np
from scipy.ndimage import distance_transform_edt


def aligned_distances(centers,half,native_pitch,native_origin,first,last,*,maximum_points=8_000_000,_clip=False):
    centers=np.asarray(centers,float);half=np.asarray(half,float);pitch=np.asarray(native_pitch,float)
    origin=np.asarray(native_origin,float);first=np.asarray(first,int);last=np.asarray(last,int)
    shape=2*(last-first+1)+1
    if np.any(shape<=0) or np.prod(shape)>maximum_points or not len(centers):return None
    step=pitch/2;lower=(centers-half-origin)/step;extent=2*half/step
    indices=np.rint(lower).astype(np.int64);factors=np.rint(extent).astype(np.int64)
    if not np.allclose(centers-half-origin,indices*step,atol=1e-12,rtol=0) or not np.allclose(2*half,factors*step,atol=1e-12,rtol=0) or np.any(factors<1):return None
    if np.prod(factors+1)>1000 or len(centers)*np.prod(factors+1)>50_000_000:return None
    indices-=2*first
    if not _clip and (np.any(indices<0) or np.any(indices+factors>=shape)):return None
    if _clip:
        use=np.all(indices+factors>=0,axis=1)&np.all(indices<shape,axis=1);indices=indices[use]
        if not len(indices):return np.full(tuple(last-first+1),np.inf)
    occupied=np.zeros(tuple(shape),bool)
    for offset in product(*(range(int(n)+1) for n in factors)):
        p=indices+offset
        if _clip:p=p[np.all(p>=0,axis=1)&np.all(p<shape,axis=1)]
        occupied[p[:,0],p[:,1],p[:,2]]=True
    distance=distance_transform_edt(~occupied,sampling=step)
    return distance[1::2,1::2,1::2].copy()


def shell_distances(centers,half,pitch,origin,first,last,rin,rout,reference,*,maximum_points=8_000_000,boundary=lambda:None):
    result=aligned_distances(centers,half,pitch,origin,first,last,maximum_points=maximum_points)
    if result is None:
        # Only membership up to rout is needed. A halo larger than rout keeps
        # every possible nearest point relevant to that decision. Clip occupied
        # cuboids to each halo; this removes mass and cannot invent nearer mass.
        first=np.asarray(first,int);last=np.asarray(last,int);pitch=np.asarray(pitch,float)
        shape=last-first+1;padding=np.ceil(rout/pitch).astype(int)+1
        result=np.empty(tuple(shape),float)
        pending=[(np.zeros(3,int),shape)]
        while pending:
            boundary();offset,end=pending.pop();lo=np.maximum(first,first+offset-padding);hi=np.minimum(last,first+end-1+padding)
            if np.prod(2*(hi-lo+1)+1)>maximum_points:
                lengths=end-offset;axes=np.flatnonzero(lengths>1)
                if not len(axes):return None
                axis=axes[np.argmax(lengths[axes])];mid=(offset[axis]+end[axis])//2
                left=end.copy();left[axis]=mid;right=offset.copy();right[axis]=mid
                pending.extend([(right,end),(offset,left)]);continue
            d=aligned_distances(centers,half,pitch,origin,lo,hi,maximum_points=maximum_points,_clip=True)
            if d is None:return None
            begin=first+offset-lo
            result[tuple(slice(int(a),int(b)) for a,b in zip(offset,end))]=d[tuple(slice(int(a),int(a+n)) for a,n in zip(begin,end-offset))]
    # Preserve the reference decision at floating-point threshold ties. Most
    # points require no general cuboid search; the shell definition is unchanged.
    critical=(np.abs(result-rin)<=1e-10)|(np.abs(result-rout)<=1e-10)
    where=np.argwhere(critical)
    if len(where):
        physical=np.asarray(origin)+(where+np.asarray(first)+.5)*np.asarray(pitch)
        result[tuple(where.T)]=reference(physical,centers,half)
    return result
