"""Registered cross-channel descriptors. Associations are not cell identities."""
import numpy as np
from scipy.spatial import cKDTree
from .analysis_contracts import *

def compatible(units):
    if not units:return False
    g=units[0]['grid'];same=all(u['grid']==g and u['project_id']==units[0]['project_id'] and u['scene_id']==units[0]['scene_id'] for u in units)
    native=all((u.get('native') or {}).get('registration')=='VERIFIED_SAME_SOURCE_SCENE_AXES' for u in units)
    prep=units[0].get('preparation_sha256');shared=bool(prep) and all(u.get('preparation_sha256')==prep for u in units)
    return same and (native or shared)

def associate(somas,nuclei,soma_rows,nucleus_rows,*,registration,threshold=.5):
    require(registration=='VERIFIED_SAME_SOURCE_SCENE_AXES' and somas.shape==nuclei.shape,'CROSS_CHANNEL_REGISTRATION','Нужны одинаковые зарегистрированные acquired XYZ/source Z.')
    require(0<threshold<1,'CROSS_CHANNEL_PROFILE','Неверный frozen overlap predicate.')
    sr={r['id']:r for r in soma_rows};nr={r['id']:r for r in nucleus_rows};pairs=[];candidates={}
    overlap={};totals={}
    for i in range(len(nuclei)):
        n=nuclei[i].ravel();s=somas[i].ravel();nz=n>0
        ids,counts=np.unique(n[nz],return_counts=True)
        for nid,count in zip(ids,counts):totals[int(nid)]=totals.get(int(nid),0)+int(count)
        pairs_,counts=np.unique(np.stack([n[nz],s[nz]],1),axis=0,return_counts=True)
        for (nid,sid),count in zip(pairs_,counts):
            if sid:overlap[(int(nid),int(sid))]=overlap.get((int(nid),int(sid)),0)+int(count)
    for nid in sorted(nr):
        total=totals.get(nid,0);hits=[dict(soma_id=sid,overlap_fraction=float(count/total),overlap_voxels=count) for (n,sid),count in overlap.items() if n==nid and total and count/total>threshold];candidates[nid]=hits
    use={sid:[n for n,hits in candidates.items() if any(h['soma_id']==sid for h in hits)] for sid in sr}
    for nid,hits in candidates.items():
        outside=any(h['soma_id'] not in sr for h in hits)
        state='UNASSIGNED' if not hits or outside else 'AMBIGUOUS' if len(hits)>1 else 'MULTIPLE' if len(use[hits[0]['soma_id']])>1 else 'ONE_TO_ONE'
        n=nr[nid];s=sr.get(hits[0]['soma_id']) if len(hits)==1 else None;full=bool(state=='ONE_TO_ONE' and s and n['observed_complete'] and s['observed_complete']);ratio=n['context']['volume_um3']/s['context']['volume_um3'] if full else None
        pairs.append(dict(nucleus_id=nid,soma_id=s['id'] if s else None,nucleus_object_key=n.get('object_key'),soma_object_key=s.get('object_key') if s else None,state=state,candidates=hits,nucleus_soma_volume_ratio=ratio,nucleus_volume_um3=n['context']['volume_um3'],soma_volume_um3=s['context']['volume_um3'] if s else None,complete_pair=full,ratio_reason=None if full else 'SOMA_OUTSIDE_MEASURED_COHORT' if outside else 'NOT_UNAMBIGUOUS_COMPLETE_PAIR',nucleus_relative_position_xyz_um=(np.array(n['context']['centroid_xyz_um'])-np.array(s['context']['centroid_xyz_um'])).tolist() if full else None,identity_scope='GEOMETRIC_ASSOCIATION_NOT_VALIDATED_CELL_IDENTITY'))
    return dict(state='OBSERVED',pairs=pairs,somas_without_nucleus=[sid for sid,v in use.items() if not v],threshold=threshold)

def TH_in_NeuN(neun_labels,support,grid,neun_rows,native_TH,*,all_masks,boundary=lambda:None,positivity=None):
    import copy
    from .analysis_native import measure_stream
    require(native_TH and native_TH['target']=='488_soma' and native_TH.get('registration')=='VERIFIED_SAME_SOURCE_SCENE_AXES','CROSS_CHANNEL_REGISTRATION','Нужен зарегистрированный native AF488.')
    rows=copy.deepcopy(neun_rows);summary=measure_stream(neun_labels,support,grid,rows,native_TH,all_masks=all_masks,boundary=boundary)
    if positivity:verify_sealed(positivity,'compass.analysis-TH-positivity/1');require(positivity.get('reference_role')=='BIOLOGICAL_CONTROL' and positivity.get('source_hashes') and positivity.get('metric')=='q_net' and isinstance(positivity.get('threshold'),(int,float)) and np.isfinite(positivity['threshold']),'CROSS_CHANNEL_POSITIVITY','Нужен отдельный control-derived q_net профиль.')
    objects=[]
    for r in rows:
        f=r['fluorescence'];net=(f.get('net') or {}).get('context');q=(net or {}).get('q_net');family=native_TH.get('acquisition_family');compatible=positivity and family and family==positivity.get('acquisition_family')
        objects.append(dict(neun_object_key=r['object_key'],neun_id=r['id'],TH_fluorescence=f,TH_positivity=q>positivity['threshold'] if compatible and q is not None else None,positivity_reason=None if compatible and q is not None else 'REGISTERED_CONTROL_ACQUISITION_OR_NET_SUPPORT_REQUIRED',positivity_profile_id=(positivity or {}).get('id')))
    return dict(state=summary['state'],reason=summary.get('reason'),objects=objects,mask_authority='NEUN_INDEPENDENT_OF_TH_PREDICTION')

def spatial(rows,grid,*,registration=None,support=None):
    points=np.array([r['context']['anchor_xyz_um'] for r in rows]);distance={}
    if len(points)>1:
        d,_=cKDTree(points).query(points,k=2);distance={r['object_key']:float(x[1]) for r,x in zip(rows,d)}
    result=[]
    for r in rows:
        z=r['context']['anchor_xyz_um'][2];source_z=int(np.floor((z-grid['origin_xyz_um'][2])/grid['spacing_zyx_um'][0]))
        from .measurement_guard import bounds
        lo,hi,_,_=bounds(grid,(len(grid['context_source_z']),*grid['shape_yx']));anchor=np.asarray(r['context']['anchor_xyz_um']);clearance=float(np.minimum(anchor-lo,hi-anchor).min());nn=distance.get(r['object_key']);edge=nn is not None and (clearance<nn or not r['observed_complete'] or support is not None and not np.all(support))
        result.append(dict(object_key=r['object_key'],source_z=source_z,anchor_xyz_um=r['context']['anchor_xyz_um'],nearest_neighbour_um=nn,nearest_neighbour_state='MISSING' if nn is None else 'EDGE_LIMITED' if edge else 'OBSERVED',nearest_neighbour_reason='NO_OTHER_OBSERVED_ANCHOR' if nn is None else 'NONRECTANGULAR_SUPPORT_OR_SEARCH_BALL_CROSSES_BOUNDARY' if edge else None,distance_to_observed_boundary_um=clearance,edge_guarded=r['guard']['eligible'],scope='OBSERVED_SPATIAL_DESCRIPTOR_WITH_EDGE_LIMITS',anatomy=(registration or {}).get('anatomy'),anatomy_reason=None if registration else 'REGISTERED_ANATOMY_MISSING'))
    return result
