"""M10b addressable CZI passports and observations on acquired native CORE."""
from collections import Counter
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from . import experiment_raw_inventory as R, experiment_raw_metadata as M
from .analysis_contracts import identity, read, require, sealed, verify_sealed
from .analysis_input_passport import is_number, is_sha
from .core import RouteError, atomic_bytes, canonical, check_cancel
from .xy_volume_acceptance import sync

REQUEST = 'compass.raw-backfill-request/1'
PACKET = 'compass.raw-backfill-packet/1'
PASSPORT = 'PASSPORT'
CORE = 'NATIVE_CORE'
OPERATIONS = (PASSPORT, CORE)
LIMIT = 192 * 1024**2


def address(row):
    return row['project_id'],row['scene_id'],row['target']


def pending(row, operation):
    raw=row['raw']
    if operation==PASSPORT:
        if row['source_receipt'] and row['geometry_verified'] and row['channel_verified']:
            return 'ALREADY_AVAILABLE'
    else:
        has_integral=raw.get('core_integral') is not None or (row.get('archive') or {}).get('support')
        known_saturation=raw['detector_limit_adu'] is None or raw['detector_saturation_fraction'] is not None
        if has_integral and raw['f_V']==1 and raw['range_adu'] is not None and known_saturation:
            return 'ALREADY_AVAILABLE'
    native=row['native'] or {}
    name=row['filename']
    if (not is_sha(native.get('sha256')) or not name or Path(name).name!=name
            or '\\' in name or not native.get('source_z') or not R._voxel_volume(native)):
        return 'WAIT_NATIVE_ADDRESS'
    if operation==CORE and not R.rectangular_core(row):
        return 'WAIT_RECTANGULAR_CORE'
    return 'REQUESTABLE'


def _entry(row):
    fields=('project_id','scene_id','target','field_id','source_sha256','native','filename','core_z',
            'eligible_volume_um3','eligible_grid','roster_authority')
    source={k:row[k] for k in fields}
    # File selection on the executor is relative to the explicitly supplied CZI directories.
    source.update(locator=None,source_reason=None)
    return dict(id=row['id'],before_sha256=identity(row),source=source,
                known_detector_limit=row['raw']['detector_limit_adu'])


def plan(value, operation, *, selected=None, cancel=None):
    """Report all statuses within the visible selection and freeze only missing work."""
    R.validate_inventory(value)
    require(operation in OPERATIONS,'RAW_BACKFILL_OPERATION','Неизвестная операция дозапроса.')
    rows=[]
    counts=Counter()
    files={}
    volume_bytes=0
    for row in value['rows']:
        check_cancel(cancel)
        if selected is not None and row['id'] not in selected:
            continue
        status=pending(row,operation)
        counts[status]+=1
        if status!='REQUESTABLE':
            continue
        rows.append(_entry(row))
        sha=row['source_sha256']
        size=(row['source_receipt'] or {}).get('bytes')
        if size is not None:
            require(files.get(sha) in (None,size),'RAW_BACKFILL_HEADER','Для одного SHA указаны разные размеры CZI.')
            files[sha]=size
        else:
            files.setdefault(sha,None)
        if operation==CORE:
            volume_bytes+=2*R.rectangular_core(row)[1]
    if selected is not None:
        require(sum(counts.values())==len(selected),'RAW_BACKFILL_SELECTION','Выбор содержит отсутствующие поля.')
    rows.sort(key=lambda r:address(r['source']))
    request=sealed(dict(schema=REQUEST,experiment_id=value['experiment_id'],design=value['design'],
        basis=value['id'],operation=operation,role='PROJECT',domain=R.DOMAIN,rows=rows,scientific_qualification=False))
    return dict(request=request,counts=dict(counts),unique_czi=len(files),
                known_czi_bytes=sum(v for v in files.values() if v is not None),
                unknown_czi_sizes=sum(v is None for v in files.values()),native_core_bytes=volume_bytes)


def load(path,schema):
    path=Path(path)
    require(path.is_file() and path.stat().st_size<=LIMIT,'RAW_BACKFILL_BYTES',
            'Недоступен файл дозапроса или превышен предел 192 МиБ.')
    return verify_sealed(read(path),schema)


def save(path,value):
    path=Path(path).expanduser()
    content=canonical(value)+b'\n'
    require(len(content)<=LIMIT,'RAW_BACKFILL_BYTES','Разделите выбор на файлы до 192 МиБ.')
    path.parent.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix='.raw-backfill-',dir=path.parent) as stage:
        staged=Path(stage)/'result.json'
        atomic_bytes(staged,content)
        try:
            os.link(staged,path)
        except FileExistsError:
            require(not path.is_symlink() and load(path,value['schema'])==value,
                    'RAW_BACKFILL_EXISTS','Выберите новый файл для другой редакции.')
        else:
            sync(path.parent)


def _request(value):
    verify_sealed(value,REQUEST)
    rows=value.get('rows')
    require(value.get('operation') in OPERATIONS and value.get('domain')==R.DOMAIN and value.get('role')=='PROJECT'
            and is_sha(value.get('basis')) and isinstance(rows,list) and 0<len(rows)<=120000
            and value.get('scientific_qualification') is False,
            'RAW_BACKFILL_REQUEST','Некорректный или пустой адресный запрос.')
    slots=set()
    ids=set()
    for item in rows:
        s=item['source']
        key=address(s)
        require(key not in slots and item['id'] not in ids and is_sha(item['id'])
                and is_sha(item['before_sha256']) and is_sha(s['source_sha256'])
                and s['source_sha256']==s['native']['sha256'] and s['target'] in R.TARGETS
                and s['locator'] is None and Path(s['filename']).name==s['filename'] and '\\' not in s['filename'],
                'RAW_BACKFILL_REQUEST','Повтор или неподтверждённый адрес CZI.')
        ids.add(item['id'])
        slots.add(key)
    return rows


def _h_evidence(source, h, operation):
    fields=('axes','mosaic','shape_yx','native_z','spacing_xyz_um','positions_grid_verified','header_channel',
            'coverage_by_z','elements','pixel_type','raw_positions','focus','center_native','name','time_complete')
    if not isinstance(h,dict) or not set(fields)<=h.keys():
        return False
    axes=source['native']['selectors']
    fixed=h['axes']
    evidence=h['elements']
    return (R._geometry(source['native'],h) and isinstance(fixed,dict)
            and all(fixed.get(k)==v for k,v in axes.items())
            and (h['header_channel'] or {}).get('target')==source['target']
            and isinstance(h['coverage_by_z'],dict)
            and all(h['coverage_by_z'].get(str(z))==1 for z in source['native']['source_z'])
            and (operation==PASSPORT or h['pixel_type']=='gray16')
            and isinstance(evidence,dict) and set(evidence)<=set(M.FIELDS)
            and all(isinstance(entries,list) and all(
                isinstance(e,dict) and e.get('authority')=='CZI' and e.get('parser')==M.PARSER
                and e.get('source')==source['source_sha256']
                and e.get('resolution') is None and {'value','unit','path'}<=e.keys() for e in entries)
                for entries in evidence.values()))


def scan(request, *, directories=(), headers=None, selected=None, cancel=None, progress=lambda *_:None):
    """Extract one subset. CORE always reads SHA-verified native pixels in this environment."""
    rows=_request(request)
    op=request['operation']
    if selected is not None:
        require(selected and selected<={r['id'] for r in rows},'RAW_BACKFILL_SELECTION',
                'Поля части должны принадлежать точному запросу.')
        rows=[r for r in rows if r['id'] in selected]
    cache={}
    if op==PASSPORT:
        for sha,meta in (headers or {}).items():
            verify_sealed(meta,M.HEADER)
            require(sha==meta['source_sha256'] and meta['parser']==M.PARSER,
                    'RAW_BACKFILL_HEADER','Чужой CZI или версия чтения.')
            cache[sha]=(meta,None)
    results=[]
    for n,item in enumerate(rows):
        check_cancel(cancel)
        s=item['source']
        progress(n,len(rows),s['scene_id'])
        try:
            meta,reason=R._header(s,directories,cache,cancel)
            require(meta,reason or 'ORIGINAL_CZI_UNAVAILABLE','Ожидается исходный CZI.')
            native=s['native']
            h=M.channel_header(meta,native['selectors'],native['channel_index'],native['source_z'])
            require(_h_evidence(s,h,op),'RAW_BACKFILL_GEOMETRY','Канал или приобретённая сетка расходятся.')
            raw=None
            if op==CORE:
                limit=item['known_detector_limit']
                if limit is None:
                    settings=M.resolve_settings(h['elements'],{})['settings']
                    limit=R._statistics(s,None,settings,measure=False,file_meta=None,cancel=cancel)['detector_limit_adu']
                raw=R._measure_planes(s,h,meta,limit,cancel,integral=True)
                require(raw is not None,'WAIT_RECTANGULAR_CORE','Точная прямоугольная опора CORE недоступна.')
            receipt={k:meta[k] for k in ('id','source_sha256','metadata_sha256','bytes','parser')}
            results.append(dict(row_id=item['id'],state='READY',reason=None,receipt=receipt,header=h,raw=raw))
        except (OSError,RouteError,ValueError,RuntimeError) as error:
            check_cancel(cancel)
            results.append(dict(row_id=item['id'],state='WAIT_SOURCE',
                reason=getattr(error,'code','CZI_HEADER_READ_FAILED'),receipt=None,header=None,raw=None))
    progress(len(rows),len(rows),'Часть готова')
    return sealed(dict(schema=PACKET,experiment_id=request['experiment_id'],request_id=request['id'],
        operation=op,results=results,scientific_qualification=False))


def _observation(source, raw, inherited):
    rectangle=R.rectangular_core(source)
    require(rectangle and isinstance(raw,dict),'RAW_BACKFILL_OBSERVATION','Нет подтверждённой опоры CORE.')
    _,count,voxel=rectangle
    volume,extent,endpoint,limit,saturated=(raw.get(k) for k in
        ('volume','range_adu','endpoint_count','limit_adu','saturated_count'))
    require(raw.get('voxel_count')==count and is_number(volume) and math.isclose(volume,count*voxel,rel_tol=1e-8)
            and isinstance(extent,list) and len(extent)==2 and all(type(x) is int for x in extent)
            and 0<=extent[0]<=extent[1]<=65535 and type(endpoint) is int and 0<=endpoint<=count,
            'RAW_BACKFILL_OBSERVATION','Диапазон, объём или покрытие RAW расходятся с опорой.')
    lo,hi=extent
    require((endpoint==0 if hi<65535 else endpoint>=1)
            and (endpoint==count if lo==65535 else endpoint<count),
            'RAW_BACKFILL_OBSERVATION','Доля цифрового максимума несовместима с диапазоном RAW.')
    require(limit==inherited['detector_limit_adu'],'RAW_BACKFILL_LIMIT','Изменился подтверждённый предел детектора.')
    require(saturated is None if limit is None else (type(saturated) is int and 0<=saturated<=count
            and saturated>=endpoint and (saturated==0 if hi<limit else saturated>=1)
            and (saturated==count if lo>=limit else saturated<count)
            and (limit!=65535 or saturated==endpoint)),
            'RAW_BACKFILL_OBSERVATION','Насыщение не соответствует отсчётам и пределу детектора.')
    return dict(inherited, V_RAW_um3=count*voxel,f_V=1.,reason=None,source='NATIVE_CZI_READ',read_reason=None,
                range_adu=extent,digital_endpoint_fraction=endpoint/count,
                detector_saturation_fraction=saturated/count if saturated is not None else None,
                saturation_state='UNKNOWN' if saturated is None else 'VALID_ZERO' if saturated==0 else 'OBSERVED',
                saturation_reason='DETECTOR_LIMIT_UNKNOWN' if limit is None else None,
                core_integral=dict(address=R.core_address(source),sum_adu=raw.get('sum_adu')))


def _readback(previous, source, member, item, operation, journal_index, cancel):
    h=item['header']
    receipt=item['receipt']
    require(isinstance(receipt,dict) and receipt.get('source_sha256')==source['source_sha256']
            and receipt.get('parser')==M.PARSER and is_sha(receipt.get('id'))
            and is_sha(receipt.get('metadata_sha256')) and type(receipt.get('bytes')) is int and receipt['bytes']>0
            and isinstance(h,dict) and h.get('metadata_sha256')==receipt['metadata_sha256']
            and _h_evidence(source,h,operation),
            'RAW_BACKFILL_GEOMETRY','Возврат относится к другому CZI, каналу или сетке.')
    old=previous['source_receipt']
    require(not old or all(receipt[key]==old[key] for key in ('metadata_sha256','bytes')),
            'RAW_BACKFILL_HEADER','Параметры уже проверенного CZI изменились.')
    local=dict(source,locator=previous['locator'],archive=previous['archive'],
               archive_statistics=dict(legacy_family=previous['historical_family']))
    row=R._row(local,member,dict(receipt,path=source['filename']),h,None,journal_index,False,cancel)
    row['raw']=R.retained_statistics(row,previous['raw'],cancel)
    if operation==CORE:
        row['raw']=_observation(local,item['raw'],row['raw'])
    else:
        require(item['raw'] is None,'RAW_BACKFILL_PACKET','Ответ паспорта содержит незапрошенные измерения.')
    return row


def incorporate(value, basis, request, packet, *, cancel=None):
    """Apply a batch atomically. Different, disjoint parts may arrive in any order."""
    R.validate_inventory(value)
    rows=_request(request)
    ids={r['id'] for r in rows}
    require(plan(basis,request['operation'],selected=ids,cancel=cancel)['request']==request
            and value['experiment_id']==request['experiment_id'] and value['design']==request['design'],
            'RAW_BACKFILL_BASIS','Изменилась редакция или окно исходного запроса.')
    verify_sealed(packet,PACKET)
    results=packet.get('results')
    require(all(packet.get(k)==request[k] for k in ('experiment_id','operation'))
            and packet.get('request_id')==request['id'] and packet.get('scientific_qualification') is False
            and isinstance(results,list) and results,
            'RAW_BACKFILL_PACKET','Ответ относится к другому запросу или эксперименту.')
    by_id={r['id']:r for r in rows}
    original={address(r):r for r in basis['rows']}
    current={address(r):r for r in value['rows']}
    updated={}
    seen=set()
    waiting=Counter()
    reused=0
    index=M.journal_index(value['journals'])
    for result in results:
        check_cancel(cancel)
        rid=result['row_id']
        require(rid in by_id and rid not in seen,'RAW_BACKFILL_PACKET','Ответ содержит повтор или чужое поле.')
        seen.add(rid)
        if result['state']=='WAIT_SOURCE':
            require(isinstance(result.get('reason'),str) and result['reason']
                    and all(result.get(k) is None for k in ('receipt','header','raw')),
                    'RAW_BACKFILL_PACKET','Ожидание источника не содержит измерения.')
            waiting[result['reason']]+=1
            continue
        require(result['state']=='READY' and result.get('reason') is None,
                'RAW_BACKFILL_PACKET','Неизвестное состояние части возврата.')
        item=by_id[rid]
        source=item['source']
        key=address(source)
        pid=key[0]
        require(key in current and value['members'].get(pid)==basis['members'][pid],
                'RAW_BACKFILL_BASIS','Поле или участник вышли из текущей редакции.')
        acquired=_readback(original[key],source,value['members'][pid],result,request['operation'],index,cancel)
        if acquired=={k:v for k,v in current[key].items() if k!='backfill'}:
            reused+=1
            continue
        require(identity(current[key])==item['before_sha256'],'RAW_BACKFILL_STALE',
                'Паспорт этого поля уже изменился. Сверьте сведения и создайте новый запрос.')
        acquired['backfill']=dict(request_id=request['id'],packet_id=packet['id'],
                                  basis_id=basis['id'],operation=request['operation'])
        updated[key]=acquired
    if updated:
        merged=[updated.get(address(r),r) for r in value['rows']]
        new=R.revise_inventory(value,merged,packet_ids=sorted(set(value['packet_ids'])|{packet['id']}))
    else:
        new=value
    return dict(value=new,accepted=len(updated),reused=reused,waiting=dict(waiting),
                outside_packet=len(ids-seen))


def accept_saved(root, inventory_id, request, packet, *, cancel=None):
    """Publish through M05b with the same optimistic check as manual revisions."""
    from . import experiment_comparison as C, experiment_manager as E

    base=E.read(root)
    state=C.read_registry(root,base)
    versions=state.get(R.SLOT,{})
    basis=versions.get(request.get('basis'))
    current=versions.get(inventory_id)
    require(current and basis,'RAW_BACKFILL_BASIS','Нужны закреплённые исходная и текущая редакции паспортов.')
    require(not any(r['revision']>current['revision'] and set(r['projects'])&set(current['projects'])
                    for r in versions.values()),
            'RAW_BACKFILL_STALE','Есть более свежая редакция паспортов для одного из этих участников.')
    inventory=R.load(root,current)
    frozen=inventory if current==basis else R.load(root,basis)
    result=incorporate(inventory,frozen,request,packet,cancel=cancel)
    check_cancel(cancel)
    result['ref']=(R.publish(root,result['value'],expected=C.revisions(base,state)) if result['accepted'] else current)
    return result
