"""Exact native midpoint distance to the union of congruent physical label cuboids."""
import numpy as np

def shell_distances(centers, half, pitch, origin, first, last, rin, rout, reference, *, boundary=lambda:None):
    axes=[origin[i]+(np.arange(first[i],last[i]+1)+.5)*pitch[i] for i in range(3)]
    z,y,x=axes
    result=np.full((len(z),len(y),len(x)),np.inf)
    # For a given label (z,y) the nearest x centre also defines the nearest
    # closed x interval. Minimize over all occupied label rows, then planes.
    for lz in np.unique(centers[:,0]):
        boundary()
        plane=centers[centers[:,0]==lz]
        dz=np.maximum(np.abs(z-lz)-half[0],0.)
        use_z=np.flatnonzero(dz<=rout+1e-10)
        if not len(use_z):continue
        xy=np.full((len(y),len(x)),np.inf)
        for ly in np.unique(plane[:,1]):
            xs=np.sort(plane[plane[:,1]==ly,2])
            right=np.searchsorted(xs,x)
            closest=np.minimum(np.abs(x-xs[np.minimum(right,len(xs)-1)]),np.abs(x-xs[np.maximum(right-1,0)]))
            dx=np.maximum(closest-half[2],0)
            dy=np.maximum(np.abs(y-ly)-half[1],0.)
            use_y=np.flatnonzero(dy<=rout+1e-10)
            if len(use_y):
                xy[use_y]=np.minimum(xy[use_y],dy[use_y,None]**2+dx[None,:]**2)
        result[use_z]=np.minimum(result[use_z],dz[use_z,None,None]**2+xy[None,:,:])
    np.sqrt(result,out=result)
    ties=np.argwhere((np.abs(result-rin)<=1e-10)|(np.abs(result-rout)<=1e-10))
    # Evaluate threshold ties with the same component order and Euclidean norm
    # as the original predicate. Group by query plane and nearest occupied x
    # for each label row, so ties also stay bounded for large objects.
    for q in np.unique(ties[:,0]):
        sub=ties[ties[:,0]==q]; Y=y[sub[:,1]]; X=x[sub[:,2]]
        best=np.full(len(sub),np.inf); Z=z[q]
        for lz in np.unique(centers[:,0]):
            dz=max(0.,abs(Z-lz)-half[0])
            if dz>rout+1e-10:continue
            plane=centers[centers[:,0]==lz]
            for ly in np.unique(plane[:,1]):
                dy=np.maximum(np.abs(Y-ly)-half[1],0.); use=dy<=rout+1e-10
                if not use.any():continue
                xs=np.sort(plane[plane[:,1]==ly,2]); right=np.searchsorted(xs,X[use])
                dx=np.maximum(np.minimum(np.abs(X[use]-xs[np.minimum(right,len(xs)-1)]),
                                         np.abs(X[use]-xs[np.maximum(right-1,0)]))-half[2],0.)
                v=np.column_stack([np.full(len(dx),dz),dy[use],dx])
                best[use]=np.minimum(best[use],np.einsum('ij,ij->i',v,v))
        result[tuple(sub.T)]=np.sqrt(best)
    return result
