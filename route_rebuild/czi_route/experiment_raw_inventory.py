"""Addressed M05b inventory. Inputs are CZI headers, journal evidence and observed Analysis."""
from __future__ import annotations
from collections import defaultdict
from datetime import datetime, timezone
import math
from pathlib import Path
import sqlite3

from . import experiment_comparison as C, experiment_manager as E
from . import experiment_raw_metadata as M, experiment_raw_repeats as R
from .analysis_contracts import TARGETS, identity, read, require, sealed, verify_sealed
from .analysis_input_passport import is_number, is_sha, open_source
from .core import RouteError, atomic_json, check_cancel, file_hash
from .czi import source_identity
from .reference_windows import current_core

REQUEST = 'compass.raw-inventory-request/1'
PACKET = 'compass.raw-inventory-packet/1'
INVENTORY = 'compass.raw-inventory/1'
ADMISSION = 'compass.raw-acquisition-admission/1'
FOLDER = 'raw-inventories'
SLOT = 'raw_inventories'
AUTHORITY = 'VERIFIED_SAME_SOURCE_SCENE_AXES'
DOMAIN = 'COMMON_CORE_OBSERVED_UNFILTERED'


def _member(member, base):
    project=base['projects'][member['project_id']]
    return {**{k:member.get(k) for k in ('project_id','biological_unit_id','environment','archived','values',
                                         'sample_id','observation_id','experimental_unit_id')},
            'label':member.get('label',project['title'])}


def _field(pid, scene_id, target, *, native=None, filename=None, locator=None, core_z=None, volume=None,
           archive=None, archive_statistics=None, eligible_grid=None, source_reason=None, roster_authority='PROJECT'):
    address = (native or {}).get('sha256')
    return dict(project_id=pid, scene_id=scene_id, target=target,
                field_id=identity(dict(project_id=pid,scene_id=scene_id)), source_sha256=address,
                native=native, filename=filename, locator=locator, core_z=core_z,
                eligible_volume_um3=volume, archive=archive, archive_statistics=archive_statistics,
                eligible_grid=eligible_grid, source_reason=source_reason, roster_authority=roster_authority)


def _native(sha, scene, target):
    index=scene.get('channel_map',{}).get(target)
    if not is_sha(sha) or type(index) is not int or index<0:
        return None
    return dict(sha256=sha, selectors=scene.get('selectors') or {}, channel_index=index,
                shape_yx=scene.get('shape_yx'), spacing_xyz_um=scene.get('spacing_xyz_um'),source_z=scene.get('source_z'))


def _voxel_volume(native):
    if not native:
        return None
    pitch,shape=native['spacing_xyz_um'],native['shape_yx']
    if not (isinstance(pitch,list) and len(pitch)==3 and all(is_number(x) and x>0 for x in pitch)
            and isinstance(shape,list) and len(shape)==2 and all(type(x) is int and x>0 for x in shape)):
        return None
    return math.prod(pitch)


def _archive_rows(root,pid,folder,cancel):
    src=open_source(folder,experiment=root,cancel=cancel,raw_inventory=True)
    require(src.passport['project']['canonical_project_id']==pid and src.passport['project']['state']=='REGISTERED',
            'RAW_ARCHIVE_PROJECT','Архив относится к другому проекту или не подтверждён в реестре.')
    groups = {}
    for group, scene, target in src.units:
        require((scene,target) not in groups,'RAW_ARCHIVE_GROUP',
                'Для поля и канала найдено несколько версий опоры в выбранном снимке.')
        groups[scene,target] = group
    scope={k:src.passport[k] for k in ('numeric_id','snapshot_id','manifest_sha256','commit_sha256',
                                       'source_project_id','verification')}
    for scene in sorted(src.cohorts['ALL_EXPECTED']['scene_ids']):
        for target in TARGETS:
            group=groups.get((scene,target))
            unit=src.units.get((group,scene,target))
            support=src.supports.get((group,scene,target,'ALL_IDS','OBSERVED_CORE'))
            if not unit:
                yield _field(pid,scene,target,source_reason='ARCHIVE_CHANNEL_MISSING',
                             archive=scope,roster_authority='ANALYSIS')
                continue
            raw=unit.data.get('native') or {}
            f=raw.get('file') or {}
            native=_native(f.get('sha256'),raw.get('scene',{}),target) if (
                raw.get('kind')=='ORIGINAL_CZI' and raw.get('registration')==AUTHORITY
                and raw.get('target')==target and raw.get('role')=='NATIVE_RAW') else None
            value=support.data if support else {}
            expected=value.get('V')
            expect=expected if is_number(expected) and expected>=0 else None
            stats=dict(raw_support=value.get('raw_support'),whole_raw=value.get('whole_raw'),unit=value.get('raw_unit'),
                       reason=value.get('raw_reason'), legacy_family=raw.get('acquisition_family'))
            yield _field(pid,scene,target,native=native,filename=Path(f['path']).name if f.get('path') else None,
                         locator=f.get('path'),core_z=(unit.data.get('grid') or {}).get('core_source_z'),
                         volume=expect, archive=dict(scope,unit=unit.address,support=support.address if support else None),
                         archive_statistics=stats, eligible_grid=unit.data.get('grid'), roster_authority='ANALYSIS',
                         source_reason=None if native else 'ARCHIVE_NATIVE_ADDRESS_UNAVAILABLE')


def _project_rows(project):
    from .analysis_sources import readonly_project

    pid=project['project_id']
    directory=project.get('directory')
    try:
        snap=readonly_project(directory)
        require(snap['metadata']['id']==pid,'RAW_PROJECT_ID','Папка относится к другому UUID проекта.')
    except (OSError,sqlite3.Error,RouteError,TypeError,KeyError,ValueError) as error:
        return [], getattr(error,'code','PROJECT_SOURCE_UNAVAILABLE')
    records=snap['records']
    out=[]
    for scene_id, scene in sorted((sid,v) for (kind,sid),v in records.items() if kind=='scene'):
        file=records.get(('file',scene.get('file_id')), records.get(('czi',scene.get('file_id')),{}))
        sha=scene.get('source_sha256') or file.get('content_sha256')
        try:
            z=current_core(scene, records.get(('window',scene_id)))
        except RouteError:
            z=None
        for target in TARGETS:
            native=_native(sha,scene,target) if sha==file.get('content_sha256') else None
            vv = _voxel_volume(native)
            vol=vv*math.prod(native['shape_yx'])*len(z) if vv and z else None
            path=file.get('path')
            out.append(_field(pid,scene_id,target,native=native,filename=Path(path).name if path else None, locator=path,
                              core_z=z, volume=vol, source_reason=None if native else 'PROJECT_NATIVE_ADDRESS_UNAVAILABLE'))
    return out,None if out else 'NO_REGISTERED_FIELDS'


def request(root, *, archives=None, project_ids=None, cancel=None):
    """Freeze a roster before accessing CZI bytes. Project paths are read-only."""
    root=Path(root)
    base=E.read(root)
    state=C.read_registry(root,base)
    people=C.members(base,state)
    projects=sorted([pid for pid in people if not people[pid]['archived']] if project_ids is None else project_ids)
    archives=archives or {}
    require(projects and len(set(projects))==len(projects) and set(projects)<=set(people)
            and set(archives)<=set(projects), 'RAW_PROJECT_SCOPE', 'Выберите участников открытого эксперимента.')
    rows,unavailable=[],{}
    for pid in projects:
        check_cancel(cancel)
        if pid in archives:
            rows.extend(_archive_rows(root,pid,archives[pid],cancel))
        else:
            known,reason=_project_rows(base['projects'][pid])
            rows.extend(known)
            if reason:
                unavailable[pid]=reason
    members={pid:_member(people[pid],base) for pid in projects}
    role_groups=[]
    role_times=[]
    for f in state['design']['factors']:
        role=f.get('role')
        unit=(f.get('unit') or '').casefold()
        if role in ('TIME','TIMEPOINT') or unit in {'week','weeks','day','days','month','months','неделя','недель','день','дней','месяц','месяцев'}:
            role_times.append(f['factor_id'])
        elif role in ('FACTOR','GROUP','TREATMENT'):
            role_groups.append(f['factor_id'])
    data=sealed(dict(schema=REQUEST,experiment_id=base['experiment_id'],design=state['design']['id'],
                     members=members,unavailable_projects=unavailable,rows=rows,domain=DOMAIN,
                     group_factors=role_groups,time_factors=role_times,scientific_qualification=False))
    return validate_request(data)


def validate_request(value):
    verify_sealed(value,REQUEST)
    keys=[(r['project_id'],r['scene_id'],r['target']) for r in value['rows']]
    require(value['domain']==DOMAIN and value['members'] and len(keys)==len(set(keys))
            and all(t in TARGETS and pid in value['members'] and sid for pid,sid,t in keys)
            and len(keys)<=120000,
            'RAW_ROSTER','Некорректный состав поле × канал.')
    return value


def _source_candidates(row, directories):
    filename,locator=row['filename'],row['locator']
    seen=set()
    if locator:
        path=Path(locator).expanduser()
        if path.is_file():
            seen.add(path.resolve())
            yield path
    if filename and Path(filename).name==filename:
        for d in directories:
            path=Path(d).expanduser()/filename
            if path.is_file() and path.resolve() not in seen:
                seen.add(path.resolve())
                yield path


def load_headers(directory):
    directory=Path(directory)
    out={}
    for path in sorted(directory.glob('*.json')):
        if not is_sha(path.stem):
            continue
        value=verify_sealed(read(path),M.HEADER)
        require(value['source_sha256']==path.stem and value['parser']==M.PARSER,
                'RAW_HEADER_SERVER_ADDRESS','Паспорт заголовка относится к другому CZI или парсеру.')
        out[path.stem]=value
    return out


def _header(row, paths, cached, cancel):
    digest=row['source_sha256']
    if not digest:
        return None, row['source_reason'] or 'SOURCE_SHA_MISSING'
    if digest in cached:
        return cached[digest]
    reason='ORIGINAL_CZI_UNAVAILABLE'
    for path in _source_candidates(row,paths):
        try:
            value=M.header(path,expected=digest,cancel=cancel)
            cached[digest]=(value,None)
            return cached[digest]
        except (OSError,RouteError,RuntimeError,ValueError) as error:
            if getattr(error,'code',None)=='CANCELLED':
                raise
            reason=getattr(error,'code','CZI_HEADER_READ_FAILED')
    # Do not cache a missing path before another archive row can supply its locator.
    return None,reason


def _geometry(original,h):
    if not h or h['mosaic'] or h['header_channel'] is None:
        return False
    zz=original.get('source_z')
    spacing1,spacing2=original.get('spacing_xyz_um'),h['spacing_xyz_um']
    return bool(zz==h['native_z'] and original.get('shape_yx')==h['shape_yx']
                and isinstance(spacing1,list) and len(spacing1)==len(spacing2)==3
                and all(is_number(a) and is_number(b) and math.isclose(a,b,rel_tol=1e-9,abs_tol=1e-12)
                        for a,b in zip(spacing1,spacing2))
                and h['positions_grid_verified'])


def _volume(eligible, covered):
    if not is_number(eligible) or eligible<0:
        return None,'ELIGIBLE_VOLUME_UNKNOWN'
    if eligible==0:
        return None,'ZERO_ELIGIBLE_VOLUME'
    if not is_number(covered) or covered<0:
        return None,'RAW_VOLUME_UNKNOWN'
    complete=math.isclose(covered,eligible,rel_tol=1e-8)
    if covered>eligible and not complete:
        return None,'RAW_VOLUME_EXCEEDS_SUPPORT'
    return (1. if complete else covered/eligible),None


def _statistics(row, h, settings, *, measure, file_meta, cancel):
    """Read full-frame acquired CORE once, or carry committed observations unchanged."""
    prior=row.get('archive_statistics') or {}
    whole=prior.get('whole_raw') or {}
    eligible=row['eligible_volume_um3']
    covered=(prior.get('raw_support') or {}).get('V_RAW')
    if prior.get('unit')!='ADU' or not (is_number(covered) and covered>=0):
        covered=None
        whole={}
    lo,hi=whole.get('minimum'),whole.get('maximum')
    extent=[lo,hi] if all(is_number(x) for x in (lo,hi)) and 0<=lo<=hi<=65535 else None
    endpoint=whole.get('digital_endpoint_fraction')
    if not is_number(endpoint) or not 0<=endpoint<=1:
        endpoint=None
    if not (covered and is_number(whole.get('V_um3')) and
            math.isclose(whole['V_um3'],covered,rel_tol=1e-8,abs_tol=1e-6)):
        extent,endpoint=None,None
    limit=R.number(settings['saturation_limit']['value'])
    bits=R.number(settings['storage_bits']['value'])
    if limit is not None and (not 1<=limit<=65535 or limit!=int(limit) or
                              bits is not None and bits<=16 and limit>=2**bits):
        limit=None
    sat=None
    source='COMMITTED_ANALYSIS' if covered is not None else 'UNAVAILABLE'
    why=prior.get('reason')
    if measure and h and _geometry(row['native'],h):
        try:
            actual=_measure_planes(row,h,file_meta,limit,cancel)
            if actual:
                covered,extent,endpoint,sat=actual
                source,why='NATIVE_CZI_READ',None
            else:
                why='RECTANGULAR_CORE_SUPPORT_NOT_VERIFIED'
        except (OSError,RouteError,ValueError,RuntimeError) as error:
            if getattr(error,'code',None)=='CANCELLED':
                raise
            why=getattr(error,'code','NATIVE_PIXEL_READ_FAILED')
    fraction,coverage_reason=_volume(eligible,covered)
    saturated_reason=None
    if limit is None:
        saturated_reason='DETECTOR_LIMIT_UNKNOWN'
    elif sat is None and extent:
        if extent[1]<limit:
            sat=0.
        elif extent[0]>=limit:
            sat=1.
        elif limit==65535:
            sat=endpoint
        # No interpolation from quantiles for an intermediate threshold.
    if sat is None and saturated_reason is None:
        saturated_reason='THRESHOLD_DISTRIBUTION_UNAVAILABLE' if covered else 'RAW_NOT_READ'
    return dict(domain=DOMAIN,unit='ADU',V_eligible_um3=eligible,V_RAW_um3=covered,
                f_V=fraction,reason=coverage_reason,source=source,read_reason=why,
                range_adu=extent,digital_endpoint_fraction=endpoint,detector_limit_adu=limit,
                detector_saturation_fraction=sat,saturation_reason=saturated_reason,
                saturation_state='UNKNOWN' if sat is None else 'VALID_ZERO' if sat==0 else 'OBSERVED')


def rectangular_core(row):
    """Resolve exactly the full native XY rectangle on the acquired CORE planes."""
    z=row['core_z']
    native=row['native']
    vv=_voxel_volume(native)
    volume=row['eligible_volume_um3']
    if (not vv or not isinstance(z,list) or not z or not all(type(zi) is int for zi in z)
            or len(set(z))!=len(z) or not set(z)<=set(native.get('source_z') or ())
            or not is_number(volume) or volume<=0):
        return None
    dims=tuple(native['shape_yx'])
    nxy=math.prod(dims)
    if not math.isclose(volume,nxy*len(z)*vv,rel_tol=1e-8,abs_tol=1e-6):
        return None
    if row['roster_authority']=='ANALYSIS' or row.get('eligible_grid') is not None:
        grid=row.get('eligible_grid') or {}
        pitch=grid.get('spacing_zyx_um') or []
        shape=grid.get('shape_yx') or []
        if (grid.get('origin_xyz_um')!=[0.,0.,0.] or grid.get('axes')!='ZYX' or grid.get('core_source_z')!=z
                or len(pitch)!=3 or len(shape)!=2
                or not all(is_number(v) and v>0 for v in pitch) or not all(type(n) is int and n>0 for n in shape)
                or not math.isclose(pitch[0],native['spacing_xyz_um'][2],abs_tol=1e-10)
                or any(not math.isclose(v*q,n*p,abs_tol=1e-6) for v,q,n,p in zip(
                    shape,pitch[1:],dims,reversed(native['spacing_xyz_um'][:2])))):
            return None
    return dims,len(z)*nxy,vv


def _measure_planes(row,h,header,limit,cancel,*,integral=False):
    from aicspylibczi import CziFile
    import numpy as np

    path=Path(header['path'])
    require(path.is_file() and source_identity(path)==header['stat'],'RAW_NATIVE_LOCATION',
            'Исходный CZI отсутствует в этой среде или перемещён.')
    rectangle=rectangular_core(row)
    if rectangle is None:
        return None
    dims,count,vv=rectangle
    channel=row['native']['channel_index']
    nxy=math.prod(dims)
    require(nxy*2<=128*1024**2,'RAW_PLANE_MEMORY','Нативная плоскость превышает безопасный предел.')
    reader=CziFile(str(path))
    lo,hi,top,sat,total=65535,0,0,0,0
    for zi in row['core_z']:
        check_cancel(cancel)
        require(h['coverage_by_z'].get(str(zi))==1,'RAW_PLANE_COVERAGE','Нет одной точной плоскости CZI.')
        arr,axes=reader.read_image(**dict(h['axes'],C=channel,Z=zi))
        axis=[a for a,_ in axes]
        for i in range(len(axis)-1,-1,-1):
            if axis[i] not in ('Y','X'):
                require(arr.shape[i]==1,'RAW_NATIVE_AXES','Не выбран бинарный селектор CZI.')
                axis.pop(i)
                arr=np.take(arr,0,axis=i)
        require(axis==['Y','X'] and arr.shape==dims and arr.dtype==np.uint16,
                'RAW_NATIVE_DTYPE','Ожидалась исходная плоскость uint16 YX.')
        lo,hi=min(lo,int(arr.min())),max(hi,int(arr.max()))
        top+=int(np.count_nonzero(arr==65535))
        if limit is not None:
            sat+=int(np.count_nonzero(arr>=limit))
        if integral:
            total+=int(arr.sum(dtype=np.uint64))
    require(source_identity(path)==header['stat'],'RAW_SOURCE_CHANGED','CZI изменился во время измерения.')
    if integral:
        return dict(volume=count*vv, range_adu=[lo,hi], voxel_count=count,
                    endpoint_count=top, saturated_count=sat if limit is not None else None,
                    limit_adu=limit, sum_adu=total)
    return count*vv,[lo,hi],top/count,sat/count if limit is not None else None


def core_address(row):
    return identity({k:row[k] for k in ('project_id','scene_id','target','native','core_z',
                                       'eligible_grid','eligible_volume_um3')})


def returned_core_integral(row):
    """Read an address-bound sum in ADU·µm³. A measured zero remains zero."""
    raw=row['raw']
    evidence=raw.get('core_integral')
    if evidence is None:
        return None
    support=rectangular_core(row)
    require(support and row['geometry_verified'] and row['channel_verified']
            and raw['f_V']==1 and raw['source']=='NATIVE_CZI_READ'
            and evidence['address']==core_address(row),
            'RAW_CORE_INTEGRAL','Интеграл относится к другой опоре или каналу.')
    _,count,vv=support
    extent=raw['range_adu']
    total=evidence['sum_adu']
    require(extent and type(total) is int
            and count*extent[0]+(extent[1]-extent[0])<=total<=count*extent[1]-(extent[1]-extent[0]),
            'RAW_CORE_INTEGRAL','Сумма отсчётов несовместима с наблюдаемым диапазоном.')
    return total*vv


def _row(source,member,header,h,reason,journal_index,measure,cancel):
    row={k:v for k,v in source.items() if k not in ('archive_statistics','source_reason')}
    original=(h or {}).get('elements',{})
    fields=M.resolve_settings(original,M.journal_settings(row,original,journal_index))
    nat=source['native'] or {}
    row.update(**{k:member[k] for k in ('biological_unit_id','environment','values')},
               unavailable_header=reason,
               source_receipt=dict(id=header['id'], metadata_sha256=header['metadata_sha256'],bytes=header['bytes'],
                                   file=Path(header['path']).name) if header else None,
               native_header={k:h[k] for k in ('pixel_type','header_channel','raw_positions','focus','coverage_by_z',
                  'center_native','spacing_xyz_um','name','axes','native_z','shape_yx','mosaic',
                  'positions_grid_verified','time_complete')} if h else None,
               native_address=identity(dict(file=nat.get('sha256'),axes=h['axes'] if h else nat.get('selectors'),
                                            channel=nat.get('channel_index'))) if nat else None,
               historical_family=(source.get('archive_statistics') or {}).get('legacy_family'))
    _acquisition(row,fields)
    row['raw']=_statistics(source,h,fields['settings'],measure=measure,file_meta=header,cancel=cancel)
    row['id']=identity(dict(project=source['project_id'],field=source['scene_id'],channel=source['target'],
                            file=row['native_address'], core_z=source['core_z']))
    return row


def _acquisition(row, fields):
    h=row['native_header']
    settings=fields['settings']
    geom=_geometry(row['native'],h)
    matched=bool(h and settings['target_identity']['value']==row['target'])
    if not geom or not matched:
        fields['configuration_key']=None
    timed=bool(h and h['time_complete']) or all(any(e['authority']=='JOURNAL' for e in settings[k]['evidence'])
                                               for k in M.TIMES)
    row.update(fields,geometry_verified=geom,channel_verified=matched,timing_verified=timed,
               header_reason=row['unavailable_header'] or ('MOSAIC_GEOMETRY_UNVERIFIED' if h and h['mosaic']
                   else 'GEOMETRY_UNVERIFIED' if not geom else None if matched else 'CHANNEL_SEMANTICS_UNVERIFIED'))
    row['physical']=R.geometry(row,h)


def scan(value, *, directories=(), headers=None, projects=None, journals=(), measure=False, cancel=None,
         progress=lambda *_:None):
    """Produce a portable header/observation packet. Header and raw work is per source SHA."""
    validate_request(value)
    selected=set(value['members'] if projects is None else projects)
    require(selected and selected<=set(value['members']),'RAW_PROJECT_SCOPE','Укажите участников из задания.')
    cache={}
    for sha,header in (headers or {}).items():
        verify_sealed(header,M.HEADER)
        require(sha==header['source_sha256'] and header['parser']==M.PARSER,'RAW_HEADER_SERVER_ADDRESS','Чужой заголовок.')
        cache[sha]=(header,None)
    rows=[]
    journal_index=M.journal_index(journals)
    input_rows=[r for r in value['rows'] if r['project_id'] in selected]
    for i,source in enumerate(input_rows,1):
        check_cancel(cancel)
        progress(i-1,len(input_rows),source['filename'] or source['scene_id'])
        meta,why=_header(source,directories,cache,cancel)
        native=source['native']
        h=M.channel_header(meta,native['selectors'],native['channel_index'],native['source_z']) if meta else None
        rows.append(_row(source,value['members'][source['project_id']],meta,h,why,journal_index,measure,cancel))
    progress(len(rows),len(input_rows),'Паспорта готовы')
    return sealed(dict(schema=PACKET,experiment_id=value['experiment_id'],request_id=value['id'],
                       projects=sorted(selected),rows=rows,journals=_journal_scope(journals,selected),
                       scientific_qualification=False))


def _range(rows):
    ranges=[r['raw']['range_adu'] for r in rows if r['raw']['range_adu'] is not None]
    if not ranges:
        return dict(state='UNKNOWN',range_adu=None,rows=0)
    lo,hi=max(r[0] for r in ranges),min(r[1] for r in ranges)
    return dict(state='DISJOINT' if lo>hi else 'OBSERVED' if len(ranges)==len(rows) else 'PARTIAL',
                range_adu=[lo,hi] if lo<=hi else None,rows=len(ranges))


def _metrics(rows):
    def physical_sum(key):
        values=[r['raw'][key] for r in rows if is_number(r['raw'][key])]
        return math.fsum(values) if values else None, len(values)

    eligible,n=physical_sum('V_eligible_um3')
    covered,k=physical_sum('V_RAW_um3')
    sat_rows=[r for r in rows if r['raw']['detector_saturation_fraction'] is not None and
              is_number(r['raw']['V_RAW_um3']) and r['raw']['V_RAW_um3']>0]
    sat_volume=math.fsum(r['raw']['V_RAW_um3'] for r in sat_rows)
    f,reason=_volume(eligible,covered)
    if n!=len(rows) or k!=len(rows):
        f,reason=None,('ELIGIBLE_VOLUME_INCOMPLETE' if n!=len(rows) else 'RAW_VOLUME_INCOMPLETE')
    return dict(fields=len(rows),biological_n=len({r['biological_unit_id'] for r in rows if r['environment']=='REAL'}),
                synthetic_units=len({r['biological_unit_id'] for r in rows if r['environment']=='SYNTHETIC'}),
                V_eligible_um3=eligible,V_RAW_um3=covered,eligible_rows=n,raw_rows=k,f_V=f,coverage_reason=reason,
                range=_range(rows), saturation_rows=len(sat_rows),
                saturation_fraction=math.fsum(r['raw']['V_RAW_um3']*r['raw']['detector_saturation_fraction']
                                              for r in sat_rows)/sat_volume if sat_volume else None,
                saturation_support_um3=sat_volume if sat_rows else None)


def describe(value, rows):
    combinations=defaultdict(list)
    mode_buckets=defaultdict(list)
    factors=value['group_factors'] or sorted({k for r in rows for k in r['values'] if k not in value['time_factors']})
    for r in rows:
        values=r['values']
        group=tuple((k,values.get(k)) for k in factors)
        times=tuple((k,values.get(k)) for k in value['time_factors'])
        batch=r['settings']['stain_batch']['value']
        z=r['core_z']
        native=r['native'] or {}
        pitch=native.get('spacing_xyz_um')
        depth=(len(z),pitch[2]) if z and pitch and is_number(pitch[2]) else None
        key=(r['environment'],group,times,r['target'],r['mode_key'],batch,depth,r['configuration_key'])
        combinations[key].append(r)
        mode_buckets[(r['environment'],r['target'],depth)].append((group,times,batch,r['mode_key'] if r['source_receipt'] else None))
    strata=[]
    for (environment,group,times,target,mode,batch,depth,qualified),group_rows in sorted(combinations.items(),key=lambda x:str(x[0])):
        strata.append(dict(environment=environment,group=dict(group),time=dict(times),target=target,mode=mode,
                            stain_batch=batch,depth_voxels=depth[0] if depth else None,z_pitch_um=depth[1] if depth else None,
                            configuration_key=qualified, **_metrics(group_rows)))
    confounding=[]
    for (environment,target,depth),bucket in sorted(mode_buckets.items(),key=lambda x:str(x[0])):
        for dimension,labels in (('GROUP',[r[0] for r in bucket]),('TIME',[r[1] for r in bucket])):
            if not all(x and all(v is not None for _,v in x) for x in labels):
                continue
            for kind,index in (('STAIN_BATCH',2),('MODE',3)):
                by_level=defaultdict(set)
                for level,r in zip(labels,bucket):
                    by_level[level].add(r[index])
                sets=list(by_level.values())
                if (len(sets)>1 and all(None not in s for s in sets)
                        and len(set.union(*sets))==sum(map(len,sets))):
                    confounding.append(dict(environment=environment,target=target,condition=kind,
                        dimension=dimension,depth=list(depth) if depth else None,
                        state='GROUPS_WITHOUT_SHARED_TECHNICAL_CONDITION',
                        levels=[dict(level=dict(k),technical=sorted(v)) for k,v in sorted(by_level.items(),key=lambda x:str(x[0]))]))
    return dict(strata=strata,confounding=confounding)


def _source_index(rows):
    result=defaultdict(list)
    for r in rows:
        if r['source_sha256']:
            result[r['source_sha256']].append(dict(field=r['id'],native_address=r['native_address'],
                                                  header=(r['source_receipt'] or {}).get('id')))
    return dict(sorted(result.items()))


def _journal_scope(journals, members):
    result={}
    seen=set()
    for j in journals:
        scoped=[r for r in j['rows'] if r['project_id'] in members]
        if scoped:
            key=j['sha256']
            if key not in result:
                result[key]=dict(name=j['name'],sha256=key,rows=[])
            rows=result[key]['rows']
            for r in scoped:
                mark=identity(r)
                if mark not in seen:
                    seen.add(mark)
                    rows.append(r)
    return [dict(result[k],rows=sorted(result[k]['rows'],key=identity)) for k in sorted(result)]


def collect(value, packets, *, previous=None):
    validate_request(value)
    expected={(r['project_id'],r['scene_id'],r['target']):r for r in value['rows']}
    checked={}
    journals=[]
    packets=list(packets)
    received=set()
    for p in packets:
        verify_sealed(p,PACKET)
        require(p['experiment_id']==value['experiment_id'] and p['request_id']==value['id'],
                'RAW_PACKET_SCOPE','Пакет относится к другой редакции входов.')
        members=set(p['projects'])
        require(members and len(members)==len(p['projects']) and members<=set(value['members'])
                and not members&received and p['scientific_qualification'] is False,
                'RAW_PACKET_SCOPE','Пакет повторяет участника или выходит за область задания.')
        received.update(members)
        for r in p['rows']:
            key=(r['project_id'],r['scene_id'],r['target'])
            s=expected.get(key)
            member=value['members'].get(r['project_id'])
            require(member and s and key not in checked and r['project_id'] in p['projects']
                    and all(s[k]==r.get(k) for k in ('field_id','native','archive','source_sha256','core_z','eligible_volume_um3','eligible_grid'))
                    and all(member[k]==r[k] for k in ('biological_unit_id','environment','values')),
                    'RAW_PACKET_ROSTER','Пакет содержит повтор или чужой адрес поля.')
            checked[key]=r
        journals.extend(p['journals'])
    require(set(expected)==set(checked) and received==set(value['members']),
            'RAW_PACKET_INCOMPLETE','Возврат не закрывает исходный состав поле × канал.')
    rows=[checked[k] for k in sorted(checked)]
    repeats=R.search(rows)
    pair_ids={p['id'] for p in repeats['pairs']}
    if previous:
        verify_sealed(previous,INVENTORY)
        require(previous['experiment_id']==value['experiment_id'],'RAW_INVENTORY_PARENT','Редакция другого эксперимента.')
    registrations=[r for r in (previous or {}).get('registrations',[]) if r['pair_id'] in pair_ids]
    R.partition(repeats,registrations)
    result=sealed(dict(schema=INVENTORY,experiment_id=value['experiment_id'],design=value['design'],members=value['members'],
                       domain=DOMAIN,request_id=value['id'],packet_ids=sorted(p['id'] for p in packets),
                       journals=_journal_scope(journals,value['members']),rows=rows,
                       group_factors=value['group_factors'],time_factors=value['time_factors'],
                       parent=previous['parent'] if previous else None,
                       missing_projects=value['unavailable_projects'],analysis=describe(value,rows),source_index=_source_index(rows),
                       repeat_search=repeats,registrations=registrations,scientific_qualification=False))
    if previous and result['id']!=previous['id']:
        result=sealed(dict(result,parent=previous['id']))
    return validate_inventory(result)


def replay_profile(row, accepted, *, now=None):
    """Automatic inclusion contract consumed only by accepted M06b scopes."""
    if row['configuration_key'] is None or not row['geometry_verified'] or not row['channel_verified']:
        return 'WAIT_ACQUISITION_EVIDENCE'
    if accepted is None:
        return 'WAIT_ACCEPTED_PROFILE'
    verify_sealed(accepted,ADMISSION)
    now=now or datetime.now(timezone.utc).isoformat(timespec='microseconds')
    expiry=M.utc(accepted.get('valid_until'))
    observed_at=row['settings']['time_start']['value']
    window=accepted.get('valid_from')
    matching=(accepted.get('state')=='ACCEPTED' and is_sha(accepted.get('acceptance_sha256'))
              and accepted.get('target')==row['target'] and accepted.get('environment')==row['environment']
              and accepted.get('configuration_key')==row['configuration_key']
              and accepted.get('eligible_depth_um')==_depth(row) and expiry and window and M.utc(window)
              and observed_at and M.utc(window)<=observed_at<=expiry and M.utc(now) and M.utc(now)<=expiry)
    raw=row['raw'];range_=raw['range_adu']
    if not matching:
        return 'WAIT_COMPATIBLE_PROFILE'
    limits=accepted.get('range_adu')
    cap=accepted.get('maximum_saturation_fraction')
    if not (isinstance(limits,list) and len(limits)==2 and all(is_number(v) for v in limits)
            and is_number(cap) and 0<=cap<=1
            and range_ and limits[0]<=range_[0]<=range_[1]<=limits[1]
            and raw['f_V']==1. and raw['detector_saturation_fraction'] is not None
            and raw['detector_saturation_fraction']<=cap):
        return 'WAIT_MEASURED_RANGE_OR_COVERAGE'
    return 'IN_SCOPE'


def _depth(row):
    z=row['core_z']
    native=row['native'] or {}
    spacing=native.get('spacing_xyz_um')
    return len(z)*spacing[2] if z and spacing and is_number(spacing[2]) else None


def validate_inventory(value):
    verify_sealed(value,INVENTORY)
    require(value.get('domain')==DOMAIN and value.get('scientific_qualification') is False
            and is_sha(value.get('request_id')) and value.get('members') and len(value['rows'])<=120000,
            'RAW_INVENTORY_BINDING','Неверная область паспорта исходного RAW.')
    members=value['members']
    rows={}
    slots=set()
    for r in value['rows']:
        pid,sid,t=(r.get(k) for k in ('project_id','scene_id','target'))
        member=members.get(pid)
        slot=pid,sid,t
        require(member and sid and t in TARGETS and slot not in slots and r['id'] not in rows
                and all(r[k]==member[k] for k in ('biological_unit_id','environment','values'))
                and r['field_id']==identity(dict(project_id=pid,scene_id=sid))
                and r['id']==identity(dict(project=pid,field=sid,channel=t,file=r['native_address'],core_z=r['core_z'])),
                'RAW_INVENTORY_ROSTER','Повтор или чужой адрес поля.')
        src=(r['native'] or {}).get('sha256')
        require(src==r['source_sha256'] and (src is None or is_sha(src))
                and (not r['configuration_key'] or r['geometry_verified'] and r['channel_verified']
                     and r['source_receipt'] and not r['missing'] and r['configuration_key']==r['mode_key'])
                and set(r['settings'])==set(M.FIELDS),
                'RAW_INVENTORY_ROSTER','Настройки съёмки не привязаны к указанному источнику.')
        raw=r['raw']
        v,read_v,f=raw['V_eligible_um3'],raw['V_RAW_um3'],raw['f_V']
        saturation,limit=raw['detector_saturation_fraction'],raw['detector_limit_adu']
        extent=raw['range_adu']
        require(v==r['eligible_volume_um3'] and raw['domain']==DOMAIN and raw['unit']=='ADU'
                and all(x is None or is_number(x) and x>=0 for x in (v,read_v))
                and (f,raw['reason'])==_volume(v,read_v)
                and (extent is None or read_v and len(extent)==2 and all(is_number(x) for x in extent)
                     and 0<=extent[0]<=extent[1]<=65535)
                and (saturation is None or read_v and limit is not None and is_number(saturation) and 0<=saturation<=1),
                'RAW_INVENTORY_VOLUME','Нарушены условия измерения объёма или насыщения RAW.')
        returned_core_integral(r)
        rows[r['id']]=r
        slots.add(slot)
    require(value['source_index']==_source_index(value['rows']),'RAW_INVENTORY_INDEX','Изменён индекс CZI по SHA.')
    repeats=value['repeat_search']
    require(repeats['searched_rows']+sum(repeats['excluded_rows'].values())==len(rows)
            and all(p['left'] in rows and p['right'] in rows and p['qualifying_pair'] is False for p in repeats['pairs']),
            'RAW_REPEAT_SCOPE','Неверная опись поиска повторной съёмки.')
    R.partition(repeats,value['registrations'])
    return value


def read_inventory(path):
    path=Path(path)
    require(path.is_file() and path.stat().st_size<=192*1024**2,'RAW_INVENTORY_BYTES',
            'Паспорт недоступен или превышает 192 МиБ.')
    return validate_inventory(read(path))


def load(root, ref):
    require(ref['file']==FOLDER+'/'+ref['id']+'.json','RAW_INVENTORY_BINDING','Неверный адрес паспорта RAW.')
    return validate_inventory(C.load(root,ref,INVENTORY))


def list_saved(root,base=None):
    state=C.read_registry(root,base)
    return state.get(SLOT,{})


def publish(root, value, *, expected, author='COMPASS'):
    validate_inventory(value)
    def action(base,state):
        people=C.members(base,state)
        require(value['experiment_id']==base['experiment_id'] and value['design']==state['design']['id']
                and all(pid in people and member==_member(people[pid],base) for pid,member in value['members'].items()),
                'RAW_INVENTORY_STALE','Состав эксперимента изменился после подготовки паспортов.')
        versions=state.setdefault(SLOT,{})
        if value['id'] not in versions:
            if value['parent']:
                require(value['parent'] in versions, 'RAW_INVENTORY_PARENT','Отсутствует редакция-основание.')
            ref=C.store(root,FOLDER,value)
            order=max((r['revision'] for r in versions.values()),default=0)+1
            versions[value['id']]=dict(ref,revision=order,author=author,projects=sorted(value['members']))
    state=C.update(root,expected,action)
    return state[SLOT][value['id']]


def register_repeat(value, review_path, *, saved=True):
    verify_sealed(value,INVENTORY)
    value=dict(value)
    review_path=Path(review_path)
    require(review_path.is_file() and review_path.stat().st_size<=1024**2,'RAW_REPEAT_REVIEW_BYTES','Нужен файл проверки до 1 МиБ.')
    digest=file_hash(review_path)
    review=read(review_path)
    require(file_hash(review_path)==digest,'RAW_REPEAT_SCOPE','Свидетельство изменилось во время чтения.')
    by_id={r['id']:r for r in value['rows']}
    pair=next((p for p in value['repeat_search']['pairs'] if p['id']==review.get('pair_id')),None)
    require(pair is not None,'RAW_REPEAT_SCOPE','Пара отсутствует в выбранной редакции.')
    item=R.register(pair,by_id[pair['left']],by_id[pair['right']],review,
                    dict(file=review_path.name,sha256=digest,reference=review.get('evidence')))
    prior={r['pair_id']:r for r in value['registrations']}
    if prior.get(item['pair_id'])==item:
        return value
    prior[item['pair_id']]=item
    registrations=[prior[k] for k in sorted(prior)]
    R.partition(value['repeat_search'],registrations)
    return sealed(dict(value,parent=value['id'] if saved else value['parent'],registrations=registrations))


def supplement(value, journal, *, saved=True, cancel=None):
    """Add addressed journal evidence without re-reading previously sealed CZI."""
    validate_inventory(value)
    new=_journal_scope([journal],value['members'])
    require(new,'RAW_JOURNAL_SCOPE','В журнале отсутствуют участники выбранной редакции.')
    journals=_journal_scope([*value['journals'],*new],value['members'])
    journal_index=M.journal_index(journals)
    rows=[]
    for prior in value['rows']:
        check_cancel(cancel)
        original={k:[e for e in v['evidence'] if e['authority']=='CZI'] for k,v in prior['settings'].items()}
        settings=M.resolve_settings(original,M.journal_settings(prior,original,journal_index))
        row=dict(prior)
        _acquisition(row,settings)
        row['raw']=retained_statistics(row,prior['raw'],cancel)
        rows.append(row)
    if rows==value['rows'] and journals==value['journals']:
        return value
    require(rows!=value['rows'],'RAW_JOURNAL_SCOPE','Ни одна полевая запись журнала не совпала с адресами паспортов.')
    return revise_inventory(value,rows,saved=saved,journals=journals)


def retained_statistics(row, previous, cancel):
    """Apply current detector metadata to the same committed native observation."""
    lo,hi=previous['range_adu'] or [None,None]
    archive=dict(unit='ADU',raw_support=dict(V_RAW=previous['V_RAW_um3']),reason=previous['read_reason'],
                 whole_raw=dict(minimum=lo,maximum=hi,V_um3=previous['V_RAW_um3'],
                                digital_endpoint_fraction=previous['digital_endpoint_fraction']))
    observed=_statistics(dict(row,archive_statistics=archive),None,row['settings'],
                         measure=False,file_meta=None,cancel=cancel)
    observed['source']=previous['source']
    if 'core_integral' in previous:
        observed['core_integral']=previous['core_integral']
    if (observed['detector_limit_adu']==previous['detector_limit_adu'] and
            previous['detector_saturation_fraction'] is not None):
        for key in ('detector_saturation_fraction','saturation_reason','saturation_state'):
            observed[key]=previous[key]
    return observed


def revise_inventory(value,rows,*,saved=True,**changes):
    repeats=R.search(rows)
    eligible={p['id'] for p in repeats['pairs']}
    registrations=[r for r in value['registrations'] if r['pair_id'] in eligible]
    return validate_inventory(sealed(dict(value,rows=rows,analysis=describe(value,rows),
        repeat_search=repeats,source_index=_source_index(rows),registrations=registrations,
        parent=value['id'] if saved else value['parent'],**changes)))
