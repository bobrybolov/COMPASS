"""Independent, addressed return of native RAW measurements for M10b."""
from collections import Counter
import math

from . import experiment_fluorometry_protocol as P, experiment_fluorometry_raw as R
from . import experiment_fluorometry_sources as S
from .analysis_contracts import RouteError,identity,require,sealed,verify_sealed
from .analysis_input_passport import is_number,is_sha
from .core import check_cancel

REQUEST='compass.fluorometry-region-request/1'
PART='compass.fluorometry-region-part/1'
MASK='MASK_CORE'
EXPECTED_ERRORS=(RouteError,OSError,ValueError,KeyError,RuntimeError)
SIGNAL_KEYS={'J','V_raw','V_expected','J_net','V_net','range_adu','saturation','digital_endpoint','source'}


def raw_authority(row):
    return identity(dict(native=row['native'],header=row['native_header'],physical=row['physical'],
                         mode=row['mode_key'],archive=row.get('archive')))


def address(row,name,region=None,registration=None,archives=None):
    require(row['geometry_verified'] and row['channel_verified']
            and (name==MASK or not row['physical']['reason'])
            and is_sha(row['native_address']),'FLUORO_PHYSICAL_BINDING','Нет закреплённых RAW и физических координат.')
    native=dict(native_address=row['native_address'],source_sha256=row['source_sha256'])
    if name==MASK:
        _,support,proof=archives.mask_source(row)
        allowed=row['core_z']
        expected=support['Vm']
        source=dict(native,**proof,scope='EXACT_ACCEPTED_MASK_CORE_ON_NATIVE_FOOTPRINTS/1')
        exact_volume=None
    else:
        shape,expected=R.roi_scope(row,region)
        allowed=sorted({item[0] for item in shape['segments']})
        x,y=row['physical']['extent_xy_um']
        rectangle=[[0,0],[x,0],[x,y],[0,y]]
        native_area=R.overlap_area(R.local_xy(row,region['xy_um']).tolist(),rectangle)
        exact_volume=native_area*math.fsum(hi-lo for z,lo,hi in shape['segments'] if R.has_plane(row,z))
        source=dict(native,scope=identity(dict(**shape,excluded=(),shift=(0.,0.,0.))))
    require(is_number(expected) and expected>=0,'FLUORO_REGION_SUPPORT','Нет проверенного объёма области.')
    body=dict(field_id=row['id'],project_id=row['project_id'],biological_unit_id=row['biological_unit_id'],
              scene_id=row['scene_id'],target=row['target'],role='PROJECT',area=name,region=region,
              registration_id=registration['id'] if registration else None,source=source,V_expected=expected,
              V_observed_exact=exact_volume,
              raw_authority=raw_authority(row),
              source_z=allowed,available_z=[z for z in allowed if R.has_plane(row,z)],
              detector_limit=row['raw']['detector_limit_adu'])
    return sealed(body)


def _field_addresses(row,q,docs,archives):
    if q['domain']==P.MASK:
        return [address(row,MASK,archives=archives)]
    from .experiment_fluorometry import anatomical_scope
    areas,registration,reason=anatomical_scope(row,q,docs)
    require(not reason,reason or 'FLUORO_REGION_SUPPORT','Нет привязки всех необходимых зон.')
    return [address(row,name,region,registration) for name,region in areas.items()]


def plan(inventory,q,docs,archives,*,fields=None,measured=(),only_missing=True,cancel=None):
    P.validate(q)
    require(q['schema']==P.QUESTION and q['inventory_id']==inventory['id']
            and q['experiment_id']==inventory['experiment_id']
            and (q['domain']==P.ROI or q['domain']==P.MASK and q['estimand']=='MASK_RAW_MEAN'),
            'FLUORO_REGION_SCOPE','Выберите закреплённый вопрос измерения в маске CORE или анатомической ROI.')
    roster=[r for r in inventory['rows'] if r['project_id'] in q['projects'] and
            r['target']==q['target'] and r['environment']==q['environment']]
    selected=set(fields) if fields is not None else {r['id'] for r in roster}
    require(selected<={r['id'] for r in roster},'FLUORO_REGION_SCOPE','Запрошено чужое поле.')
    available,waiting,reused=[],[],0
    for row in roster:
        if row['id'] not in selected:
            continue
        check_cancel(cancel)
        try:
            if only_missing and q['domain']==P.MASK and archives.integral(row,mask=True) is not None:
                reused+=1
                continue
            areas=_field_addresses(row,q,docs,archives)
            for area in areas:
                if area['id'] in measured:
                    reused+=1
                else:
                    available.append(area)
        except EXPECTED_ERRORS as error:
            if getattr(error,'code',None)=='CANCELLED':
                raise
            waiting.append(dict(field_id=row['id'],scene_id=row['scene_id'],
                                project_id=row['project_id'],reason=getattr(error,'code','FLUORO_REGION_INPUT')))
    request=sealed(dict(schema=REQUEST,experiment_id=q['experiment_id'],environment=q['environment'],
                        target=q['target'],inventory_id=inventory['id'],question_id=q['id'],domain=q['domain'],
                        rows=sorted(available,key=lambda r:(r['project_id'],r['scene_id'],r['area']))))
    return dict(request=request,waiting=waiting,reused=reused)


def validate_request(value):
    verify_sealed(value,REQUEST)
    require(value.get('target') in P.TARGETS and value.get('environment') in ('REAL','SYNTHETIC')
            and value.get('domain') in (P.MASK,P.ROI)
            and all(is_sha(value.get(k)) for k in ('inventory_id','question_id'))
            and isinstance(value.get('rows'),list),'FLUORO_REGION_REQUEST','Неверная область запроса.')
    rows={}
    for row in value['rows']:
        verify_sealed(row)
        names={MASK} if value['domain']==P.MASK else {'TARGET','REFERENCE','BG_TARGET','BG_REFERENCE'}
        require(row['id'] not in rows and row['role']=='PROJECT' and row['target']==value['target']
                and row['area'] in names and is_number(row['V_expected']) and row['V_expected']>=0
                and is_sha(row['raw_authority']) and is_sha(row['field_id'])
                and is_sha(row['source']['source_sha256']) and is_sha(row['source']['native_address'])
                and row['source_z']==sorted(set(row['source_z'])) and row['available_z']==sorted(set(row['available_z']))
                and set(row['available_z'])<=set(row['source_z']),
                'FLUORO_REGION_REQUEST','Изменён или повторён адрес измерения.')
        rows[row['id']]=row
    return rows


def validate_signal(value,row):
    error='Нативный интеграл, опора, отсчёты или покрытие не согласованы с запросом.'
    require(isinstance(value,dict) and set(value)==SIGNAL_KEYS and value['J_net'] is None and value['V_net']==0
            and value['V_expected']==row['V_expected'] and is_number(value['V_raw']),
            'FLUORO_REGION_NUMBERS',error)
    volume,expected=value['V_raw'],row['V_expected']
    source=value['source']
    require(0<=volume<=expected+max(1e-8,1e-8*expected)
            and (row['V_observed_exact'] is None or
                 math.isclose(volume,row['V_observed_exact'],rel_tol=1e-8,abs_tol=1e-8))
            and set(source)==set(row['source'])|{'source_z','unavailable_source_z'}
            and {k:source[k] for k in row['source']}==row['source'],
            'FLUORO_REGION_NUMBERS',error)
    used,missing=source['source_z'],source['unavailable_source_z']
    require(sorted(set(used))==used and sorted(set(missing))==missing
            and set(used)<=set(row['available_z']) and set(missing)<=set(row['source_z'])-set(row['available_z'])
            and (row['area']==MASK or set(used)|set(missing)==set(row['source_z'])),
            'FLUORO_REGION_NUMBERS',error)
    if volume:
        span=value['range_adu']
        require(bool(used) and isinstance(span,list) and len(span)==2
                and all(type(x) is int for x in span) and 0<=span[0]<=span[1]<=65535
                and is_number(value['J']),'FLUORO_REGION_NUMBERS',error)
        average=value['J']/volume
        require(span[0]-1e-7<=average<=span[1]+1e-7,'FLUORO_REGION_NUMBERS',error)
        for key,limit in (('digital_endpoint',65535),('saturation',row['detector_limit'])):
            fraction=value[key]
            require((fraction is None if limit is None else
                     is_number(fraction) and -1e-10<=fraction<=1+1e-10
                     and (span[1]>=limit or fraction==0) and (span[0]<limit or abs(fraction-1)<1e-10)),
                    'FLUORO_REGION_NUMBERS',error)
    else:
        require(all(value[k] is None for k in ('J','range_adu','saturation','digital_endpoint')),
                'FLUORO_REGION_NUMBERS',error)
    return value


def validate_part(part,request):
    rows=validate_request(request)
    verify_sealed(part,PART)
    require(part.get('request_id')==request['id'] and isinstance(part.get('items'),dict)
            and set(part['items'])<=set(rows),'FLUORO_REGION_PART','Возврат относится к другому запросу.')
    for key,item in part['items'].items():
        if item.get('signal') is not None:
            require(item.get('reason') is None,'FLUORO_REGION_PART','У измеренной области указана ошибка.')
            validate_signal(item['signal'],rows[key])
        else:
            require(isinstance(item.get('reason'),str) and 0<len(item['reason'])<=160,
                    'FLUORO_REGION_PART','Для незавершённой области нужна причина.')
    return part


def current(request,inventory,q,docs,archives,*,selected=None,cancel=None):
    indexed=validate_request(request)
    selected=set(indexed) if selected is None else set(selected)
    require(selected<=set(indexed),'FLUORO_REGION_SCOPE','Область отсутствует в запросе.')
    rows=[row for key,row in indexed.items() if key in selected]
    field_ids={r['field_id'] for r in rows}
    now=plan(inventory,q,docs,archives,fields=field_ids,only_missing=False,cancel=cancel)['request']
    entries={r['id']:r for r in now['rows']}
    require(all(now[k]==request[k] for k in ('experiment_id','environment','target','inventory_id','question_id','domain'))
            and all(entries.get(r['id'])==r for r in rows),'FLUORO_REGION_STALE',
            'Изменились паспорт, привязка области, маска или принятая опора; составьте новый запрос.')
    return rows


def calculate(request,inventory,q,docs,archives,reader,*,assets=(),selected=None,cancel=None,progress=lambda *_:None):
    rows=current(request,inventory,q,docs,archives,selected=selected,cancel=cancel)
    by_id={row['id']:row for row in inventory['rows']}
    items={}
    for i,area in enumerate(rows):
        check_cancel(cancel)
        progress(i,len(rows),f'{area["scene_id"]} · {area["area"]}')
        row=by_id[area['field_id']]
        try:
            signal=(S.mask_core(row,archives,reader,cancel,assets=assets) if area['area']==MASK else
                    R.roi(row,area['region'],reader,cancel=cancel))
            items[area['id']]=dict(signal=validate_signal(signal,area),reason=None)
        except EXPECTED_ERRORS as error:
            if getattr(error,'code',None)=='CANCELLED':
                raise
            items[area['id']]=dict(signal=None,reason=getattr(error,'code','FLUORO_RAW_READ_FAILED'))
    progress(len(rows),len(rows),'Нативные измерения готовы к сверке')
    return sealed(dict(schema=PART,request_id=request['id'],items=items))


def receipt(request,part):
    validate_part(part,request)
    return sealed(dict(schema=P.REGION_RETURN,request=request,part=part,scientific_qualification=False,
                       **{k:request[k] for k in ('experiment_id','environment','target','inventory_id','question_id')}))


def validate_receipt(value):
    verify_sealed(value,P.REGION_RETURN)
    require(value==receipt(value['request'],value['part']),
            'FLUORO_REGION_RECEIPT','Квитанция не совпала с проверенным возвратом.')
    return value


class Received:
    """Index by exact area identity. A repeated payload never changes its value."""
    def __init__(self,q,documents=()):
        self.values={}
        self.masks={}
        for value in documents:
            validate_receipt(value)
            require(value['question_id']==q['id'],'FLUORO_REGION_SCOPE','Возврат другого вопроса.')
            rows={r['id']:r for r in value['request']['rows']}
            for key,item in value['part']['items'].items():
                signal=item['signal']
                if signal is None:
                    continue
                existing=self.values.get(key)
                require(existing is None or existing[0]==signal,'FLUORO_REGION_CONFLICT',
                        'Для того же адреса получен другой нативный интеграл.')
                self.values[key]=existing or (signal,value['id'])
                row=rows[key]
                if row['area']==MASK:
                    self.masks[row['field_id'],row['raw_authority']]=key

    def __call__(self,row,name,**scope):
        if not self.values:
            return None
        if name==MASK:
            key=self.masks.get((row['id'],raw_authority(row)))
        else:
            try:
                key=address(row,name,**scope)['id']
            except RouteError:
                return None
        record=self.values.get(key)
        if record:
            signal,id_=record
            return dict(signal,source=dict(signal['source'],region_return_id=id_,region_address=key))
        return None


def counts(part):
    return Counter(entry['reason'] or 'ACCEPTED' for entry in part['items'].values())
