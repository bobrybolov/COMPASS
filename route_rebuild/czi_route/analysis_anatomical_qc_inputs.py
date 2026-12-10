"""AQ01 source readers and resumable read-only Analysis diagnostic worker.

The existing Analysis, P16, cohort, training and report writers are untouched.
Only the new anatomical_qc namespace is written; callers can run prepare_queue
in a worker with progress and cooperative interruption callbacks.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import hashlib
import math
import importlib.metadata
import sys
from pathlib import Path

import numpy as np
import tifffile

from .analysis_contracts import (check_binding, file_binding, inside, read, require,
                                  sealed, verify_commit, verify_sealed, atomic_json)
from .core import Cancelled, RouteError, file_hash, identity
from .analysis_anatomical_qc_contracts import (
    PROFILE, SCOPE, EVIDENCE, QUEUE, TARGETS, sha, number, nonempty, make_scope,
    validate_profile, validate_scope, check_scope_profile, compatible_grid, grid_facts,
    volume_voxels, normalize_release, typed_binding, ordered_bindings, lattice_index,
)
from .analysis_anatomical_qc import (
    evidence, unavailable_evidence, build_queue, validate_evidence,
    source_address, object_record, photometry, NATIVE_AUTHORITIES,
)


def _type(path):
    name=Path(path).name.lower()
    if name.endswith(('.tiff','.tif')):return 'image/tiff'
    if name.endswith('.czi'):return 'application/x-zeiss-czi'
    if name.endswith('.npy'):return 'application/x-npy'
    if name.endswith('.npz'):return 'application/x-npz'
    if name.endswith('.jsonl'):return 'application/x-ndjson'
    if name.endswith('.json'):return 'application/json'
    return 'application/octet-stream'


def binding_record(value,role):
    """Record exact expected bytes and whether they are locally available.

    An absent original file can be represented by a committed cache; a present
    but corrupted file is not silently treated as an absent original.
    """
    b=dict(path=value['path'],bytes=value['bytes'],sha256=value['sha256'],
           role=role,media_type=_type(value['path']))
    p=Path(b['path'])
    if p.exists():
        check_binding(b)
        b['availability']='LOCAL'
    else:
        b['availability']='EXTERNAL_REFERENCE'
    return b


def _fresh_bindings(rows):
    for b in rows:
        p=Path(b['path'])
        if b.get('availability')=='EXTERNAL_REFERENCE':
            require(not p.exists(),'ANATOMICAL_QC_INPUT_CHANGED','Внешнее основание стало доступно; пересчитайте диагностику.')
        else:
            check_binding(b)


def _mask_bindings(unit):
    rows=[]
    for name in ('labels','support','upstream','received_core_labels','received_core_support','received_objects'):
        if unit.get(name):
            rows.append(binding_record(unit[name], 'MASK_'+name.upper()))
    # Preserve the input manifest and exact mask/assembly closure. A committed
    # unit may have additional W/logit files: these are not raw/geometry inputs
    # to AQ01 and are never decoded.
    for b in unit.get('source_files',[]):
        name=Path(b['path']).name.lower()
        if name in ('commit.json','input.json','unit.json','profile.json','runtime.json',
                    'inference_manifest.json','observation_support.ome.tif',
                    'observation-support.ome.tif','valid_support_core.ome.tif','input.npz'):
            rows.append(binding_record(b,'MASK_PROVENANCE'))
    return ordered_bindings(rows)


def _unit_release(unit):
    return normalize_release(dict(mode=unit['mode'],route=unit['route'],method=unit['method'],
        model_sha256=unit.get('model_sha256'),assembly_profile_sha256=unit.get('profile_sha256'),
        inference_profile_sha256=unit.get('inference_profile_sha256')))


def _environment(unit):
    return {'REAL_OBSERVATIONS':'REAL','SYNTHETIC_DEMONSTRATION':'SYNTHETIC'}.get(
        unit.get('environment_kind'),unit.get('environment_kind'))


def scope_for_run(root,profile,*,generation_id=None,variant=None):
    """Choose one PROJECT generation and one selected-channel release.

    Retain every expected scene before applying any variant filter. No TRAIN,
    CHECK, cohort decision, overview image or measurement jobs are consulted.
    """
    from .analysis import read_run
    profile=validate_profile(profile)
    root=Path(root).resolve()
    plan,ledger,_=read_run(root)
    project_units=[u for u in plan['units'] if u.get('role')=='PROJECT']
    generations={u.get('generation_id') for u in project_units}
    if generation_id is None:
        require(len(generations)==1,'ANATOMICAL_QC_SCOPE','Выберите одно поколение PROJECT.')
        generation_id=next(iter(generations))
    require(sha(generation_id) and generation_id in generations,'ANATOMICAL_QC_SCOPE','Нет выбранного поколения.')
    units=[u for u in project_units if u.get('generation_id')==generation_id]
    scenes=sorted({u['scene_id'] for u in units})
    ready=[u for u in units if u['target']==profile['target'] and u.get('state')=='READY']
    if variant is not None:
        require(any(u.get('variant')==variant and u['target']==profile['target'] for u in units),
                'ANATOMICAL_QC_SCOPE','Выбранный вариант канала не зарегистрирован.')
    if variant is None:
        variants={u.get('variant') for u in ready}
        require(len(variants)<=1,'ANATOMICAL_QC_SCOPE','Выберите один вариант масок канала.')
        variant=next(iter(variants),None)
    selected={};missing={}
    for scene in scenes:
        all_units=[u for u in units if u['scene_id']==scene and u['target']==profile['target']]
        same=[u for u in all_units if u.get('variant')==variant or variant is None]
        if not same and len(all_units)==1 and all_units[0].get('state')!='READY':
            same=all_units
        require(len(same)<=1,'ANATOMICAL_QC_SCOPE','Неоднозначная единица выбранного канала.',scene_id=scene)
        if same:
            selected[scene]=same[0]
        else:
            missing[scene]='SELECTED_VARIANT_NOT_RETURNED' if all_units else 'MISSING_CHANNEL'
    leaders=[u for u in selected.values() if u.get('state')=='READY']
    releases={identity(_unit_release(u)):_unit_release(u) for u in leaders}
    require(len(releases)<=1,'ANATOMICAL_QC_RELEASE','Нельзя смешивать модели, сборку или режимы одного канала.')
    release=next(iter(releases.values()),dict(mode='UNAVAILABLE',route=profile['route'],
        method='UNAVAILABLE',model_sha256=None,assembly_profile_sha256=None,inference_profile_sha256=None))
    envs={_environment(u) for u in (leaders or units) if _environment(u) in ('REAL','SYNTHETIC')}
    require(len(envs)==1,'ANATOMICAL_QC_SCOPE','Не определена единая среда REAL/SYN.')
    # A plan has immutable identity; an explicitly selected variant is bound
    # by the selected unit keys and by the full scene roster.
    scope=make_scope(project_id=plan['project_id'],plan_id=plan['id'],generation_id=generation_id,
        target=profile['target'],roster=[dict(scene_id=s,unit_key=selected[s]['key'] if s in selected else None) for s in scenes],
        release=release,environment_kind=next(iter(envs)),source_kind='ANALYSIS_RUN',
        source_binding=typed_binding(root/'plan.json','ANALYSIS_SOURCE_PLAN'),
        source_revision=identity(ledger['units']))
    check_scope_profile(scope,profile)
    # All supplied READY members have a real route/environment; no silent
    # absorption of UNKNOWN or mixed-sampling data under the known release.
    require(all(_environment(u)==scope['environment_kind'] for u in leaders),
            'ANATOMICAL_QC_SCOPE','Неизвестная или смешанная среда единиц.')
    return scope,selected,missing,plan,ledger


def _source(unit,plan=None):
    native=unit.get('native') or {}
    if _environment(unit)=='SYNTHETIC':
        # Synthetic source identity is explicitly marked, even when no CZI exists.
        h=(native.get('file') or {}).get('sha256') or identity(dict(
            project_id=unit['project_id'],scene_id=unit['scene_id'],source_id=unit.get('source_file_id')))
        return source_address(h, (native.get('scene') or {}).get('selectors',{}),kind='SYNTHETIC')
    scene=native.get('scene') or {}
    p09=unit.get('P09_unit') or {};p09_source=p09.get('source') or {}
    selectors=scene.get('selectors',unit.get('native_selectors'))
    if selectors is None and p09_source.get('id')==unit['scene_id']:selectors=p09_source.get('selectors')
    h=(native.get('file') or {}).get('sha256')
    # source_file_id is frequently a path/mtime-derived registry ID, not a
    # CZI SHA; never promote it solely because it has 64 hex digits.
    declared=[x for x in (unit.get('source_sha256'),scene.get('source_sha256'),
        p09.get('binding',{}).get('source_sha256'),
        p09_source.get('source_sha256') if p09_source.get('id')==unit['scene_id'] else None) if x is not None]
    if h is not None:declared.append(h)
    # An original CZI may have been offline already when the Analysis plan
    # was frozen. P05's registered rating/window snapshot binds the same
    # native scene and exact content SHA even in REGISTERED_NATIVE_GEOMETRY.
    # Do not read a changing project DB or promote its path-derived file ID.
    if plan and native.get('kind')=='REGISTERED_NATIVE_GEOMETRY' and scene.get('id')==unit['scene_id']:
        for upstream in plan.get('upstream',[]):
            for family in upstream.get('window_contrasts',[]):
                if family.get('target')!=unit['target']:continue
                for item in family.get('sources',[]):
                    if (item.get('target')==unit['target'] and item.get('input_reason') is None
                            and item.get('core_source_z')==unit['grid']['core_source_z']
                            and any(r.get('scene_id')==unit['scene_id'] for r in item.get('rows',[]))):
                        declared.append(item.get('source_sha256'))
    require(declared and all(sha(x) and x==declared[0] for x in declared)
            and (not scene.get('id') or scene['id']==unit['scene_id']),
            'ANATOMICAL_QC_SOURCE_ADDRESS','Не закреплён точный CZI/selector исходной сцены.')
    return source_address(declared[0],selectors)


def _native(unit,source):
    n=unit.get('native')
    if not n or n.get('kind')=='REGISTERED_NATIVE_GEOMETRY':
        return None,'NATIVE_RAW_NOT_AVAILABLE'
    check=(n.get('kind')=='ORIGINAL_CZI' if source['kind']=='CZI'
           else n.get('kind') in ('SYNTHETIC_NPY','LEGACY_ANALYTIC_NPZ'))
    valid=check and n.get('role')=='NATIVE_RAW' and n.get('target')==unit['target'] \
        and n.get('registration')=='VERIFIED_SAME_SOURCE_SCENE_AXES' \
        and n.get('transform')=='VERIFIED_AXIS_ALIGNED_PHYSICAL_FOOTPRINTS' \
        and (n.get('file') or {}).get('sha256')==source['sha256']
    if source['kind']=='CZI':
        valid=valid and (n.get('scene') or {}).get('selectors')==source['selectors']
        if unit.get('scene_id') is not None:valid=valid and n['scene'].get('id')==unit['scene_id']
    if not valid:
        return None,'NATIVE_RAW_REGISTRATION_OR_PROVENANCE_UNVERIFIED'
    pitch=n.get('spacing_zyx_um');origin=n.get('origin_xyz_um');z=n.get('source_z')
    g=unit['grid']
    if not (isinstance(pitch,list) and len(pitch)==3 and all(number(v) and v>0 for v in pitch)
            and isinstance(origin,list) and len(origin)==3 and all(number(v) for v in origin)
            and isinstance(z,list) and all(type(v) is int for v in z)
            and len(z)==len(set(z)) and math.isclose(pitch[0],g['spacing_zyx_um'][0],rel_tol=1e-12,abs_tol=1e-12)
            and math.isclose(origin[2],g['origin_xyz_um'][2],rel_tol=1e-12,abs_tol=1e-12)):
        return None,'NATIVE_RAW_REGISTRATION_OR_PROVENANCE_UNVERIFIED'
    return n,None


def _read_tiff(binding,shape,dtype):
    from .analysis_received import _stack
    return _stack(binding,shape,dtype)


def _cache_arrays(root,unit,result):
    cache=result.get('view_cache')
    if not cache:return None
    folder=Path(root)/'units'/unit['key']
    shape=(len(unit['grid']['context_source_z']),*unit['grid']['shape_yx'])
    arrays=[];bindings=[]
    for name,dtype in (('labels',np.uint32),('support',np.uint8)):
        ref=cache.get(name)
        require(ref,'ANATOMICAL_QC_CACHE','Неполная committed view-cache.')
        p=inside(folder,ref['file'])
        b=typed_binding(p,'COMMITTED_'+name.upper(),expected_sha256=ref['sha256'],media_type='image/tiff')
        arrays.append(_read_tiff(b,shape,dtype));bindings.append(dict(b,availability='LOCAL'))
    return arrays[0],arrays[1],bindings


def _load_arrays(root,unit,result,*,boundary,maximum):
    """Consume the mask/support of an already admitted PROJECT descriptor.

    The Analysis plan seals the exact descriptor created by its upstream
    acceptance reader. Re-reading an optional W, flow or logits is not part
    of AQ01. No relaxed reader is used to admit a new source.
    """
    shape=(len(unit['grid']['context_source_z']),*unit['grid']['shape_yx'])
    require(math.prod(shape)<=maximum,'ANATOMICAL_QC_GEOMETRY','Сетка превышает RAM-бюджет.')
    if result and result.get('view_cache'):
        cached=_cache_arrays(root,unit,result)
        if cached is not None:return cached
    boundary();kind=unit['source_kind']
    if kind=='XY_RETURN':
        from .analysis_received import load_arrays
        labels,support=load_arrays(unit)
        return labels,support,[]
    if unit.get('labels') and unit.get('support'):
        return _read_tiff(unit['labels'],shape,np.uint32),_read_tiff(unit['support'],shape,np.uint8),[]
    if kind=='EXPERIMENT_APPLICATION_V2':
        labels=_read_tiff(unit['labels'],shape,np.uint32)
        ref=next((b for b in unit.get('source_files',[]) if Path(b['path']).name=='input.npz'),None)
        require(ref is not None,'ANATOMICAL_QC_GEOMETRY','Нет exact returned support.')
        b=binding_record(ref,'MASK_SUPPORT_CONTAINER')
        with np.load(check_binding(b),allow_pickle=False) as data:
            require('support' in data.files,'ANATOMICAL_QC_GEOMETRY','Нет exact returned support.')
            support=data['support']
        return labels,support,[b]
    if kind=='P09':
        # P09/1 authority: an accepted full acquired rectangle. Read the
        # exact original CORE support; no inference from foreground.
        manifest=read(check_binding(unit['upstream']))
        ref=next((b for b in unit.get('source_files',[]) if Path(b['path']).name=='valid_support_core.ome.tif'),None)
        require(ref is not None and manifest.get('coverage',{}).get('complete') is True
                and manifest.get('context_shape')==list(shape)
                and manifest.get('ids_preserved_from_context') is True,
                'ANATOMICAL_QC_GEOMETRY','Не подтверждена acquired P09 support.')
        b=binding_record(ref,'MASK_P09_CORE_SUPPORT')
        core_shape=(len(unit['grid']['core_source_z']),*shape[1:])
        observed=_read_tiff(b,core_shape,np.uint8)
        require(bool(np.all(observed==1)),'ANATOMICAL_QC_GEOMETRY','P09/1 требует full rectangle.')
        return _read_tiff(unit['labels'],shape,np.uint32),np.ones(shape,np.uint8),[b]
    # A legacy P10 input may require its own original authority reader. Do
    # not default to ones for an unknown support or source schema.
    if kind=='LEGACY_P10':
        legacy=unit['legacy_unit'];project=Path(unit['legacy_root']).parent.parent
        if legacy['source_kind']=='ANALYTIC_FIXTURE':
            b=typed_binding(inside(project,legacy['artifact']),'MASK_LEGACY_FIXTURE',
                            expected_sha256=legacy['artifact_sha256'],media_type='application/x-npz')
            require(_environment(unit)=='SYNTHETIC','ANATOMICAL_QC_GEOMETRY','Чужой analytic fixture.')
            with np.load(check_binding(b),allow_pickle=False) as data:
                labels=data['labels'];support=data['support']
            return labels,support,[b]
        if legacy['source_kind']=='P09_PREDICTION':
            folder=inside(project,legacy['prediction'])
            mb=typed_binding(folder/'inference_manifest.json','MASK_LEGACY_P09_MANIFEST',
                             expected_sha256=legacy['inference_manifest_sha256'])
            manifest=read(check_binding(mb))
            require(manifest.get('coverage',{}).get('complete') is True
                    and manifest.get('context_shape')==list(shape)
                    and manifest.get('ids_preserved_from_context') is True,
                    'ANATOMICAL_QC_GEOMETRY','Не подтверждена P09/1 support прежней версии.')
            result=[]
            for name,dtype,sh in (('labels_context.ome.tif',np.uint32,shape),
                  ('valid_support_core.ome.tif',np.uint8,(len(unit['grid']['core_source_z']),*shape[1:]))):
                b=typed_binding(inside(folder,name),'MASK_LEGACY_P09_ARRAY',
                                 expected_sha256=manifest['files'][name],media_type='image/tiff')
                result.append((_read_tiff(b,sh,dtype),b))
            require(bool(np.all(result[1][0]==1)),'ANATOMICAL_QC_GEOMETRY','P09/1 требует full rectangle.')
            return result[0][0],np.ones(shape,np.uint8),[mb,result[0][1],result[1][1]]
    raise RouteError('ANATOMICAL_QC_GEOMETRY','Нет подтверждённой наблюдаемой опоры.')

def _voxel_membership(point,grid,support):
    xyz=[lattice_index(v,o,d) for v,o,d in zip(point,grid['origin_xyz_um'],grid['spacing_zyx_um'][::-1])]
    x,y,z=xyz
    return (z in grid['core_source_z'] and 0<=y<support.shape[1] and 0<=x<support.shape[2]
            and bool(support[z-grid['context_source_z'][0],y,x]))


def _lattice_population(labels,grid):
    context=Counter();core=Counter();planes=defaultdict(list);zs=set(grid['core_source_z'])
    for i,z in enumerate(grid['context_source_z']):
        ids,counts=np.unique(labels[i],return_counts=True)
        for id_,n in zip(ids,counts):
            if id_:
                k=int(id_);n=int(n);context[k]+=n;planes[k].append(z)
                if z in zs:core[k]+=n
    return context,core,planes


def _zero_intersection_row(labels,support,grid,oid,observed_edge):
    """Recover a disconnected halo ID whose original bbox anchor falls in CORE."""
    from .measurement_geometry import _shape
    positions=np.nonzero(labels==oid)
    box=tuple(slice(int(v.min()),int(v.max())+1) for v in positions)
    mask=labels[box]==oid
    p=np.asarray(grid['spacing_zyx_um'],float)
    origin=np.asarray(grid['origin_xyz_um'],float).copy()
    origin[:2]+=[box[2].start*p[2],box[1].start*p[1]]
    zs=grid['context_source_z'][box[0].start:box[0].stop]
    geom=_shape(mask,p,origin[::-1],zs)
    complete=not bool(np.any(mask&observed_edge[box]))
    if not _voxel_membership(geom['anchor_xyz_um'],grid,support):return None
    return dict(id=oid,context=geom,core=dict(voxel_count=0,volume_um3=0.,occupied_source_z=[]),
                observed_complete=complete,anchor_in_core=True,
                flags=['ANCHOR_WITHOUT_CORE_INTERSECTION']+([] if complete else ['OBSERVED_BOUNDARY_OR_INVALID_SUPPORT']),
                largest_component_fraction_6=None)


def lattice_rows(labels,support,grid,*,rows=None,geometry=None,max_voxels=134217728,boundary=lambda:None):
    """Reuse committed geometry, reconcile counts, recover anchored-only IDs.

    Existing Analysis rows are intersecting IDs. The new diagnostic denominator
    additionally requires an anchor in the actually observed CORE support, and
    even a zero-intersection ID may have its bbox anchor there. The source
    Analysis and its original count definition are never changed.
    """
    from .analysis_geometry import measure,validate
    from scipy.ndimage import binary_erosion,generate_binary_structure
    p,_,inds=validate(labels,support,grid,max_voxels=max_voxels)
    facts=grid_facts(grid)
    context,core,planes=_lattice_population(labels,grid)
    boundary()
    saved=rows is not None
    if rows is None:
        rows,geometry=measure(labels,support,grid,max_voxels=max_voxels,max_mesh_voxels=0)
    else:
        rows=deepcopy(rows)
    observed=int(np.count_nonzero(support[inds]));foreground=sum(core.values())
    require(len(rows)==len(core) and {o['id'] for o in rows}==set(core)
            and volume_voxels(geometry['V_full_um3'],grid,maximum=facts['core_voxels_max'],positive=True)==observed
            and volume_voxels(geometry['V_mask_core_um3'],grid,maximum=observed)==foreground,
            'ANATOMICAL_QC_GEOMETRY','Сохранённый CORE не совпадает с опорой и масками.')
    edge=None;boxes=None;indices={}
    if saved:
        from scipy.ndimage import find_objects
        require(geometry.get('N_intersect')==len(rows)
                and geometry.get('N_anchor')==sum(r.get('anchor_in_core') is True for r in rows),
                'ANATOMICAL_QC_GEOMETRY','Сохранённый source count не согласован.')
        ids=np.asarray([0,*sorted(context)],dtype=np.uint32)
        indices={int(v):i-1 for i,v in enumerate(ids) if v}
        compact=np.empty(labels.shape,np.int32)
        for i in range(len(labels)):
            boundary();compact[i]=np.searchsorted(ids,labels[i])
        boxes=find_objects(compact);del compact
        edge=~binary_erosion(support.astype(bool),structure=generate_binary_structure(3,1),border_value=0)
    for row in rows:
        boundary()
        oid=row['id'];c=row['context'];cr=row['core']
        require(type(row.get('observed_complete')) is bool and type(row.get('anchor_in_core')) is bool
                and c['occupied_source_z']==planes[oid]
                and c['voxel_count']==context[oid] and cr['voxel_count']==core[oid]
                and volume_voxels(c['volume_um3'],grid,maximum=facts['context_voxels_max'],positive=True)==context[oid]
                and volume_voxels(cr['volume_um3'],grid,maximum=observed)==core[oid],
                'ANATOMICAL_QC_GEOMETRY','Сохранённая геометрия объекта не совпадает с маской.',object_id=oid)
        if saved:
            box=boxes[indices[oid]]
            origin=np.asarray(grid['origin_xyz_um'],float)
            origin[2]+=grid['context_source_z'][0]*p[0]
            lower=origin+np.asarray([b.start for b in box[::-1]])*p[::-1]
            upper=origin+np.asarray([b.stop for b in box[::-1]])*p[::-1]
            anchor=(lower+upper)/2
            complete=not bool(np.any((labels[box]==oid)&edge[box]))
            require(np.allclose(c['anchor_xyz_um'],anchor,rtol=1e-12,atol=1e-9)
                    and row['observed_complete']==complete,
                    'ANATOMICAL_QC_GEOMETRY','Сохранённый якорь/полнота не совпали с опорой.',object_id=oid)
        # Preserve the saved bbox anchor. Only its support membership is
        # evaluated anew; no redefinition of the position/centroid.
        row['anchor_in_core']=_voxel_membership(c['anchor_xyz_um'],grid,support)
        row['flags']=list(row.get('flags',[]))
    missing=[oid for oid in sorted(set(context)-set(core))
             if grid['core_source_z'][0] <= (planes[oid][0]+planes[oid][-1]+1)/2 <
                grid['core_source_z'][-1]+1]
    if missing:
        if edge is None:edge=~binary_erosion(support.astype(bool),structure=generate_binary_structure(3,1),border_value=0)
        for oid in missing:
            boundary()
            row=_zero_intersection_row(labels,support,grid,oid,edge)
            if row is not None:rows.append(row)
    sp=dict(kind='FULL_RECTANGULAR') if observed==facts['core_voxels_max'] else dict(
        kind='NONRECTANGULAR_EXACT',sha256=hashlib.sha256(np.ascontiguousarray(support[inds],dtype=np.uint8).tobytes()).hexdigest())
    if not np.all(support):sp['context_sha256']=hashlib.sha256(np.ascontiguousarray(support,dtype=np.uint8).tobytes()).hexdigest()
    return sorted(rows,key=lambda o:o['id']),dict(observed_voxels=observed,foreground_voxels=foreground,
        support_profile=sp,source_N_rectangular_anchors=geometry.get('N_anchor'))


def _verified_object_raw(row,native):
    fl=row.get('fluorescence') or {}
    raw=fl.get('context')
    if not native or fl.get('source_identity')!=native['file']['sha256'] or not isinstance(raw,dict):
        return None,None,fl.get('reason') or 'NATIVE_RAW_PROVENANCE_UNAVAILABLE'
    volume=raw.get('V_um3')
    # A committed object measurement must match the CONTEXT physical volume,
    # not CORE or an arbitrary resampled region.
    if not (number(volume) and math.isclose(volume,row['context']['volume_um3'],rel_tol=1e-9,abs_tol=1e-8)
            and raw.get('state') in ('OBSERVED','OBSERVED_UNCALIBRATED')
            and fl.get('context_scope') in ('COMPLETE_OBSERVED_MASK','OBSERVED_FRAGMENT_ONLY')
            and nonempty(fl.get('unit')) and raw.get('unit')==fl['unit']):
        return None,None,'NATIVE_RAW_CONTEXT_MISMATCH'
    if row['observed_complete'] and fl['context_scope']!='COMPLETE_OBSERVED_MASK':
        return None,None,'NATIVE_RAW_CONTEXT_MISMATCH'
    return raw,fl.get('background') or {},None


def _whole_range(raw_result,native,volume,authority='VERIFIED_COMMITTED_NATIVE'):
    why='RAW_CORE_RANGE_UNAVAILABLE'
    if raw_result and native and raw_result.get('source_identity')==native['file']['sha256'] \
            and raw_result.get('state')=='OBSERVED':
        raw=raw_result.get('whole_core') or {}
        if number(raw.get('V_um3')) and math.isclose(raw['V_um3'],volume,rel_tol=1e-9,abs_tol=1e-8):
            if number(raw.get('P10')) and number(raw.get('P95')) and raw['P95']>=raw['P10'] and nonempty(raw.get('unit')):
                return dict(P10=float(raw['P10']),P95=float(raw['P95']),unit=raw['unit'],
                            source_sha256=native['file']['sha256'],authority=authority)
        else:why='RAW_CORE_SUPPORT_MISMATCH'
    return dict(reason=why)


def _acquisition(plan,u):
    n=u.get('native') or {}
    return n.get('acquisition_family') or plan.get('profiles',{}).get('acquisition_family')


def _anatomy(plan,u):
    # Only an already registered numerical stratum is consulted. The operator
    # never opens a section overview or requires one to run the diagnostic.
    reg=plan.get('profiles',{}).get('anatomical_registration')
    if reg:
        from .analysis_registration import map_point
        try:
            result=map_point(u['grid']['origin_xyz_um'],u,reg)
            if not result.get('reason') and result.get('anatomy'):
                return identity(dict(anatomy=result['anatomy'],side=result.get('side'),
                                     registration_id=result.get('profile_id')))
        except (RouteError,OSError,KeyError,TypeError,ValueError):
            pass
    return None


def _prepare(root,scope,profile,plan,ledger,unit,boundary):
    from .analysis import read_unit,_siblings
    from .analysis_native import measure_stream
    source=_source(unit,plan);grid=unit['grid'];facts=compatible_grid(profile,grid)
    require(_unit_release(unit)==scope['release'],'ANATOMICAL_QC_RELEASE','Выпуск сцены изменился.')
    bindings=_mask_bindings(unit)
    saved=None;rows=None;original_geometry=None
    entry=ledger['units'][unit['key']]
    if entry.get('state')=='DONE':
        folder=Path(root)/'units'/unit['key']
        commit_data=verify_commit(folder,binding=dict(plan_id=plan['id'],unit_key=unit['key']),kind='UNIT')
        require(entry.get('commit_id')==commit_data['id'],'ANATOMICAL_QC_UNIT_CHANGED','Ledger/UNIT commit не совпали.')
        saved,rows=read_unit(root,unit,objects=True)
        original_geometry=saved['geometry']
        for name in ('commit.json','result.json'):
            bindings.append(dict(typed_binding(folder/name,'ANALYSIS_COMMITTED_UNIT'),availability='LOCAL'))
        for shard in saved['objects']['shards']:
            bindings.append(dict(typed_binding(inside(folder,shard['file']),'ANALYSIS_OBJECT_ROWS',
                expected_sha256=shard['sha256'],media_type='application/x-ndjson'),availability='LOCAL'))
    budget=plan.get('resources',{}).get('RAM_MiB',2048)
    maximum=min(int(budget*1024**2/48),134217728)
    labels,support,extra=_load_arrays(root,unit,saved,boundary=boundary,maximum=maximum);bindings.extend(extra)
    measured,geometry=lattice_rows(labels,support,grid,rows=rows,geometry=original_geometry,
                                    max_voxels=min(maximum,134217728),boundary=boundary)
    native,raw_reason=_native(unit,source);acquisition=_acquisition(plan,unit)
    raw_result=(saved or {}).get('raw')
    raw_online=False
    if native:
        b=binding_record(native['file'],'NATIVE_RAW');bindings.append(b)
        raw_online=b['availability']=='LOCAL'
    eligible=[r for r in measured if r['anchor_in_core'] and r['observed_complete']]
    # Existing closed raw records take precedence. Recompute only objects
    # with missing provenance/signal, not saturated or unsupported valid
    # measurements. New geometry (including anchored-only IDs) is eligible.
    # The native background recipe excludes the three compatible channels.
    # Bind siblings even for previously committed C, so a changed/recovered
    # support cannot be mistaken for the same diagnostic evidence.
    siblings=_siblings(plan,unit);union_siblings=[]
    if len(siblings)==3 and {s['target'] for s in siblings}==set(TARGETS):
        union_siblings=[s for s in siblings if s['key']!=unit['key']]
        for sibling in union_siblings:
            bindings.extend(_mask_bindings(sibling))
    raw_authority='NATIVE_RAW_REGISTERED' if native else raw_reason
    whole_volume=geometry['observed_voxels']*facts['voxel_um3']
    range_=_whole_range(raw_result,native,whole_volume)
    missing=[]
    for r in eligible:
        raw,bg,_=_verified_object_raw(r,native)
        if raw is None or (raw_online and union_siblings and (bg or {}).get('reason')=='REQUIRED_CHANNEL_MASKS_MISSING'):
            missing.append(r)
    # Never recalculate valid C or replace intrinsically insufficient support.
    # If a missing sibling or native file becomes available, its binding
    # changes the evidence and the addressed missing objects can be measured.
    measured_ids=set()
    if raw_online and (missing or 'P10' not in range_ or saved is None):
        union=None
        if union_siblings and all(s['grid']==grid for s in union_siblings):
            candidate=labels>0;compatible=True
            for sibling in union_siblings:
                sibling_saved=None
                try:
                    try:
                        other,observed,extra=_load_arrays(root,sibling,None,boundary=boundary,maximum=maximum)
                    except (FileNotFoundError,OSError):
                        if ledger['units'][sibling['key']].get('state')!='DONE':raise
                        sibling_saved=read_unit(root,sibling)
                        other,observed,extra=_load_arrays(root,sibling,sibling_saved,boundary=boundary,maximum=maximum)
                    bindings.extend(extra)
                    if not np.array_equal(observed,support):compatible=False;break
                    candidate|=other>0
                    del other,observed
                except Cancelled:raise
                except (OSError,RouteError) as err:
                    if getattr(err,'code',None) in ('ANALYSIS_SOURCE_CHANGED','ANATOMICAL_QC_SOURCE_CHANGED','ANALYSIS_SOURCE_BUSY'):raise
                    compatible=False;break
            if compatible:union=candidate
        # Retain previously valid native rows if a transient read fails.
        trial=deepcopy(missing)
        try:
            raw_result=measure_stream(labels,support,grid,trial,native,all_masks=union,boundary=boundary)
            for r,m in zip(missing,trial,strict=True):
                if _verified_object_raw(m,native)[0] is not None:
                    r['fluorescence']=m['fluorescence'];measured_ids.add(r['id'])
            rr=_whole_range(raw_result,native,whole_volume,authority='VERIFIED_NATIVE_SOURCE')
            if 'P10' in rr:range_=rr
        except Cancelled:raise
        except (OSError,RouteError,ValueError) as err:
            why=getattr(err,'code',type(err).__name__)
            if why in ('ANALYSIS_SOURCE_CHANGED','ANALYSIS_SOURCE_BUSY'):raise
            raw_reason=why;raw_authority='NATIVE_RAW_READ_FAILED:'+why
    obj=[]
    for row in measured:
        raw,bg,why=_verified_object_raw(row,native)
        fl=row.get('fluorescence') or {}
        authority=('VERIFIED_COMMITTED_NATIVE' if saved else 'VERIFIED_NATIVE_SOURCE') if raw is not None else None
        if raw is not None and row['id'] in measured_ids:authority='VERIFIED_NATIVE_SOURCE'
        photo=photometry(raw,bg,eligible_geometry=row['anchor_in_core'] and row['observed_complete'],
            authority=authority,source_sha256=source['sha256'] if authority else None,
            reason=raw_reason or why,unit=fl.get('unit'),acquisition_family=acquisition)
        c=row['context'];cr=row['core']
        obj.append(object_record(id=int(row['id']),key=row.get('object_key'),
            anchor_xyz_um=c['anchor_xyz_um'],anchor_in_core=row['anchor_in_core'],
            observed_complete=row['observed_complete'],context_voxels=int(c['voxel_count']),
            core_voxels=int(cr['voxel_count']),occupied_source_z=c['occupied_source_z'],
            photo=photo,flags=row.get('flags',()),largest_component_fraction_6=row.get('largest_component_fraction_6')))
    _fresh_bindings(bindings)
    return evidence(scope,profile,scene_id=unit['scene_id'],unit_key=unit['key'],source=source,grid=grid,
        geometry=geometry,objects=obj,bindings=bindings,acquisition_family=acquisition,
        anatomical_stratum=_anatomy(plan,unit),raw_range=range_,
        geometry_authority='COMMITTED_ANALYSIS_AND_EXACT_MASKS' if saved else 'ACCEPTED_MASK_GEOMETRY',
        raw_authority=raw_authority)


def scene_evidence(root,scope,profile,plan,ledger,scene_id,unit,missing_reason=None,*,boundary=lambda:None):
    """Produce a blocked row on a per-scene input failure, never counterfeit zeros."""
    boundary()
    if unit is None or unit.get('state')!='READY':
        return unavailable_evidence(scope,profile,scene_id=scene_id,unit_key=unit['key'] if unit else None,
            state=missing_reason or 'MISSING_CHANNEL',reason=(unit or {}).get('reason') or missing_reason or 'MASK_NOT_RETURNED')
    try:
        return _prepare(root,scope,profile,plan,ledger,unit,boundary)
    except Cancelled:
        raise
    except (RouteError,OSError,KeyError,TypeError,ValueError,IndexError,OverflowError) as error:
        return unavailable_evidence(scope,profile,scene_id=scene_id,unit_key=unit['key'],
            state='BLOCKED_INPUT',reason=getattr(error,'code',type(error).__name__))


@contextmanager
def _lock(root):
    """Hold a shared Analysis reader and exclusive, separate AQ01 writer."""
    folder=Path(root)/'anatomical_qc'
    folder.mkdir(exist_ok=True)
    with (Path(root)/'owner.lock').open('rb') as source, (folder/'.lock').open('a+b') as dest:
        try:
            fcntl.flock(source,fcntl.LOCK_SH|fcntl.LOCK_NB)
            fcntl.flock(dest,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RouteError('ANATOMICAL_QC_BUSY','Analysis или диагностика уже выполняется.') from error
        yield folder


def _put(folder,value,schema):
    verify_sealed(value,schema)
    path=Path(folder)/(value['id']+'.json')
    if path.exists():
        require(read(path)==value,'ANATOMICAL_QC_STORAGE','Изменён immutable артефакт диагностики.')
    else:
        atomic_json(path,value)
    return path


def _get(folder,id_,schema):
    require(sha(id_),'ANATOMICAL_QC_STORAGE','Неверный ID артефакта.')
    value=verify_sealed(read(Path(folder)/(id_+'.json')),schema)
    require(value['id']==id_,'ANATOMICAL_QC_STORAGE','Файл принадлежит другому артефакту.')
    return value


def _fresh_train(profile):
    for ref in (profile.get('train_witness') or {}).get('references',[]):
        _fresh_bindings(ref['bindings'])


def _operator():
    root=Path(__file__).parent
    names=[p.name for p in root.glob('analysis_anatomical_qc*.py')]
    names+=['analysis_geometry.py','measurement_geometry.py','analysis_native.py','measurement_background.py',
            'measurement_raw.py','analysis_sources.py','analysis_received.py','analysis.py','analysis_contracts.py',
            'analysis_registration.py','analysis_plan_cache.py','learning_application_analysis.py','xy_volume_input.py',
            'xy_volume_check.py','core.py']
    return identity(dict(code={n:file_hash(root/n) for n in sorted(set(names))},
        runtime=dict(Python=list(sys.version_info[:3]),**{n:importlib.metadata.version(n) for n in
                     ('numpy','scipy','tifffile','scikit-image','aicspylibczi')})))


def prepare_queue(root,profile,*,generation_id=None,variant=None,manual=(),
                  boundary=lambda:None,progress=lambda **kw:None):
    """Resumable numerical queue. No decisions, exports or legacy writes.

    Verified completed evidence is checkpointed per scene. A new plan/profile,
    ledger revision or operator creates a new request; missing/blocked or
    changed inputs are revisited, never silently declared complete.
    """
    root=Path(root).resolve()
    with _lock(root) as folder:
        scope,selected,missing,plan,ledger=scope_for_run(root,profile,generation_id=generation_id,variant=variant)
        _fresh_train(profile)
        _put(folder/'profiles',profile,PROFILE);_put(folder/'scopes',scope,SCOPE)
        request=identity(dict(scope_id=scope['id'],profile_id=profile['id'],operator=_operator(),
                              ledger_units=ledger['units']))
        checkpoints=folder/'checkpoints'/request
        completed=[]
        items=scope['roster']
        for i,r in enumerate(items):
            boundary();scene=r['scene_id'];progress(stage='FEATURES',completed=i,total=len(items),scene_id=scene)
            cp=checkpoints/(identity(scene)+'.json');old=None
            if cp.is_file():
                try:
                    ref=read(cp)
                    require(ref.get('request_id')==request and ref.get('scene_id')==scene,'ANATOMICAL_QC_CHECKPOINT','Чужой checkpoint.')
                    old=_get(folder/'evidence',ref['evidence_id'],EVIDENCE)
                    validate_evidence(old,scope,profile)
                    require(old['scene_id']==scene and old['state'] in ('OBSERVED','VALID_EMPTY'),
                            'ANATOMICAL_QC_CHECKPOINT','Незавершённый checkpoint.')
                    _fresh_bindings(old['bindings'])
                    require(not (old.get('raw_authority') or '').startswith('NATIVE_RAW_READ_FAILED:'),
                            'ANATOMICAL_QC_CHECKPOINT','Повторяемый сбой native чтения.')
                    # Some missing optional RAW may now be repairable. The
                    # captured external binding is part of the checkpoint;
                    # absent registration requires a new frozen plan.
                except (RouteError,OSError,KeyError,ValueError):
                    old=None
            if old is None:
                old=scene_evidence(root,scope,profile,plan,ledger,scene,selected.get(scene),missing.get(scene),boundary=boundary)
                _put(folder/'evidence',old,EVIDENCE)
                atomic_json(cp,dict(request_id=request,scene_id=scene,evidence_id=old['id']))
            completed.append(old['id'])
        progress(stage='RANK',completed=len(items),total=len(items))
        q=build_queue(scope,profile,(_get(folder/'evidence',eid,EVIDENCE) for eid in completed),manual=manual,boundary=boundary)
        # Recheck the exact frozen plan and unit ledger before making a complete
        # queue visible. No queue ever contains a prefix of the expected roster.
        from .analysis import read_run
        plan2,ledger2,_=read_run(root)
        require(plan2['id']==plan['id'] and ledger2['units']==ledger['units'],'ANATOMICAL_QC_INPUT_CHANGED','Изменились редакции входов.')
        check_binding(scope['source_binding']);_fresh_train(profile)
        for eid in completed:
            boundary();_fresh_bindings(_get(folder/'evidence',eid,EVIDENCE)['bindings'])
        _put(folder/'queues',q,QUEUE)
        progress(stage='COMPLETE',completed=len(items),total=len(items),queue_id=q['id'],status=q['status'])
        return q


def read_queue(root,queue_id,*,fresh=False,boundary=lambda:None):
    """Read exact historical evidence; optionally check current addressed bytes."""
    folder=Path(root)/'anatomical_qc'
    q=_get(folder/'queues',queue_id,QUEUE)
    scope=_get(folder/'scopes',q['scope_id'],SCOPE);profile=_get(folder/'profiles',q['profile_id'],PROFILE)
    validate_scope(scope);validate_profile(profile)
    if fresh:
        check_binding(scope['source_binding']);_fresh_train(profile)
        from .analysis import read_run
        plan,ledger,_=read_run(root)
        require(plan['id']==scope['plan_id'] and identity(ledger['units'])==scope['source_revision'],
                'ANATOMICAL_QC_INPUT_CHANGED','Изменилась редакция Analysis ledger.')
    def records():
        for scene,eid in sorted(q['evidence_ids'].items()):
            boundary()
            e=_get(folder/'evidence',eid,EVIDENCE)
            require(e['scene_id']==scene,'ANATOMICAL_QC_STORAGE','Подменено evidence map.')
            if fresh:_fresh_bindings(e['bindings'])
            yield e
    value=build_queue(scope,profile,records(),manual=q['manual'],boundary=boundary)
    require(value==q,'ANATOMICAL_QC_STORAGE','Изменён профиль, доказательство или состав очереди.')
    if fresh:
        p2,l2,_=read_run(root)
        require(p2['id']==scope['plan_id'] and identity(l2['units'])==scope['source_revision'],
                'ANATOMICAL_QC_INPUT_CHANGED','Analysis ledger изменился во время чтения.')
        check_binding(scope['source_binding']);_fresh_train(profile)
    return q
