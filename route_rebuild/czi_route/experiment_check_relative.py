"""Apply a frozen M06b anatomical or LoG question to one declared CHECK."""
from math import fsum
from types import SimpleNamespace

from . import experiment_fluorometry as F, experiment_fluorometry_protocol as P
from . import experiment_fluorometry_raw as Raw, experiment_fluorometry_registry as R
from . import experiment_fluorometry_sources as S, experiment_raw_inventory as Inventory
from .analysis_contracts import require
from .analysis_dataset_math import number
from .core import RouteError


def _question(root,state,project,q):
    estimand='ZONE_RATIO' if q['metric']=='RAW_ZONE_RATIO' else 'LOG_CONTRAST'
    refs=state.get(R.SLOT,{})
    options=[R.load(root,ref) for ref in refs.values() if ref['schema']==P.QUESTION
             and ref['environment']==project['environment'] and ref['target']==q['channels'][0]
             and (q['raw_question_id'] is None or ref['id']==q['raw_question_id'])]
    compatible=[v for v in options if v['estimand']==estimand and project['project_id'] in v['projects']]
    require(len(compatible)==1,'WAIT_RELATIVE_RAW_QUESTION',
            'Выберите одну закреплённую редакцию отношения зон или контраста LoG для этого животного.')
    value=compatible[0]
    require(value['experiment_id']==state['experiment_id'], 'FLUORO_ROSTER','Вопрос другого эксперимента.')
    return value


def _row(root,state,project,records,scene,q,question):
    inv=state.get(Inventory.SLOT,{}).get(question['inventory_id'])
    require(inv,'WAIT_RAW_INVENTORY','Нужен паспорт RAW, закреплённый этим вопросом.')
    value=Inventory.load(root,inv)
    pid=project['project_id']
    matches=[r for r in value['rows'] if (r['project_id'],r['scene_id'],r['target'])==(pid,scene,q['channels'][0])]
    require(len(matches)==1,'WAIT_LOCAL_NATIVE_RAW','Нужен паспорт native RAW для этого CHECK.')
    row=matches[0]
    frozen=records['sample','current']
    member=next((r for r in frozen['selected'] if r['scene_key']==scene),{})
    scene_record=records.get(('scene',scene),{})
    native=row.get('native') or {}
    require(row['biological_unit_id']==project['biological_unit_id'] and row['environment']==project['environment']
            and row['source_sha256']==member.get('source_sha256')==scene_record.get('source_sha256')
            and row['source_sha256'] and row['geometry_verified'] and row['channel_verified']
            and row['core_z']==member.get('core_source_z') and native.get('selectors')==scene_record.get('selectors')
            and all(native.get(k)==scene_record.get(k) for k in ('source_z','shape_yx','spacing_xyz_um'))
            and native.get('channel_index')==scene_record.get('channel_map',{}).get(q['channels'][0]),
            'CHECK_RAW_ADDRESS','Редакция съёмки или точные приобретённые Z CHECK отличаются от паспорта.')
    if project['environment']=='REAL':
        from .reference_windows import require_reference_core
        require_reference_core(scene_record,records.get(('window',scene)),row['core_z'])
    return row


def _assert_zone_z(row, regions):
    source_edges=(row.get('physical') or {}).get('source_z_edges_um',{})
    acquired=set(row['core_z'])
    require(acquired and all(str(z) in source_edges for z in acquired),'CHECK_RELATIVE_Z_UNAVAILABLE',
            'Нужны физические границы приобретённых плоскостей CHECK.')
    slabs=[source_edges[str(z)] for z in acquired]
    for name in ('TARGET','BG_TARGET','REFERENCE','BG_REFERENCE'):
        require(name in regions,'FLUORO_REGIONS_REQUIRED','Нужны обе зоны и независимые фоны.')
        lo,hi=regions[name]['z_um']
        length=fsum(max(0.,min(hi,right)-max(lo,left)) for left,right in slabs)
        require(abs(length-(hi-lo))<=1e-7,'CHECK_RELATIVE_ROI_OUTSIDE_CORE',
                'Одна из областей выходит за приобретённое окно CHECK.')


def _saved(root,state,question,row):
    refs=state.get(R.SLOT,{})
    for ref in sorted(refs.values(),key=lambda r:r['order'],reverse=True):
        if ref['schema']!=P.REPORT or ref['target']!=question['target'] or ref['environment']!=question['environment']:
            continue
        old=R.load(root,ref)
        if old['question']!=question:
            continue
        for field in old['fields']:
            if (field['id']==row['id'] and field['project_id']==row['project_id'] and
                field['scene_id']==row['scene_id'] and field['source_sha256']==row['source_sha256'] and
                field['native_address']==row['native_address'] and field['value'] is not None):
                return field,old['id']
    return None,None


def measure(root,state,project,records,scene,q,boundary):
    question=_question(root,state,project,q)
    row=_row(root,state,project,records,scene,q,question)
    docs=R.eligible_documents(root,state,question)
    indexed=P.index(docs)
    if question['estimand']=='ZONE_RATIO':
        anatomy=next((p for p in indexed[P.ANATOMY] if p['id']==question['anatomy_id']),None)
        require(anatomy,'FLUORO_ANATOMY_REQUIRED','Нужна совместимая регистрация зон.')
        regions,_,why=P.regions(anatomy,indexed[P.REGISTRATION],row)
        require(not why,why or 'FLUORO_ANATOMY_REQUIRED','Анатомическая регистрация поля не подтверждена.')
        _assert_zone_z(row,regions)
    boundary()
    field,report=_saved(root,state,question,row)
    if field is None:
        reader=Raw.NativePlanes()

        def poll_cancel():
            boundary()
            return False

        field=F._field(row,question,F._profiles(question,docs),indexed,S.Archives(()),
                       reader,True,root,{},SimpleNamespace(is_set=poll_cancel))
        boundary()
    require(field['value'] is not None,field['reason'] or 'WAIT_LOCAL_NATIVE_RAW',
            'Нет проверенного измерения выбранного вопроса на этом CHECK.')
    zone=question['estimand']=='ZONE_RATIO'
    zones=field.get('zones') or {}
    numerator=zones['TARGET']['J_net']/zones['TARGET']['V_net'] if zone else None
    denominator=zones['REFERENCE']['J_net']/zones['REFERENCE']['V_net'] if zone else None
    if zone:
        _assert_zone_z(row,{k:v['region'] for k,v in zones.items()})
    points=[p['value'] for p in field.get('objects',()) if number(p['value'])]
    return dict(scene_id=scene,source_pins={},used=True,
                samples=[field['value']] if zone else points,
                relative=dict(question=question,field=field,report_id=report,
                              profile_id=field['scale_profile'] if zone else question['log_profile'],
                              numerator=numerator,denominator=denominator,inventory_id=question['inventory_id'],
                              source_sha256=row['source_sha256'],native_address=row['native_address'],
                              core_z=row['core_z'],origin='SAVED_M06B' if report else 'LOCAL_NATIVE_CZI'))
