"""One verified scene at a time, with one native read per acquired CORE plane."""
from __future__ import annotations

import base64
from contextlib import ExitStack
import hashlib
from itertools import combinations
import math
import zlib

import numpy as np

from . import analysis_domains as D
from .analysis_contracts import RouteError, TARGETS, check_binding, identity, require
from .analysis_cross_channel import compatible
from .analysis_dataset_math import (DOMAINS, FILTERS, axial_representation, close,
                                    distribution, kept, number, parent_scale, qc_statistics)
from .analysis_native import NativeReader, Transfer
from .analysis_native_domains import clipped_transfer, z_fraction
from .measurement_guard import point_inside


PAIRS = tuple(combinations(TARGETS,2))
HIST_BINS = 65536
DOMAIN_FAMILY = dict(CORE='CORE', GUARD='CORE', EDGE='CORE',
                     COMMON_CORE='COMMON_CORE', COMMON_ROI='COMMON_CORE', COMMON_EDGE='COMMON_CORE',
                     T_COMMON_CORE='T_COMMON_CORE', T_COMMON='T_COMMON_CORE', T_COMMON_EDGE='T_COMMON_CORE')


def pack_hist(hist):
    positive=np.flatnonzero(hist>0)
    if not len(positive):
        return ''
    extent=int(positive[-1])+1
    return base64.b64encode(zlib.compress(np.asarray(hist[:extent],dtype='<f8').tobytes(),3)).decode()


def unpack_hist(value):
    data=np.frombuffer(zlib.decompress(base64.b64decode(value)),dtype='<f8') if value else np.array([])
    require(len(data)<=HIST_BINS and np.isfinite(data).all() and (data>=0).all(),
            'DATASET_HISTOGRAM','Повреждено распределение native RAW.')
    out=np.zeros(HIST_BINS);out[:len(data)]=data
    return out


def core_frame(grid, shape):
    frame=D.core_domain(grid,shape)
    # The exact acquired list drives integration. The box spans it even when
    # the support has an internal missing plane.
    frame['upper_xyz_um'][2]=grid['origin_xyz_um'][2]+(grid['core_source_z'][-1]+1)*grid['spacing_zyx_um'][0]
    frame['volume_um3']=float(np.prod(np.subtract(frame['upper_xyz_um'],frame['lower_xyz_um'])))
    return frame


def index_for(point, grid, shape):
    pitch=np.asarray(grid['spacing_zyx_um'])[::-1]
    x,y,z=np.floor((np.asarray(point)-grid['origin_xyz_um'])/pitch).astype(int)
    zs=grid['context_source_z']
    return (zs.index(z),y,x) if z in zs and 0<=y<shape[1] and 0<=x<shape[2] else None


def regions_for(unit, labels, support, frame, common, common_guard, tissue, tissue_reason):
    grid=unit['grid'];core=core_frame(grid,labels.shape)
    specs={}
    def family(names, observed, inner, why):
        parent,interior,edge=names
        if observed is None:
            specs.update({name:dict(reason=why) for name in names})
            return
        specs[parent]=dict(support=observed,outer=core,subtract=None,reason=None)
        specs[interior]=(dict(support=observed,outer=inner,subtract=None,reason=None)
                         if inner is not None else dict(reason='GUARD_SUPPORT_UNAVAILABLE'))
        specs[edge]=(dict(support=observed,outer=core,subtract=inner,reason=None)
                     if inner is not None else dict(reason='GUARD_SUPPORT_UNAVAILABLE'))
    support=support.astype(bool,copy=False)
    if common is not None and np.array_equal(support,common):
        common=support
    family(('CORE','GUARD','EDGE'),support,frame,None)
    family(('COMMON_CORE','COMMON_ROI','COMMON_EDGE'),common,common_guard,'REGISTERED_COMMON_GRID_REQUIRED')
    family(('T_COMMON_CORE','T_COMMON','T_COMMON_EDGE'),tissue,common_guard,
           tissue_reason or 'REGISTERED_COMMON_GRID_REQUIRED')
    acquired=[i for i,z in enumerate(grid['context_source_z']) if z in grid['core_source_z']]
    pitch=np.asarray(grid['spacing_zyx_um'],float)
    families={}
    for name,spec in specs.items():
        mask=spec.get('support')
        if mask is None:
            continue
        if id(mask) not in families:
            parent=mask[acquired]
            scale=parent_scale(float(np.count_nonzero(np.any(parent,axis=0))*np.prod(pitch[1:])),
                               float(np.count_nonzero(parent)*np.prod(pitch)))
            families[id(mask)]=(scale,hashlib.sha256(np.ascontiguousarray(parent).tobytes()).hexdigest())
        spec['scale'],support_sha=families[id(mask)]
        spec['domain_id']=identity(dict(grid=identity(grid),scene=unit['scene_id'],name=name,
            support_sha256=support_sha,
            outer=spec['outer'],subtract=spec['subtract']))
    return specs


def _label_weights(grid, shape, z, frame):
    return D.weights({**grid,'context_source_z':[z]},(1,*shape),frame)[0]


def _native_weights(transfer, frame, support, z):
    return transfer.weights(support)*z_fraction(transfer.reader,z,frame)


def _adjoint(transfer, raw, frame, z):
    return transfer.X.T.dot(transfer.Y.T.dot(raw).T).T*z_fraction(transfer.reader,z,frame)


def _frame_key(frame):
    return tuple(frame['lower_xyz_um']+frame['upper_xyz_um']) if frame is not None else None


def _bounds_check_diff(outer, inner):
    delta=outer-inner
    require(float(delta.min(initial=0))>=-1e-8,'DATASET_CONSERVATION',
            'Внутренняя область вышла за пределы родительской опоры.')
    return np.maximum(delta,0)


def _provenance(unit, result, row, profiles):
    qc=row.get('QC') or {};scene=result.get('QC') or {}
    from .analysis_xy_qc_contracts import profile_for
    profile=profile_for(profiles,unit) or {}
    valid=(profile.get('target')==unit['target'] and profile.get('id') and
           qc.get('profile_id')==profile['id']==scene.get('profile_id') and
           qc.get('diagnostics_id') and qc['diagnostics_id']==scene.get('diagnostics_id') and
           profile.get('basis')==unit.get('logit_basis') and profile.get('route')==unit.get('route'))
    p16=qc['state'] if valid and qc.get('state') in ('GOOD','WARN','BAD','UNKNOWN') else 'UNKNOWN'
    source=row.get('fluorescence') or {};background=source.get('background') or {}
    file=(unit.get('native') or {}).get('file') or {}
    b=background.get('median')
    bg_valid=(file.get('sha256') and source.get('source_identity')==file['sha256']
              and background.get('state')=='OBSERVED' and number(b)
              and (background.get('coverage') or 0)>=.5 and (background.get('Neff') or 0)>=100
              and (background.get('source_Z_count') or 0)>=3)
    return dict(P16=p16,P16_reason=(qc.get('cp_reason') or 'P16_CHANNEL_PROFILE_OR_LINEAGE_UNAVAILABLE')
                if p16=='UNKNOWN' else None,P16_evidence=qc,
                censored=row.get('observed_complete') is False and
                'OBSERVED_BOUNDARY_OR_INVALID_SUPPORT' in row.get('flags',()),
                background_median=b if bg_valid else None,
                background_reason=None if bg_valid else background.get('reason') or 'BOUND_P10_BACKGROUND_UNAVAILABLE')


def _object_records(unit, result, rows, profiles):
    spatial={v['object_key']:v for v in result.get('spatial',())}
    records=[]
    for row in sorted(rows,key=lambda r:r['id']):
        item={k:row.get(k) for k in ('id','object_key','scene_id','target','source_file_id','source_unit_key',
            'acquisition_family','variant','analysis_group','role','environment_kind',
            'observed_complete','anchor_in_core','flags','guard','context','core','surface','fluorescence',
            'QC_components_6','largest_component_fraction_6')}
        item.update(_provenance(unit,result,row,profiles),domains={},spatial=spatial.get(row['object_key']))
        records.append(item)
    return records


def _anchors(records, spec, grid, shape, name):
    outer=spec['outer'];subtract=spec['subtract'];support=spec['support']
    valid_z=set(grid['core_source_z']);members=[];p10=[];unknown=[]
    for i,row in enumerate(records,1):
        point=row['context']['anchor_xyz_um'];xyz=index_for(point,grid,shape)
        if not point_inside(point,outer) or subtract and point_inside(point,subtract):
            continue
        if xyz is None or grid['context_source_z'][xyz[0]] not in valid_z or not support[xyz]:
            unknown.append(row['id']);continue
        members.append((i,grid['context_source_z'][xyz[0]]))
        if row['observed_complete'] and (row.get('guard') or {}).get('eligible') is True and not name.endswith('EDGE'):
            p10.append((i,grid['context_source_z'][xyz[0]]))
    return members,p10,unknown


def _planes(labels, grid, ids):
    for i,z in enumerate(grid['context_source_z']):
        if z not in grid['core_source_z']:
            continue
        plane=labels[i];indices=np.searchsorted(ids,plane)
        require(np.all(indices<len(ids)) and np.array_equal(ids[indices],plane),
                'DATASET_OBJECT_ROSTER','CORE содержит ID вне принятой таблицы объектов.')
        yield i,z,indices


def _binned(indices, weights, count):
    return np.bincount(indices.ravel(),weights=weights.ravel(),minlength=count)


def _raw_stats(hist, volume, covered, reason):
    if reason or not np.isclose(volume,covered,rtol=1e-9,atol=1e-8):
        return dict(state='MISSING',reason=reason or 'NATIVE_RAW_SUPPORT_INCOMPLETE',
                    V_um3=covered,J_raw=None,hist=None)
    return dict(distribution(hist),state='OBSERVED' if volume else 'VALID_EMPTY',reason=None,hist=pack_hist(hist))


def _unit(unit, labels, support, result, rows, profiles, common, common_guard, tissue, tissue_reason, boundary):
    grid=unit['grid'];native=unit.get('native');frame=result.get('guard',{}).get('frame')
    records=_object_records(unit,result,rows,profiles)
    regions=regions_for(unit,labels,support,frame,common,common_guard,tissue,tissue_reason)
    ids=np.asarray([0]+[r['id'] for r in records],dtype=np.uint32)
    alive={f:np.array([False]+[kept(r,f) for r in records]) for f in FILTERS}
    # Several filters can select the exact same ID set. Use one histogram.
    distinct={};fref={}
    for f in FILTERS:
        key=alive[f].tobytes()
        distinct.setdefault(key,f);fref[f]=distinct[key]
    choices=tuple(distinct.values())
    vv=float(np.prod(grid['spacing_zyx_um']));transfers={};valid={}
    for name,spec in regions.items():
        if spec['reason']:
            continue
        members,p10,unknown=_anchors(records,spec,grid,labels.shape,name)
        valid[name]=dict(spec=spec,anchors=members,p10=p10,unknown=unknown,
            v=np.zeros(len(ids)),j=np.zeros(len(ids)),v_native=np.zeros(len(ids)),rawv=0.,whole=np.zeros(HIST_BINS),
            mask={f:np.zeros(HIST_BINS) for f in choices},depth=[])
    raw_reason=None;reader=None
    with ExitStack() as stack:
        if native and native.get('file'):
            try:
                reader=stack.enter_context(NativeReader(native))
                transfer=Transfer(grid,labels.shape,reader)
                for item in valid.values():
                    for f in (item['spec']['outer'],item['spec']['subtract']):
                        if f is not None:
                            key=_frame_key(f)
                            if key not in transfers:transfers[key]=clipped_transfer(transfer,f)
            except (OSError,RouteError) as error:
                reader=None;raw_reason=getattr(error,'code','NATIVE_RAW_READ_ERROR')
        else:
            raw_reason=(native or {}).get('raw_reason') or 'NATIVE_RAW_NOT_AVAILABLE'
        for i,z,indices in _planes(labels,grid,ids):
            boundary()
            raw=None;projected={};factors={};plane_cache={}
            if reader is not None and z in reader.source_z:
                try:
                    raw=reader.plane(z)
                except (OSError,RuntimeError,RouteError) as error:
                    raw_reason=getattr(error,'code','NATIVE_RAW_READ_ERROR')
            # Support can differ by family. The expensive transfer of the
            # intensity plane is shared by all regions with the same box.
            for name,item in valid.items():
                spec=item['spec'];active=spec['support'][i];outer=spec['outer'];inner=spec['subtract']
                ko=_frame_key(outer);ki=_frame_key(inner)
                for key,f in ((ko,outer),(ki,inner)):
                    if key is None or key in factors:
                        continue
                    factors[key]=_label_weights(grid,indices.shape,z,f)
                    if raw is not None:
                        projected[key]=_adjoint(transfers[key],raw,f,z)
                cache_key=(id(spec['support']),ko,ki)
                if cache_key not in plane_cache:
                    w=factors[ko] if ki is None else _bounds_check_diff(factors[ko],factors[ki])
                    v=_binned(indices,w*active*vv,len(ids))
                    j=whole_j=whole_hist=covered=None;rawv=0.;mask_hists={}
                    if raw is not None and v.sum()>0:
                        a=_native_weights(transfers[ko],outer,active,z)
                        if ki is not None:a=_bounds_check_diff(a,_native_weights(transfers[ki],inner,active,z))
                        a*=reader.voxel_volume;rawv=float(a.sum())
                        whole_hist=np.bincount(raw.ravel(),weights=a.ravel(),minlength=HIST_BINS)
                        whole_j=float(np.sum(raw*a))
                        if np.isclose(rawv,v.sum(),rtol=1e-9,atol=1e-8):
                            covered=v
                        else:
                            physical=plane_cache.get(('native',ko,ki))
                            if physical is None:
                                ones=np.ones_like(raw,dtype=np.float64)
                                physical=_adjoint(transfers[ko],ones,outer,z)
                                if ki is not None:
                                    physical=_bounds_check_diff(physical,_adjoint(transfers[ki],ones,inner,z))
                                plane_cache['native',ko,ki]=physical
                            covered=_binned(indices,physical*active*reader.voxel_volume,len(ids))
                            close(covered.sum(),rawv,'Объём точной RAW-опоры по ID.')

                        raw_w=projected[ko] if ki is None else _bounds_check_diff(projected[ko],projected[ki])
                        j=_binned(indices,raw_w*active*reader.voxel_volume,len(ids))
                        close(j.sum(),whole_j,'Аддитивность native RAW по ID и дополнению.')
                        for f in choices:
                            m=active & alive[f][indices]
                            mask_w=_native_weights(transfers[ko],outer,m,z)
                            if ki is not None:mask_w=_bounds_check_diff(mask_w,_native_weights(transfers[ki],inner,m,z))
                            mask_hists[f]=np.bincount(raw.ravel(),weights=mask_w.ravel()*reader.voxel_volume,
                                                      minlength=HIST_BINS)
                    elif raw is not None:
                        j=np.zeros(len(ids));covered=j;whole_j=0.;whole_hist=np.zeros(HIST_BINS)
                        mask_hists={f:whole_hist for f in choices}
                    plane_cache[cache_key]=(v,j,whole_j,whole_hist,rawv,mask_hists,covered)
                v,j,whole_j,whole_hist,rawv,mask_hists,covered=plane_cache[cache_key];item['v']+=v
                if j is not None:
                    item['j']+=j;item['whole']+=whole_hist;item['rawv']+=rawv;item['v_native']+=covered
                    for f,hist in mask_hists.items():item['mask'][f]+=hist
                for f in FILTERS:
                    keep=alive[f];nz=np.flatnonzero(keep & (v>0))
                    net=[float(j[k]-records[k-1]['background_median']*v[k]) for k in nz
                         if j is not None and records[k-1]['background_median'] is not None]
                    mask_j=float(j[keep].sum()) if j is not None else None
                    item['depth'].append(dict(source_z=z,filter=f,V_um3=float(v.sum()),
                        V_mask_um3=float(v[keep].sum()),J_whole_raw=whole_j,V_RAW_um3=rawv if j is not None else None,
                        J_mask_raw=mask_j,J_complement_raw=whole_j-mask_j if j is not None else None,
                        J_net=sum(net) if net else None,net_IDs=len(net),
                        N_intersect=len(nz),N_anchor=sum(bool(keep[k]) and plane==z for k,plane in item['anchors']),
                        N_P10=sum(bool(keep[k]) and plane==z for k,plane in item['p10'])
                        if frame is not None and not name.endswith('EDGE') else None,
                        global_ids=[int(ids[k]) for k in nz]))
                for k in np.flatnonzero(v[1:]>0)+1:
                    records[k-1]['domains'].setdefault(name,dict(planes=[]))['planes'].append(
                        [z,float(v[k]),float(j[k]) if j is not None else None])
        if reader is not None:
            check_binding(native['file'])
    output={}
    for name,spec in regions.items():
        if spec['reason']:
            output[name]=dict(state='UNSUPPORTED',reason=spec['reason'],filters={},depth=[])
            continue
        item=valid[name];v=item['v'];j=item['j'];volume=float(v.sum())
        anchors={k for k,z in item['anchors']};p10={k for k,z in item['p10']}
        whole=_raw_stats(item['whole'],volume,item['rawv'],raw_reason)
        supported=whole['state']!='MISSING'
        measured=supported or item['rawv']>0
        native_v=item['v_native']
        support_id=identity(dict(native=native['file']['sha256'],scene=unit['scene_id'],
            source_z=native['source_z'],transform=native['transform'],domain=spec['domain_id'],
            covered_plane_volumes=[(q['source_z'],q['V_um3'],q['J_whole_raw'] is not None)
                for q in item['depth'] if q['filter']=='ALL_IDS'])) if measured else None
        for k,row in enumerate(records,1):
            if v[k]<=0 and k not in anchors:
                continue
            d=row['domains'].setdefault(name,dict(planes=[]))
            b=row['background_median'];signal=float(j[k]) if supported else None
            d.update(V_um3=float(v[k]),J_raw=signal,J_net=signal-b*float(v[k])
                     if signal is not None and b is not None else None,
                     V_RAW_um3=float(native_v[k]) if measured else None,
                     J_raw_covered=float(j[k]) if measured else None,
                     J_net_covered=float(j[k]-b*native_v[k]) if measured and b is not None and native_v[k]>0 else None,
                     anchor=k in anchors,P10=(k in p10) if frame is not None and not name.endswith('EDGE') else None)
        filtered={}
        for f in FILTERS:
            keep=alive[f];chosen=[row for k,row in enumerate(records,1) if keep[k] and v[k]>0]
            Vmask=float(v[keep].sum());hist=item['mask'][fref[f]]
            mask=_raw_stats(hist,Vmask,float(hist.sum()),raw_reason if not supported else None)
            complement_hist=_bounds_check_diff(item['whole'],hist)
            comp=_raw_stats(complement_hist,max(0.,volume-Vmask),float(complement_hist.sum()),
                            raw_reason if not supported else None)
            if supported:
                close(whole['J_raw'],mask['J_raw']+comp['J_raw'],'J whole = mask + complement.')
                close(mask['J_raw'],j[keep].sum(),'J mask = сумма вкладов исходных ID.')
            net=[row['domains'][name] for row in chosen if row['domains'][name]['J_net'] is not None]
            counts=dict(N_intersect=len(chosen),N_anchor=sum(bool(keep[k]) for k in anchors),
                        N_P10=sum(bool(keep[k]) for k in p10) if frame is not None and not name.endswith('EDGE') else None)
            covered=None
            if measured:
                vraw=item['rawv'];vmraw=float(native_v[keep].sum())
                jwhole=float(j.sum());jmask=float(j[keep].sum())
                covered_net=[r['domains'][name] for r in chosen if r['domains'][name]['J_net_covered'] is not None]
                close(vmraw,hist.sum(),'Масочная RAW-опора по ID и гистограмме.')
                covered=dict(V_RAW=vraw,Vm_RAW=vmraw,Vc_RAW=max(0.,vraw-vmraw),Jw=jwhole,
                    Jm=jmask,Jc=max(0.,jwhole-jmask),
                    Jn=math.fsum(q['J_net_covered'] for q in covered_net) if covered_net else 0. if not vmraw else None,
                    Vn=math.fsum(q['V_RAW_um3'] for q in covered_net),
                    raw_IDs=sum(r['domains'][name]['V_RAW_um3']>0 for r in chosen),net_IDs=len(covered_net),
                    native_support_id=support_id)
            filtered[f]=dict(raw_support=covered,**counts,V_mask_um3=Vmask,raw_mask=mask,raw_complement=comp,
                J_net=sum(o['J_net'] for o in net) if net else 0. if not chosen and supported else None,
                V_net_um3=sum(o['V_um3'] for o in net),net_IDs=len(net),
                raw_IDs=len(chosen) if supported else 0,eligible_IDs=len(chosen),
                source_ids=[row['id'] for row in chosen],
                excluded_ids=[row['id'] for k,row in enumerate(records,1) if not keep[k] and v[k]>0],
                QC=qc_statistics(row['P16'] for k,row in enumerate(records,1) if v[k]>0))
        output[name]=dict(state='OBSERVED' if volume else 'VALID_EMPTY',reason=None,V_um3=volume,
            domain_id=spec['domain_id'],parent=DOMAIN_FAMILY[name],scale=spec['scale'],
            raw_whole=whole,filters=filtered,depth=item['depth'],unknown_anchor_ids=item['unknown'])
    for a,b,c in (('CORE','GUARD','EDGE'),('COMMON_CORE','COMMON_ROI','COMMON_EDGE'),
                  ('T_COMMON_CORE','T_COMMON','T_COMMON_EDGE')):
        if output[b]['filters']:
            close(output[a]['V_um3'],output[b]['V_um3']+output[c]['V_um3'],'Разбиение объёма CORE/guard/край.')
            for f in FILTERS:
                for metric in ('V_mask_um3','N_anchor'):
                    values=[output[d]['filters'][f][metric] for d in (a,b,c)]
                    close(values[0],values[1]+values[2],'Разбиение якорей и объёма масок.')
    z_objects=[]
    for name in ('CORE','COMMON_CORE','T_COMMON_CORE'):
        spec=regions[name]
        margin=frame.get('margin_xyz_um',[None]*3)[2] if frame is not None else None
        if spec['reason'] or margin is None:
            z_objects.append(dict(domain=name,state='UNSUPPORTED',reason=spec['reason'] or 'FROZEN_GUARD_MARGIN_UNAVAILABLE',objects=[]))
            continue
        observed=[]
        for k,z in valid[name]['anchors']:
            row=records[k-1];point=row['context']['anchor_xyz_um'];_,y,x=index_for(point,grid,labels.shape)
            planes=[zi for i,zi in enumerate(grid['context_source_z'])
                    if zi in grid['core_source_z'] and spec['support'][i,y,x]]
            value=axial_representation(point[2],planes,margin,grid['spacing_zyx_um'][0],grid['origin_xyz_um'][2])
            observed.append(dict(id=row['id'],object_key=row['object_key'],source_z=z,**value))
        z_objects.append(dict(domain=name,state='OBSERVED' if observed else 'VALID_EMPTY',reason=None,
                              margin_um=margin,objects=observed))
    return dict(unit_key=unit['key'],target=unit['target'],scene_id=unit['scene_id'],
        variant=unit['variant'],analysis_group=unit['analysis_group'],
        family=(native or {}).get('acquisition_family'),raw_unit=(native or {}).get('unit'),
        grid=grid,domains=output,objects=records,Z_representation=z_objects,
        raw_retention=result.get('raw_retention'),P16=result.get('QC'))


def _cross(units, arrays, measured, common, inner, tissue, boundary):
    if common is None:
        return []
    grid=units[0]['grid'];vv=float(np.prod(grid['spacing_zyx_um']))
    specs=regions_for(units[0],arrays[units[0]['target']][0],common,inner,common,inner,tissue,None)
    eligible={v['target']:{f:[r['id'] for r in v['objects'] if kept(r,f)] for f in FILTERS} for v in measured}
    masks_by_plane={}
    cross=[]
    for name in DOMAINS[3:]:
        spec=specs[name]
        if spec['reason']:
            continue
        masks=spec['support'];outer=spec['outer'];subtract=spec['subtract']
        for f in FILTERS:
            totals={p:0. for p in PAIRS};union=0.
            for i,z in enumerate(grid['context_source_z']):
                if z not in grid['core_source_z']:
                    continue
                boundary();w=_label_weights(grid,common.shape[1:],z,outer)
                if subtract is not None:w=_bounds_check_diff(w,_label_weights(grid,common.shape[1:],z,subtract))
                w*=masks[i]*vv
                if (i,f) not in masks_by_plane:
                    masks_by_plane[i,f]={target:np.isin(arrays[target][0][i],eligible[target][f])
                                         for target in TARGETS}
                active=masks_by_plane[i,f]
                union+=float(w[np.logical_or.reduce(list(active.values()))].sum())
                for a,b in PAIRS:totals[(a,b)]+=float(w[active[a]&active[b]].sum())
            cross.append(dict(domain=name,filter=f,intersections=[dict(A=a,B=b,V_intersect_um3=v)
                for (a,b),v in totals.items()],V_union_all_um3=union))
    return cross


def measure_scene(root, plan, units, *, supplements=None, boundary=lambda:None):
    from .analysis import read_unit
    from .analysis_sources import load_unit
    profiles=plan['profiles'];arrays={};base={}
    if supplements:
        from .analysis_dataset_supplements import effective_profiles
        profiles=effective_profiles(plan,supplements)
        from .analysis_xy_qc_contracts import profile_for
        from .analysis_qc import evaluate
    for unit in units:
        boundary()
        result,rows=read_unit(root,unit,objects=True)
        arrays[unit['target']]=load_unit(unit)
        if supplements and unit.get('logit_basis')=='YX_SINGLE':
            profile=profile_for(profiles,unit)
            ref=supplements.get('xy_qc_diagnostics',{}).get(unit['key'])
            if ref or profile!=profile_for(plan['profiles'],unit):
                ref=ref or profiles.get('xy_qc_diagnostics',{}).get(unit['key']) or unit.get('qc_diagnostics')
                updated=evaluate(rows,arrays[unit['target']][0],{**unit,'qc_diagnostics':ref},profile)
                result={**result,'QC':updated}
        base[unit['target']]=(result,rows)
    common=common_guard=tissue=None;tissue_reason='TISSUE_SUPPORT_UNKNOWN'
    if len(units)==len(TARGETS) and compatible(units):
        common=np.logical_and.reduce([support.astype(bool,copy=False) for labels,support in arrays.values()])
        frames=[r.get('guard',{}).get('frame') for r,rows in base.values()]
        if all(f is not None for f in frames):common_guard=D.intersect(frames)
        t,tissue_reason=D.tissue_array(profiles.get('tissue'),units[0],common.shape)
        if t is not None:tissue=common&t
    measured=[]
    for unit in units:
        target=unit['target']
        measured.append(_unit(unit,*arrays[target],*base[target],profiles,common,common_guard,tissue,
                              tissue_reason,boundary))
    cross=_cross(units,arrays,measured,common,common_guard,tissue,boundary)
    # If every channel has exactly the same CORE support, this is also a
    # valid paired CORE measurement under the ordinary per-channel CORE axis.
    if common is not None and all(np.array_equal(s,common) for a,s in arrays.values()):
        cross.extend(dict(item,domain='CORE') for item in list(cross) if item['domain']=='COMMON_CORE')
    return dict(scene_id=units[0]['scene_id'],analysis_group=units[0]['analysis_group'],units=measured,cross=cross,
        priority_p16_states=[(base['488_soma'][0].get('QC') or {}).get('state','NOT_EVALUATED')]
        if '488_soma' in base else [])
