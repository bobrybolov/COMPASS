"""Relocate field inputs by the immutable numerical snapshot's SHA and addresses."""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import numpy as np
import tifffile

from . import analysis_field_geometry as G, analysis_input_passport as P, analysis_summary_profiles as S
from .analysis_contracts import SCHEMAS, TARGETS, application_scope, inside, require, verify_sealed
from .analysis_dataset_math import FILTERS, kept
from .core import Cancelled, RouteError, check_cancel
from . import measurement_guard_auto as H


def _relative_components(values):
    return all(isinstance(v,str) and v not in ('','.','..') and Path(v).name==v for v in values)


def _file_for(ref, unit, assets):
    if not P._file_declared(ref):
        return None
    path = Path(ref['path'])
    if assets is None:
        return path if path.is_absolute() and path.is_file() else None
    parts=(unit['scene_id'],unit['target'],unit.get('mode'),unit.get('method'))
    names=[ref['sha256']+'.tif']
    if _relative_components(parts):
        folder='/'.join(('project',*parts))
        names.extend((folder+'/'+path.name, folder+'/input/'+path.name))
    upstream=Path((unit.get('upstream') or {}).get('path','unit.json')).parent.name
    if _relative_components((upstream,path.name)):
        names.extend((f'units/{upstream}/{path.name}',f'units/{upstream}/input/{path.name}'))
    for name in names:
        candidate=inside(assets,name)
        if candidate.is_file():
            return candidate
    return None


def _read_array(ref, unit, assets, *, support, cancel):
    grid=unit['grid']
    path=_file_for(ref,unit,assets)
    code='FIELD_OBSERVED_MISSING' if support else 'FIELD_LABELS_MISSING'
    require(path is not None,code,'Файл наблюдаемой опоры отсутствует.' if support else 'Файл исходных меток отсутствует.')
    data,_=P._read_bytes(path,128*1024**2,ref['sha256'],size=ref['bytes'])
    check_cancel(cancel)
    shape=(len(grid['context_source_z']),*grid['shape_yx'])
    with tifffile.TiffFile(BytesIO(data)) as file:
        require(len(file.series)==1,'FIELD_TIFF_SERIES','В файле несколько серий.')
        series=file.series[0]
        one=shape[0]==1 and series.axes=='YX' and tuple(series.shape)==shape[1:]
        same=series.axes=='ZYX' and tuple(series.shape)==shape
        require(one or same,'FIELD_TIFF_AXES','Оси или размеры TIFF не совпали с зарегистрированной ZYX.')
        allowed=series.dtype.kind in 'bui' if support else series.dtype==np.uint32
        require(allowed,'FIELD_TIFF_DTYPE','Данные опоры или маски имеют неподдерживаемый тип.')
        array=series.asarray()
    check_cancel(cancel)
    if one:
        array=array[None]
    if support:
        require(np.isin(array,[0,1]).all(),'FIELD_OBSERVED','Карта наблюдения должна содержать 0 или 1.')
        array=array.astype(bool,copy=False)
    return array


def _archived_rectangle(unit):
    if unit.get('observed_support_authority')!='EXACT_SHA_RECOVERED_NATIVE_RECTANGLE':
        return False
    grid=unit['grid']
    native=unit.get('native') or {}
    scene=native.get('scene') if isinstance(native,dict) else None
    if not isinstance(scene,dict) or native.get('registration')!='VERIFIED_SAME_SOURCE_SCENE_AXES':
        return False
    origin=native.get('origin_xyz_um')
    spacing=native.get('spacing_zyx_um')
    shape=scene.get('shape_yx')
    planes=native.get('source_z')
    if not all(isinstance(v,(tuple,list)) and len(v)==n and all(type(x) in (int,float) and np.isfinite(x) for x in v)
               for v,n in ((origin,3),(spacing,3),(shape,2))):
        return False
    return (scene.get('id')==unit['scene_id'] and isinstance(planes,(tuple,list)) and
            all(type(i) is int for i in planes) and set(grid['context_source_z'])<=set(planes)
            and all(type(i) is int and i>0 for i in shape) and min(spacing)>0
            and np.allclose(grid['origin_xyz_um'],origin,rtol=0,atol=1e-9)
            and np.allclose(np.multiply(grid['shape_yx'],grid['spacing_zyx_um'][1:]),
                            np.multiply(shape,spacing[1:]),rtol=0,atol=1e-8)
            and grid['spacing_zyx_um'][0]==spacing[0])


def _manifest(source):
    p=source.passport
    require(source.directory is not None,'FIELD_SNAPSHOT_PATH','Откройте численный снимок с его манифестом.')
    root=source.directory
    raw,_=P._read_bytes(inside(root,'snapshot.json'),32*1024**2,p['manifest_sha256'])
    snapshot=verify_sealed(P._json(raw),P.SNAPSHOT)
    raw,_=P._read_bytes(inside(root,'commit.json'),32*1024**2,p['commit_sha256'])
    commit=verify_sealed(P._json(raw),'compass.analysis-commit/1')
    return snapshot,commit['files']


class ObjectReader:
    """Verify the lookup once. Keep a bounded cache of addressed source shards."""
    def __init__(self,source,snapshot,files,*,cache=False):
        self.root,self.snapshot_id,self.files = source.directory,snapshot['snapshot_id'],files
        ref = snapshot.get('lookup') or {}
        self.table = snapshot['tables'].get('OBJECTS')
        self.index = None
        if self.table and ref.get('file'):
            path = inside(self.root,ref['file'])
            if path.is_file():
                require(files.get(ref['file'])==ref['sha256'],'FIELD_LOOKUP','Опись ID отличается от снимка.')
                data,_ = P._read_bytes(path,32*1024**2,ref['sha256'])
                self.index = verify_sealed(P._json(data),'compass.dataset-analysis-lookup/1')['tables']['OBJECTS']
        self.read_part = lru_cache(maxsize=3)(self._read_part) if cache else self._read_part

    def _read_part(self,name,size,digest,count):
        file='tables/'+name
        require(self.files.get(file)==digest,'FIELD_LOOKUP','Часть описи не совпала с манифестом.')
        data,_=P._read_bytes(inside(self.root,file),32*1024**2,digest,size=size)
        lines=list(BytesIO(data))
        require(len(lines)==count and data.endswith(b'\n'),'FIELD_LOOKUP',
                'Не совпало число строк в части описи объектов.')
        return lines

    def rows(self,scene,expected_units,cancel):
        if self.index is None:
            return None
        addresses=self.index['scene_id'].get(scene,())
        offsets={}
        for name,line in addresses:
            offsets.setdefault(name,set()).add(line)
        parts=[s for s in self.table['shards'] if s['file'] in offsets]
        require(len(parts)==len(offsets) and len(addresses)==sum(map(len,offsets.values())),
                'FIELD_LOOKUP','Адрес ID повторяется или отсутствует в таблице снимка.')
        if any(not inside(self.root,'tables/'+s['file']).is_file() for s in parts):
            return None
        rows={key:{} for key in expected_units}
        for part in parts:
            check_cancel(cancel)
            name,digest,count=part['file'],part['sha256'],part['rows']
            wanted=offsets[name]
            require(all(type(i) is int and 0<=i<count for i in wanted),
                    'FIELD_LOOKUP','Адрес строки объекта не совпал с манифестом.')
            lines=self.read_part(name,part['bytes'],digest,count)
            for i in sorted(wanted):
                check_cancel(cancel)
                raw=lines[i]
                obj=P._json(raw)
                require(obj['scene_id']==scene and obj['snapshot_id']==self.snapshot_id,
                        'FIELD_OBJECT_SCOPE','Чужая сцена или редакция в описи ID.')
                key=obj['source_unit_key']
                if key not in rows:
                    continue
                require(obj['target']==expected_units[key] and type(obj['id']) is int
                        and 0<obj['id']<2**32 and obj['id'] not in rows[key],
                        'FIELD_OBJECT_SCOPE','Чужой или повторный ID в описи поля.')
                rows[key][obj['id']]=dict(obj,source=dict(file='tables/'+name,line=i+1,
                    sha256=digest,row_sha256=sha256(raw).hexdigest()))
        return rows


AUTO_REFERENCE = object()


def _reference(source, snapshot, path, project_directory, frozen, expected, common, cancel):
    p = source.passport
    projects = {p['source_project_id']}
    if p['project']['state']=='REGISTERED':
        projects.add(p['project']['canonical_project_id'])
    environment = H.environment_kind(p.get('environment'))
    plan_id = snapshot['source_plan_id']

    def checked(profile, binding, status=None):
        if profile:
            H.check_reference(profile,projects,environment,scope=(binding or {}).get('scope'))
        if expected is not AUTO_REFERENCE:
            require(binding==expected,'FIELD_GUARD_REVISION',
                    'Подключите закреплённый эталон P10 этой редакции сводки.')
        return profile,binding,status

    if expected is None:
        # A saved calculation without a reference must keep its exact domain.
        return None,None,None
    if frozen is not None:
        require(expected is not AUTO_REFERENCE and expected['plan_id']==plan_id
                and expected['reference_id']==frozen.get('id'),
                'FIELD_GUARD_REVISION','Эталон P10 не совпал со сводкой.')
        return checked(frozen,expected)
    if common is None and getattr(source,'experiment',None):
        from .experiment_p10 import resolve
        common=resolve(source.experiment,p['source_project_id'],environment)
    if common:
        profile,scope=common
        return checked(profile,dict(plan_id=plan_id,sha256=scope['id'],reference_id=profile['id'],
                                    origin='EXPERIMENT_COMMON_TRAIN',scope=scope))
    if path:
        raw,sha = P._read_bytes(Path(path),64*1024**2)
        plan = verify_sealed(P._json(raw),SCHEMAS['plan'])
        require(plan['id']==plan_id and plan['project_id']==p['source_project_id'],
                'FIELD_GUARD_PLAN','План P10 относится к другой редакции анализа.')
        profile = plan['profiles'].get('guard')
        if profile or expected is not AUTO_REFERENCE:
            binding=dict(plan_id=plan_id,sha256=sha,reference_id=profile['id'] if profile else None)
            if scope:=plan['profiles'].get('guard_scope'):
                binding['scope']=scope
            return checked(profile,binding,plan['profiles'].get('guard_resolution'))

    archived = snapshot['summary'].get('guard_profile')
    status = snapshot['summary'].get('guard_resolution')
    if archived:
        binding = dict(plan_id=plan_id,sha256=p['manifest_sha256'],reference_id=archived['id'],
                       origin='COMMITTED_NUMERIC_SNAPSHOT')
        if scope:=snapshot['summary'].get('guard_scope'):
            binding['scope']=scope
        return checked(archived,binding,status)

    addon = H.archive_binding(source,snapshot)
    if addon:
        profile, authority = addon['profile'],addon['authority']
        if authority['kind']=='SOURCE_PLAN':
            binding = dict(plan_id=plan_id,sha256=authority['sha256'],reference_id=profile['id'])
        else:
            binding = dict(plan_id=plan_id,sha256=addon['id'],reference_id=profile['id'],
                           origin='REGISTERED_TRAIN_ADDENDUM')
        return checked(profile,binding,addon['resolution'])

    if project_directory and environment in ('REAL','SYNTHETIC'):
        profile, live_status = H.from_project(project_directory,p['source_project_id'],environment,
            allowed_ids=projects,boundary=lambda:check_cancel(cancel))
        if profile:
            binding = dict(plan_id=plan_id,sha256=profile['id'],reference_id=profile['id'],
                           origin='CURRENT_PROJECT_TRAIN')
            return checked(profile,binding,live_status)
        status = live_status or status
    return checked(None,None,status)


class FieldInputs:
    def __init__(self,source,group,*,assets=None,plan=None,supplement=None,project_directory=None,
                 frozen_reference=None,expected_reference=AUTO_REFERENCE,common_reference=None,cache=False,cancel=None):
        self.source,self.group=source,group
        self.snapshot,self.files=_manifest(source)
        self.assets=Path(assets).expanduser().resolve() if assets else None
        require(self.assets is None or self.assets.is_dir(),'FIELD_ASSETS','Укажите папку с полученными масками.')
        self.reference,self.reference_source,self.guard_resolution=_reference(
            source,self.snapshot,plan,project_directory,frozen_reference,expected_reference,common_reference,cancel)
        self.unit_rows={(scene,t):r for (g,scene,t),r in source.units.items() if g==group}
        self.units={key:r.data for key,r in self.unit_rows.items()}
        self.targets=application_scope(self.units.values())
        self.common_operator_id=next(iter(self.units.values())).get('common_operator_id') if len(self.targets)==1 else None
        self.objects=ObjectReader(source,self.snapshot,self.files,cache=cache)
        self.supplement,self.supplement_source=S.open_supplement(supplement,source,self.units,cancel=cancel)

    def load(self,scene,cohort,*,filters=(),summary=False,frozen_field=None,cancel=None):
        return _load_field(self,scene,cohort,filters=filters,summary=summary,frozen_field=frozen_field,cancel=cancel)


def _load_field(inputs,scene,cohort,*,filters,summary,frozen_field,cancel):
    source=inputs.source
    p=source.passport
    addresses={t:inputs.unit_rows.get((scene,t)) for t in inputs.targets}
    require(all(addresses.values()),'FIELD_CHANNELS','В снимке не хватает физического описания поля.')
    units={t:row.data for t,row in addresses.items()}
    expected={u['unit_key']:t for t,u in units.items()}
    profiles=inputs.objects.rows(scene,expected,cancel)
    channels={}
    provenance={}
    for target,unit in units.items():
        check_cancel(cancel)
        grid=unit.get('grid')
        require(P._known_grid(grid) and grid.get('coordinate_convention')==G.COORDINATES,
                'FIELD_GRID',f'Не подтверждена сетка ZYX для {target}.')
        shape=(len(grid['context_source_z']),*grid['shape_yx'])
        require(np.prod(shape,dtype=object)<=G.MAX_GRID_CELLS,'FIELD_GRID_BUDGET','Поле превышает лимит геометрии.')
        errors={}
        observed=labels=None
        for key in ('support','labels'):
            ref=unit.get(key)
            try:
                if key=='support' and ref is None and _archived_rectangle(unit):
                    observed=np.ones(shape,bool)
                else:
                    value=_read_array(ref,unit,inputs.assets,support=key=='support',cancel=cancel)
                    if key=='support':
                        observed=value
                    else:
                        labels=value
            except Cancelled:
                raise
            except (RouteError,OSError,ValueError,RuntimeError) as error:
                errors[key]=getattr(error,'code','FIELD_TIFF_READ')
        exclusions={}
        anchors={}
        diagnostics=None
        reasons={}
        if profiles is not None and (labels is not None or summary):
            by_id=profiles[unit['unit_key']]
            if labels is not None:
                core_labels=np.unique(labels[G._core_indices(grid)])
                # Partial object tables cannot silently admit unsupported filter decisions.
                require(set(map(int,core_labels))-{0} <= set(by_id),
                        'FIELD_OBJECT_COVERAGE','Закреплённая опись не содержит все исходные ID в CORE.')
            if frozen_field is None:
                if summary:
                    reasons,diagnostics=S.mask_evidence(by_id,inputs.supplement.get(unit['unit_key']))
                    exclusions={f:frozenset(removed) for f,removed in reasons.items() if f in filters}
                else:
                    exclusions={f:frozenset(i for i,row in by_id.items() if not kept(row,f)) for f in filters}
            anchors={i:dict(object_key=row['object_key'],anchor_xyz_um=row['context']['anchor_xyz_um'],
                           source=row['source']) for i,row in by_id.items()}
        origin=dict(unit_key=unit['unit_key'],row=addresses[target].address,grid=grid,
            observed_support_authority=unit.get('observed_support_authority'),
            anchor_origin='COMMITTED_OBJECTS' if anchors else 'LABEL_BBOX',
            files={k:{'sha256':(unit.get(k) or {}).get('sha256'),'state':errors.get(k,'VERIFIED')}
                   for k in ('labels','support')},
            exclusions={k:sorted(v) for k,v in exclusions.items()})
        if frozen_field is not None:
            saved=frozen_field['source_channels'].get(target)
            keys=('unit_key','row','grid','observed_support_authority','anchor_origin','files')
            require(saved and all(saved[k]==origin[k] for k in keys) and labels is not None and observed is not None,
                    'COMMON_P10_MASKS_REQUIRED','Для общего P10 подключите исходные контекстные маски и опору поля.',
                    scene=scene,target=target,source_errors=errors)
            origin=saved
            exclusions={name:frozenset(ids) for name,ids in saved['exclusions'].items()}
        elif summary:
            origin['profile_diagnostics']=diagnostics
            origin['strict_exclusions']={str(i):why for i,why in reasons.get(S.STRICT,{}).items()}
        if inputs.common_operator_id and unit.get('environment_kind')=='SYNTHETIC' and not unit.get('native'):
            unit=dict(unit,native=dict(registration='VERIFIED_SAME_SOURCE_SCENE_AXES',
                spacing_zyx_um=grid['spacing_zyx_um'],coordinate_error_xyz_um=[0.,0.,0.],authority='SYNTHETIC_GRID'))
        channels[target]=G.Channel(unit,observed,labels,errors.get('labels'),exclusions,anchors)
        provenance[target]=origin
    binding=dict(snapshot_id=p['snapshot_id'],numeric_id=p['numeric_id'],source_project_id=p['source_project_id'],
        canonical_project_id=p['project']['canonical_project_id'],biological_unit_id=p['project']['biological_unit_id'],
        source_commit_sha256=p['commit_sha256'],scene_id=scene,analysis_group=inputs.group,
        cohort_id=cohort['id'],geometry='ACQUIRED_RECTILINEAR_VOXEL_INTERSECTION/1',
        anchor_index_rule='FROZEN_ANALYSIS_NORMALIZED_HALF_OPEN/1',channels=provenance)
    if summary:
        binding.update(profile_protocol_id=S.PROFILE_PROTOCOL['id'],supplement=inputs.supplement_source)
    return channels,binding


def open_field(source, scene, group, *, assets=None, plan=None, target_profile='ALL_IDS',
               donor_profile='ALL_IDS', cohort='ALL_EXPECTED', supplement=None, details=False,
               project_directory=None, frozen_reference=None, expected_reference=AUTO_REFERENCE,
               frozen_field=None, frozen_cohort=None, frozen_supplement=None, cancel=None):
    require(target_profile in S.PROFILES and donor_profile in S.PROFILES,
            'FIELD_PROFILE','Нужен существующий профиль объектов сводки.')
    detailed = details or bool(supplement) or S.STRICT in (target_profile,donor_profile)
    inputs=FieldInputs(source,group,assets=assets,plan=plan,supplement=supplement,cancel=cancel,
        project_directory=project_directory,frozen_reference=frozen_reference,expected_reference=expected_reference)
    rosters=({cohort:frozen_cohort} if frozen_cohort else
             S.field_rosters(source,inputs.snapshot,inputs.files,inputs.supplement,inputs.units) if cohort==S.BROAD else source.cohorts)
    require(cohort in rosters and scene in rosters[cohort]['scene_ids'],
            'FIELD_SCOPE','Нет поля в выбранном составе снимка.')
    filters=set(S.PROFILES if detailed else (target_profile,donor_profile))-{'ALL_IDS'}
    channels,binding=inputs.load(scene,rosters[cohort],filters=filters,summary=detailed,frozen_field=frozen_field,cancel=cancel)
    if frozen_field is not None:
        binding['supplement']=frozen_supplement
    return G.measure(channels,binding=binding,target_profile=target_profile,donor_profile=donor_profile,
                     reference=inputs.reference,reference_source=inputs.reference_source,details=detailed,cancel=cancel)
