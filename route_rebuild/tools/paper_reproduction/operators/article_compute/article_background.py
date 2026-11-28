"""P10 physical shell measured on the declared native midpoint lattice.

Distance is to the UNION OF LABEL CUBOIDS, not to their centers. EDT's nearest
center is only a bound; a bounded KD query verifies all potentially closer boxes.
The extended native lattice retains theoretical shell outside the observed FOV.
"""
from study_inputs import study_value
import numpy as np
from scipy.spatial import cKDTree
from czi_route.analysis_contracts import require,recipe


def distance_to_cuboids(points,centers,half):
    tree=cKDTree(centers);nearest,index=tree.query(points,k=1);radius=nearest+np.linalg.norm(half)+1e-10;dist=np.empty(len(points))
    for start in range(0,len(points),2048):
        batches=tree.query_ball_point(points[start:start+study_value('article_background.l15c57')],radius[start:start+study_value('article_background.l15c82')])
        for j,ids in enumerate(batches):
            d=np.maximum(np.abs(centers[ids]-points[start+j])-half,0);dist[start+j]=np.sqrt(np.min(np.einsum('ij,ij->i',d,d)))
    return dist

def measure_background(labels,support,grid,row,reader,transfer,all_masks,*,boundary=lambda:None):
    from czi_route.analysis_native import Stats
    r=recipe()['background'];failure=lambda reason,**extra:dict(state='UNSUPPORTED',reason=reason,median=None,MAD=None,coverage=None,**extra)
    if all_masks is None:return failure('REQUIRED_CHANNEL_MASKS_MISSING')
    require(all_masks.shape==labels.shape,'BACKGROUND_GEOMETRY',study_value('article_background.l24c64'))
    pitch=np.array(grid['spacing_zyx_um']);origin=np.array(grid['origin_xyz_um'])[::-1];lo,hi=np.array(row['context']['bbox_xyz_edges_um'])[:,::-1];first_label=np.rint((lo-origin)/pitch).astype(int);last_label=np.rint((hi-origin)/pitch).astype(int);first_label[0]=0;last_label[0]=labels.shape[0];box=tuple(slice(int(a),int(b)) for a,b in zip(first_label,last_label));where=np.argwhere(labels[box]==row['id'])+first_label;absolute=where.copy();absolute[:,0]=np.asarray(grid['context_source_z'])[where[:,0]];centers=origin+(absolute+.5)*pitch;half=pitch/2
    D=float(np.prod(row['context']['dimensions_xyz_um'])**(1/3));sxy=max(pitch[1:]);rin=max(sxy,.1*D);rout=rin+max(2*sxy,.25*D)
    low=centers.min(0)-half-rout;high=centers.max(0)+half+rout;npitch=reader.pitch;norigin=reader.origin[::-1]
    first=np.floor((low-norigin)/npitch-.5).astype(int);last=np.ceil((high-norigin)/npitch-.5).astype(int)
    require(np.prod(last-first+1)<=study_value('article_background.l29c35'),'BACKGROUND_RESOURCE',study_value('article_background.l29c65'))
    from article_distances import shell_distances
    boundary();distances=shell_distances(centers,half,npitch,norigin,first,last,rin,rout,distance_to_cuboids,boundary=boundary)
    yy=np.arange(first[1],last[1]+1);xx=np.arange(first[2],last[2]+1);Y,X=np.meshgrid(yy,xx,indexing='ij');theoretical=usable=0;stats=Stats();context=grid['context_source_z'];cache={}
    for z in range(first[0],last[0]+1):
        boundary()
        if distances is None:
            points=np.stack([np.full(Y.size,z),Y.ravel(),X.ravel()],1);physical=norigin+(points+.5)*npitch;distance=distance_to_cuboids(physical,centers,half).reshape(Y.shape)
        else:distance=distances[z-first[0]]
        shell=(distance>=rin)&(distance<rout);theoretical+=int(shell.sum())
        if z not in context or z not in reader.source_z:continue
        keep=(Y>=0)&(Y<reader.shape[0])&(X>=0)&(X<reader.shape[1])&shell
        if not keep.any():continue
        i=context.index(z);ry=slice(max(0,int(first[1])),min(reader.shape[0],int(last[1])+1));rx=slice(max(0,int(first[2])),min(reader.shape[1],int(last[2])+1));observed=transfer.region(support[i],ry,rx);excluded=transfer.region(all_masks[i],ry,rx);iy=Y[keep];ix=X[keep];valid=(observed[iy-ry.start,ix-rx.start]>=1-1e-9)&(excluded[iy-ry.start,ix-rx.start]<=1e-12)
        raw=reader.plane(z)[iy,ix];valid&=raw<study_value('article_background.l43c46');usable+=int(valid.sum());stats.add(raw,valid.astype(float),z)
    result=stats.result(reader.voxel_volume,reader.unit);coverage=usable/theoretical if theoretical else 0.;common=dict(inner_um=rin,outer_um=rout,theoretical_um3=theoretical*reader.voxel_volume,usable_um3=usable*reader.voxel_volume,coverage=coverage,Neff=result['Neff'],source_Z_count=result['acquired_Z_count'],voxel_convention=r['voxel_convention'],qualification=r['sampling_qualification'],unsegmented_neuropil_exclusion='NOT_ESTABLISHED')
    if coverage<r['coverage_min'] or result['Neff']<r['Neff_min'] or result['acquired_Z_count']<r['source_Z_min']:return dict(state='UNSUPPORTED',reason='BACKGROUND_UNSUPPORTED',median=None,MAD=None,**common)
    b=result['median'];return dict(state='OBSERVED',reason=None,median=b,MAD=stats.mad(b),
                                    range_adu=[result['minimum'],result['maximum']],**common)
