"""Calibrated, voxel-edge domains and per-ID 3D mask associations on an F02 field."""
from itertools import combinations
import math

import numpy as np

from . import analysis_domains as domains, analysis_field_geometry as F
from .analysis_contracts import require
from .article_domain_math import DONORS, key, row, check_partition
from .core import TARGETS
from .measurement_guard import frame, point_inside
from .experiment_check_geometry import common_frame


def core_box(grid):
    pitch = np.array(grid['spacing_zyx_um'])[::-1]
    origin = np.array(grid['origin_xyz_um'])
    lo = origin + [0,0,grid['core_source_z'][0]*pitch[2]]
    hi = origin + np.array([*grid['shape_yx'][::-1],grid['core_source_z'][-1]+1])*pitch
    return dict(lower_xyz_um=lo.tolist(), upper_xyz_um=hi.tolist(), empty=False)


def acquisition_frame(unit, guard):
    """The frozen directional rectangle precedes intersection with the measured support."""
    if not guard or unit['registration'] != 'VERIFIED_SAME_SOURCE_SCENE_AXES':
        return None
    g=unit['grid']
    z=g['context_source_z']
    if any(not seq or seq[-1]-seq[0]+1 != len(seq) for seq in (z,g['core_source_z'])):
        return None
    dims=guard['D95_xyz_um'].get(unit['target'])
    if dims is None or unit['native_pitch'] is None or unit['uncertainty'] is None:
        return None
    p=np.asarray(g['spacing_zyx_um'])[::-1]
    n=np.asarray(unit['native_pitch'])[::-1]
    e=np.asarray(unit['uncertainty'])
    require(n.shape==e.shape==(3,) and np.isfinite([n,e]).all() and (n>0).all() and (e>=0).all(),
            'GUARD_TRANSFORM')
    margin=(np.asarray(dims)+np.maximum(p,n))*.5+e
    return frame(g,(len(z),*g['shape_yx']),margin)


def regions(grid, frames, target):
    core = core_box(grid)
    common = common_frame([core, *frames.values()]) if all(frames.get(t) for t in TARGETS) else None
    own = domains.intersect([core, frames[target]]) if frames.get(target) else None
    return dict(D=core, I=common, E=common, IC=own, EC=own, I_FRAME=common, IC_FRAME=own)


def depth(grid, box=None):
    z = np.asarray(grid['core_source_z'])
    pitch = grid['spacing_zyx_um'][0]
    if box is None:
        return float(len(z)*pitch)
    if box['empty']:
        return None
    starts = grid['origin_xyz_um'][2]+z*pitch
    return float(np.clip(np.minimum(starts+pitch,box['upper_xyz_um'][2])-
                         np.maximum(starts,box['lower_xyz_um'][2]),0,pitch).sum())


def weights(grid, shape, box, region):
    if not box:
        return None
    w = domains.weights(grid,shape,box)
    if region in ('E','EC'):
        w = 1.-w
    core = np.isin(grid['context_source_z'],grid['core_source_z'])
    w[~core] = 0
    return w


def member(obj, box, region):
    inside = point_inside(obj['anchor'],box)
    return not inside if region in ('E','EC') else inside


def objects(channel, recorded):
    if channel.labels is None:
        return recorded
    grid = channel.grid
    # Compact foreground IDs only. Preserve original uint32 IDs including sparse high IDs.
    zz,yy,xx = np.nonzero(channel.labels)
    ids, inverse = np.unique(channel.labels[zz,yy,xx],return_inverse=True)
    if not len(ids):
        require(not recorded, 'ARTICLE_ANCHOR_MISMATCH')
        return []
    cz = np.asarray(grid['context_source_z'])[zz]
    coords = (xx,yy,cz)
    pitch = np.asarray(grid['spacing_zyx_um'])[::-1]
    origin = np.asarray(grid['origin_xyz_um'])
    count = np.bincount(inverse)
    bounds = []
    centre = []
    for a in coords:
        low = np.full(len(ids),int(a.max())+1)
        high = np.zeros(len(ids),dtype=int)
        np.minimum.at(low,inverse,a)
        np.maximum.at(high,inverse,a)
        bounds.append((low+high+1)*.5)
        centre.append(np.bincount(inverse,weights=a)/count+.5)
    anchor = origin+np.stack(bounds,axis=1)*pitch
    centroids = origin+np.stack(centre,axis=1)*pitch
    valid = channel.observed
    # Six face neighbours including physically missing Z slabs.
    surround = np.ones(zz.size,bool)
    zplanes = np.asarray(grid['context_source_z'])
    for dz,dy,dx in ((1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1)):
        z,y,x = zz+dz,yy+dy,xx+dx
        ok = (z>=0)&(y>=0)&(x>=0)&(z<valid.shape[0])&(y<valid.shape[1])&(x<valid.shape[2])
        idx = np.flatnonzero(ok)
        ok[idx] &= valid[z[idx],y[idx],x[idx]] & (zplanes[z[idx]]==cz[idx]+dz)
        surround &= ok
    edge = np.bincount(inverse[~surround],minlength=len(ids))>0
    if (np.diff(zplanes)>1).any() and len(ids):
        starts=np.full(len(ids),len(zplanes),int)
        ends=np.zeros(len(ids),int)
        np.minimum.at(starts,inverse,zz)
        np.maximum.at(ends,inverse,zz)
        edge |= zplanes[ends]-zplanes[starts] != ends-starts
    cached = {o['id']:o for o in recorded or []}
    require(set(cached)<=set(map(int,ids)), 'ARTICLE_ANCHOR_MISMATCH')
    result = []
    for i,label in enumerate(ids):
        old = cached.get(int(label))
        a = anchor[i].tolist()
        if old:
            require(np.allclose(a,old['anchor'],rtol=0,atol=1e-8),'ARTICLE_ANCHOR_MISMATCH')
            a = old['anchor']  # preserve the recorded side at a floating-point voxel face
        result.append(dict(id=int(label),anchor=a,centroid=centroids[i].tolist(),complete=not bool(edge[i]),
                           source_key=old.get('source_key') if old else None))
    return result


def paired(a,b,weight,voxel,ta,tb,region):
    """On a common observed region, exact single-ID volumes are the denominators."""
    def volumes(values):
        used=(values>0)&(weight>0)
        ids,inv=np.unique(values[used],return_inverse=True)
        return dict(zip(map(int,ids),np.bincount(inv,weights=weight[used]*voxel)))
    av,bv = volumes(a),volumes(b)
    used=(a>0)&(b>0)&(weight>0)
    codes=(a[used].astype(np.uint64)<<np.uint64(32))|b[used].astype(np.uint64)
    ids,inv=np.unique(codes,return_inverse=True)
    return pair_result(ta,tb,region,av,bv,[(int(code)>>32,int(code)&0xffffffff,float(v))
        for code,v in zip(ids,np.bincount(inv,weights=weight[used]*voxel))])


def pair_result(a,b,region,av,bv,pairs):
    rows = []
    degree = ({i:0 for i in av},{j:0 for j in bv})
    used=({i:0. for i in av},{j:0. for j in bv})
    seen=set()
    require(all(i>0 and math.isfinite(v) and v>0 for margin in (av,bv) for i,v in margin.items()),'ARTICLE_PAIR_VOLUME')
    for i,j,v in pairs:
        require((i,j) not in seen,'ARTICLE_PAIR_DUPLICATE')
        seen.add((i,j))
        require(v>0 and i in av and j in bv and v<=min(av[i],bv[j])*(1+1e-9),'ARTICLE_PAIR_VOLUME')
        total=av[i]+bv[j]-v
        rows.append(dict(a=i,b=j,Vij=v,Va=float(av[i]),Vb=float(bv[j]),
                         a_fraction=v/av[i],b_fraction=v/bv[j],IoU=v/total))
        degree[0][i]+=1
        degree[1][j]+=1
        used[0][i]+=v
        used[1][j]+=v
    require(all(total<=margin[i]*(1+1e-9) for sums,margin in zip(used,(av,bv)) for i,total in sums.items()),
            'ARTICLE_PAIR_VOLUME')
    both=math.fsum(r['Vij'] for r in rows)
    result=dict(a=a,b=b,region=region,rows=rows,intersection=both,status='OBSERVED')
    for name,counts,vols in zip(('target','donor'),degree,(av,bv)):
        total=math.fsum(vols.values())
        result[name]=dict(zero=sum(d==0 for d in counts.values()),one=sum(d==1 for d in counts.values()),
                          multiple=sum(d>1 for d in counts.values()),linked=sum(d>0 for d in counts.values()),
                          volume=total, fraction=both/total if total else None)
    return result


def measure(channels, frames, saved, *, tissue=None, depth_model=True):
    """Same physical address and grid were checked by the source adapter."""
    grid=next(iter(channels.values())).grid
    shape=(len(grid['context_source_z']),*grid['shape_yx'])
    voxel=math.prod(grid['spacing_zyx_um'])
    h=depth(grid)
    output,records,pairs={}, {}, []
    points={}
    for t,c in channels.items():
        ob=objects(c,saved.get(t)) if c.observed is not None else saved.get(t)
        records[t]=ob
        points[t]=[(o,F.anchor_index(grid,o['anchor'])) for o in ob or []]
    shared={t:regions(grid,frames,t) for t in channels}

    def add(t,z,domain,box,w,support,selected,allowed,h_used,reason):
        ids=full=None
        volume=None
        if w is not None and support is not None:
            volume=float(np.sum(w,where=support)*voxel)
            if selected is not None:
                chosen=[o for o,idx in selected if idx is not None and allowed(idx) and member(o,box,z)]
                ids=[o['id'] for o in chosen]
                full=[o['id'] for o in chosen if o['complete']] if all(o['complete'] is not None for o in chosen) else None
        r=row(t,z,domain,len(ids) if ids is not None else None,volume,len(full) if full is not None else None,
              h_used,ids=ids,complete_ids=full,source='MASK_GEOMETRY',reason=reason,depth_model=depth_model)
        output[key(r)]=r

    for t,c in channels.items():
        donor=channels.get(DONORS.get(t))
        ds=donor.observed if donor else None
        donor_fg=None if donor is None or ds is None or donor.labels is None else ds & (donor.labels!=0)
        selected=points[t] if records[t] is not None else None
        for z,box in shared[t].items():
            w=weights(grid,shape,box,z) if c.observed is not None else None
            h_used=depth(grid,box) if box and z.endswith('_FRAME') else h if not z.endswith('_FRAME') else None
            def run(domain,support,why):
                add(t,z,domain,box,w,support,selected,
                    lambda i:bool(support[i]),h_used,
                    'P10_FRAME_MISSING' if box is None else why)
            run('GEOMETRY',c.observed,'LABELS_OR_SUPPORT_MISSING')
            ts=None if tissue is None or c.observed is None else c.observed & tissue
            run('TISSUE',ts,'TISSUE_SUPPORT_UNKNOWN' if tissue is None else 'LABELS_OR_SUPPORT_MISSING')
            run('TISSUE_MATCHED_GEOMETRY',c.observed if ts is not None else None,
                'TISSUE_SUPPORT_UNKNOWN' if tissue is None else 'LABELS_OR_SUPPORT_MISSING')
            if donor:
                joint=None if ds is None or c.observed is None else ds & c.observed
                run('DONOR_UNION',None if donor_fg is None or joint is None else joint & donor_fg,
                    'DONOR_MASK_OR_SUPPORT_MISSING')
                # Historical residual-density numerator is the complete domain's target count.
                # It is not a new count of anchors outside the donor.
                residual=None if donor_fg is None or joint is None else joint & ~donor_fg
                add(t,z,'HISTORICAL_RESIDUAL',box,w,residual,selected,
                    lambda i:bool(joint[i]),h_used,'DONOR_MASK_OR_SUPPORT_MISSING' if box else 'P10_FRAME_MISSING')
        if donor:
            box=frames.get(DONORS[t])
            w=weights(grid,shape,box,'D') if ds is not None and c.observed is not None else None
            joint=None if ds is None or c.observed is None else ds & c.observed
            add(t,'D','DONOR_FRAME',box,w,joint,selected,lambda i:bool(joint[i]),
                depth(grid,box) if box else None,'DONOR_FRAME_OR_SUPPORT_MISSING')
    for a,b in combinations(channels,2):
        ca,cb=channels[a],channels[b]
        for z in ('D','I','E'):
            box=shared[a][z]
            if box and all(c.labels is not None and c.observed is not None for c in (ca,cb)):
                w=weights(grid,shape,box,z)
                w*=ca.observed
                w*=cb.observed
                pairs.append(paired(ca.labels,cb.labels,w,voxel,a,b,z))
            else:
                pairs.append(dict(a=a,b=b,region=z,rows=None,
                                  status='P10_FRAME_MISSING' if not box else 'PAIR_MASKS_OR_SUPPORT_MISSING'))
    check_partition(output)
    return output,records,pairs
