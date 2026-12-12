"""One-animal summaries on verified field supports, independent field and mask axes."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import math
from pathlib import Path

from . import analysis_field_geometry as G, analysis_summary_profiles as S
from .analysis_contracts import require, sealed, verify_sealed
from .analysis_dataset_math import COUNTS, TOL, ratio
from .analysis_field_inputs import FieldInputs
from .analysis_input_passport import _json, _read_bytes, is_sha
from .core import Cancelled, RouteError, atomic_bytes, canonical, check_cancel, finite, identity

SCHEMA = 'compass.animal-field-summary/1'
PUBLICATION = 'compass.animal-field-summary-publication/1'
FIELD = 'compass.animal-field-contribution/1'
OPERATOR = 'COMMON_CORE_DETECTIONS_PARENT_XY_SCALE_AND_GUARDS/1'
TRACE = 'EXACT_ID_LEDGER/1'
OBSERVED, SECTION = 'OBSERVED_CORE', 'SECTION_THICKNESS'
DEPTHS = OBSERVED, SECTION
VALUES = ('V_um3','Vm_um3','V_P10_um3',*COUNTS)
MAX_BYTES = 128*1024**2


def pair_id(target,donor):
    return f'{target}|{donor}'


def _id_ledger(row):
    """Address discrete memberships independently of floating-point reductions."""
    return identity(dict(zones={z:{key:v[key] for key in ('anchor_ids','intersect_ids','p10_ids')}
                                for z,v in row['values'].items()},
                         anchors={key:dict(object_key=v['object_key'],donor_id=v['donor_id'])
                                  for key,v in row['anchors'].items()},
                         donor_excluded_anchors=row['donor_excluded_anchors']))


def _compact(result, field_name, *, pair):
    data = []
    for row in result['rows']:
        values = {z:{k:v[k] for k in (*VALUES,'state','reason')} for z,v in row['values'].items()}
        data.append(dict(id=row['id'],id_ledger_sha256=_id_ledger(row),
                         target=row['target'],donor=row['donor'],values=values,
                         guard_reason=row['guard']['reason'],layers=row['layers'],
                         z_representation=row['z_representation'],donor_excluded_anchors=row['donor_excluded_anchors']))
    return dict(pair=pair, field_id=result['id'], field_name=field_name, rows=data)


def _field(inputs, scene, cohort, pairs, run_id, cancel, *, previous=None, supplement=None):
    addresses = [inputs.unit_rows.get((scene,t)) for t in inputs.targets]
    native = ((next((r.data for r in addresses if r),{})).get('native') or {})
    name = (native.get('scene') or {}).get('selectors',{}).get('S')
    czi = Path((native.get('file') or {}).get('path','')).name
    caption = f'{czi} · S{name:03d}' if czi and type(name) is int else scene
    try:
        channels,binding = inputs.load(scene,cohort,filters=S.PROFILES[1:],summary=True,frozen_field=previous,cancel=cancel)
        if previous is not None:
            binding['supplement']=supplement
        prepared = G.prepare(channels,inputs.reference,details=True,cancel=cancel)
        variants = {}
        for a,b in pairs:
            check_cancel(cancel)
            field = G.measure_prepared(prepared,binding=binding, target_profile=a,donor_profile=b,
                reference_source=inputs.reference_source,details=True,cancel=cancel)
            key = pair_id(a,b)
            variants[key] = _compact(field.result,caption,pair=key)
            if previous is not None:
                old=previous['variants'][key]['rows']
                for before,after in zip(old,variants[key]['rows'],strict=True):
                    x,y=before['values']['WHOLE'],after['values']['WHOLE']
                    require((before['target'],before['donor'])==(after['target'],after['donor'])
                            and all(x[k]==y[k] for k in ('N_anchor','N_intersect'))
                            and all(_equal_volume(x[k],y[k]) for k in ('V_um3','Vm_um3')),
                            'COMMON_P10_SOURCE_CHANGED','Исходные вклады CORE изменились при переносе P10.')
        return sealed(dict(schema=FIELD,run_id=run_id,scene_id=scene,caption=caption,
            reason=None, parent=prepared.parent, source_channels=binding['channels'], variants=variants))
    except Cancelled:
        raise
    except RouteError as error:
        return sealed(dict(schema=FIELD,run_id=run_id,scene_id=scene,caption=caption,
            reason=error.code,parent=None,source_channels={},variants={}))


def _cached_field(path, run_id, scene, variants):
    if path is None or not path.is_file():
        return None
    raw,_ = _read_bytes(path,4*1024**2)
    row = verify_sealed(_json(raw),FIELD)
    require(row['scene_id']==scene and row['run_id']==run_id and set(row['variants'])==set(variants),
            'SUMMARY_CHECKPOINT','Контрольная точка относится к другой редакции.')
    return row


def build(source, group, *, assets=None, plan=None, supplement=None, mixed=None, checkpoint=None,
          workers=1, project_directory=None, common_reference=None, previous=None,
          progress=lambda *_: None, cancel=None):
    require(group in source.groups,'SUMMARY_MODE','Выберите режим анализа численного снимка.')
    require(type(workers) is int and 1<=workers<=4,'SUMMARY_WORKERS','Допустимо от одного до четырёх рабочих потоков.')
    inputs = FieldInputs(source,group,assets=assets,plan=plan,supplement=supplement,
                        project_directory=project_directory,common_reference=common_reference,cache=True,cancel=cancel)
    passport = source.passport
    if previous is not None:
        previous=verify_sealed(previous,SCHEMA)
        original=previous['input']
        require(common_reference and original['group']==group
                and all(original[k]==passport[k] for k in ('snapshot_id','numeric_id','commit_sha256','source_project_id')),
                'COMMON_P10_SOURCE_CHANGED','Откройте исходный численный снимок выбранной сводки.')
        require(all(not f['reason'] and set(f['variants'])==set(original['profiles'])
                    for f in previous['fields'].values()),
                'COMMON_P10_FIELDS_REQUIRED','Нужна полная исходная сводка с доступными полями.')
        context=dict(original,p10_reference=inputs.reference_source,p10_parent_summary_id=previous['id'],
                     trace_contract=TRACE)
        context.pop('guard_resolution',None)
        rosters,profiles,expected=context['rosters'],context['profiles'],context['expected_fields']
        pairs=[(v['target_profile'],v['donor_profile']) for v in profiles.values()]
    else:
        rosters = S.field_rosters(source,inputs.snapshot,inputs.files,inputs.supplement,inputs.units)
        pairs = [(p,p) for p in S.PROFILES]
        if mixed and tuple(mixed) not in pairs:
            require(len(mixed)==2 and all(p in S.PROFILES for p in mixed),
                    'SUMMARY_PROFILE','Выбраны неизвестные профили цели или донора.')
            pairs.append(tuple(mixed))
        expected = sorted(rosters['ALL_EXPECTED']['scene_ids'])
        profiles = {pair_id(a,b):dict(target_profile=a,donor_profile=b) for a,b in pairs}
        context = dict(schema='compass.animal-field-summary-input/1',operator=OPERATOR,trace_contract=TRACE,
            project=passport['project'],source_project_id=passport['source_project_id'],
            snapshot_id=passport['snapshot_id'],numeric_id=passport['numeric_id'],commit_sha256=passport['commit_sha256'],
            original_registered_tissue_units=passport['registered_tissue_units'],group=group,
            p10_reference=inputs.reference_source,p16_revision=inputs.supplement_source,
            mask_protocol=S.PROFILE_PROTOCOL,profiles=profiles,rosters=rosters,expected_fields=expected)
    if inputs.reference:
        context['guard_profile'] = inputs.reference
    if inputs.guard_resolution:
        context['guard_resolution'] = inputs.guard_resolution
    if inputs.common_operator_id:
        context.update(target_scope=list(inputs.targets),common_operator_id=inputs.common_operator_id)
    first=next(iter(inputs.units.values()),{})
    if first.get('qualified_target_scope'):
        context.update(qualified_target_scope=list(inputs.targets),common_set_id=first['common_set_id'],
                       check_qualification='ENGINEERING_ONLY',admission_p10_reference_id=first['admission_p10_reference_id'])
    context = sealed(context)
    check_dir = Path(checkpoint)/context['id'] if checkpoint else None

    def one(scene):
        check_cancel(cancel)
        cache_file = check_dir/(identity(scene)+'.json') if check_dir is not None else None
        cached = _cached_field(cache_file,context['id'],scene,profiles)
        if cached is not None:
            return cached
        orig=previous['fields'][scene] if previous is not None else None
        result = _field(inputs,scene,rosters['ALL_EXPECTED'],pairs,context['id'],cancel,
                        previous=orig,supplement=context['p16_revision'])
        if orig is not None:
            require(result['reason'] is None,'COMMON_P10_FIELD_RECALC_REQUIRED',
                    'Не удалось пересчитать P10 на исходных масках поля.',
                    scene=scene,field_reason=result['reason'])
        # Incomplete data can be supplied later. Preserve finished fields only.
        channels = result['source_channels']
        if cache_file is not None and channels and all(
            f['state']=='VERIFIED' for u in channels.values() for f in u['files'].values()
        ) and all(u['profile_diagnostics'] is not None for u in channels.values()):
            check_cancel(cancel)
            atomic_bytes(cache_file,canonical(result))
        return result

    fields = {}
    progress('Поля',0,len(expected))
    if workers == 1:
        for i,scene in enumerate(expected,1):
            fields[scene] = one(scene)
            progress('Поля',i,len(expected))
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for offset in range(0,len(expected),workers):
                check_cancel(cancel)
                block = expected[offset:offset+workers]
                for scene,result in zip(block,pool.map(one,block)):
                    fields[scene] = result
                    progress('Поля',len(fields),len(expected))
    check_cancel(cancel)
    return sealed(dict(schema=SCHEMA, biological_n=1, input=context, fields=fields,
                       scientific_qualification=False))


def view(summary, *, cohort='ALL_EXPECTED', profile=None, zone='WHOLE', depth=OBSERVED,
         thickness=40., tissue_assumption=False, count_rule='N_anchor', support_index=0):
    context = summary['input']
    profile = profile or pair_id('ALL_IDS','ALL_IDS')
    require(cohort in context['rosters'] and profile in context['profiles']
            and zone in G.ZONES and depth in DEPTHS and count_rule in COUNTS and type(tissue_assumption) is bool
            and type(support_index) is int and 0<=support_index<len(G.ROWS),
            'SUMMARY_VIEW','Недоступный состав, профиль, зона или глубина.')
    return dict(cohort=cohort,profile=profile,zone=zone,depth=depth,count_rule=count_rule,support_index=support_index,
                thickness_um=finite(thickness,positive=True),
                tissue_model='ALL_OBSERVED_COMMON_CORE' if tissue_assumption else None)


def _factors(field, thickness):
    p = field['parent']
    return ratio(thickness,p['effective_depth_um']) if p is not None else None


def estimate_factor(field,k):
    # A proved empty parent has additive zero for every measured nested support.
    # The depth ratio remains undefined, including when shown in the UI.
    parent = field['parent']
    return 1. if k is None and parent is not None and parent['V_um3']==0 else k


def _state(count, expected, available, *, denominator=None):
    if count is None:
        return 'UNAVAILABLE'
    if available < expected:
        return 'PARTIAL'
    if denominator == 0:
        return 'EMPTY_SUPPORT'
    return 'OBSERVED'


def _cells(entries, expected, *, p10=False):
    if p10:
        keys = ('N_P10','V_P10_um3')
    else:
        keys = ('V_um3','Vm_um3','N_anchor','N_intersect')
    cells = {}
    for key in keys:
        good = [(scale,row[key]) for scale,row in entries if row[key] is not None]
        value = math.fsum(k*x for k,x in good) if good else None
        cells[key] = dict(value=value,fields=len(good),expected=expected,
                          state=_state(value,expected,len(good)))
    return cells


def _density(entries, key, volume, expected):
    paired = [(scale,r[key],r[volume]) for scale,r in entries if None not in (r[key],r[volume])]
    n = math.fsum(k*a for k,a,_ in paired) if paired else None
    v = math.fsum(k*b for k,_,b in paired) if paired else None
    return dict(value=ratio(n,v,1e9),numerator=n,denominator=v,fields=len(paired),expected=expected,
                state=_state(n,expected,len(paired),denominator=v),unit='detections/mm³')


def summarize(summary, choice, *, cancel=None):
    """Derive a view by summing additive contributions on matching fields."""
    context = summary['input']
    fields = summary['fields']
    cohort = context['rosters'][choice['cohort']]
    expected = set(cohort['scene_ids'])
    by_row = [[] for _ in G.ROWS]
    support_by_field = {}
    zone,profile = choice['zone'],choice['profile']
    for scene in sorted(expected):
        check_cancel(cancel)
        field = fields[scene]
        variant = field['variants'].get(profile)
        k = _factors(field,choice['thickness_um'])
        support_by_field[scene] = dict(caption=field['caption'],parent=field['parent'],k=k,reason=field['reason'])
        if variant:
            for stack,row in zip(by_row,variant['rows']):
                stack.append((scene,row,estimate_factor(field,k)))
    rows = []
    for (target,donor), contributions in zip(G.ROWS,by_row):
        obs = [(1.,row['values'][zone]) for _,row,_ in contributions]
        scaled = [(k,row['values'][zone]) for _,row,k in contributions if k is not None]
        measures = {}
        for depth,entries in ((OBSERVED,obs),(SECTION,scaled)):
            n = len(expected)
            cells = {**_cells(entries,n),**_cells(entries,n,p10=True)}
            densities = {key:_density(entries,key,'V_P10_um3' if key=='N_P10' else 'V_um3',n) for key in COUNTS}
            volumes = [(scale,r['Vm_um3'],r['V_um3']) for scale,r in entries
                       if None not in (r['Vm_um3'],r['V_um3'])]
            vm = math.fsum(k*a for k,a,_ in volumes) if volumes else None
            v = math.fsum(k*b for k,_,b in volumes) if volumes else None
            fraction = dict(value=ratio(vm,v),numerator=vm,denominator=v,fields=len(volumes),expected=n,
                            state=_state(vm,n,len(volumes),denominator=v),unit='1')
            free = dict(value=(max(0.,v-vm) if volumes else None),fields=len(volumes),expected=n,
                        state=_state(vm,n,len(volumes),denominator=v),unit='µm³')
            measures[depth] = dict(cells=cells,density=densities,mask_fraction=fraction,free=free)
        z = [r['z_representation'] for _,r,_ in contributions if r['z_representation'] is not None and zone=='WHOLE']
        axial = None
        if z:
            o,e = sum(v['O'] for v in z),math.fsum(v['E'] for v in z)
            count = sum(v['N'] for v in z)
            axial = dict(O=o,E=e,ratio=ratio(o,e),N=count,fields=len(z),
                         delta_pp=(100*(o-e)/count if count else None))
        missing = Counter(r['values'][zone]['reason'] or r['guard_reason'] for _,r,_ in contributions
                          if r['values'][zone]['reason'] or r['guard_reason'])
        missing.update(support_by_field[s]['reason'] or 'SUMMARY_FIELD_UNAVAILABLE'
                       for s in expected-{a for a,_,_ in contributions})
        rows.append(sealed(dict(target=target,donor=donor,source_summary_id=summary['id'],choice=choice,
            expected_fields=len(expected),contributions={s:r['id'] for s,r,_ in contributions},
            missing_reasons=dict(missing),depths=measures,z_representation=axial)))
    return sealed(dict(source_summary_id=summary['id'],choice=choice,cohort_id=cohort['id'],
        fields=support_by_field, rows=rows))


def _equal_volume(a,b):
    return a==b or (a is not None and b is not None and math.isclose(a,b,rel_tol=TOL['rtol'],abs_tol=TOL['atol']))


def _restore_legacy_row(actual,origin,message):
    """Re-sum archived floating values to reproduce the original row seal."""
    row = dict(actual,values={})
    for z,observed in actual['values'].items():
        expected = origin['values'][z]
        cell = dict(observed,**{k:expected[k] for k in ('V_um3','Vm_um3','V_P10_um3')})
        cell.update(G.derived_values(cell))
        row['values'][z] = cell
    require(len(actual['layers'])==len(origin['layers']),'SUMMARY_DRILL_VALUES',message)
    layers = []
    for saw,wanted in zip(actual['layers'],origin['layers']):
        require(_equal_volume(saw['V_um3'],wanted['V_um3']),'SUMMARY_DRILL_VALUES',message)
        layers.append(dict(saw,V_um3=wanted['V_um3']))
    row['layers'] = layers
    # Preserve discrete checks before recovering floating reductions from the seal.
    if actual['z_representation'] is not None and origin['z_representation'] is not None:
        zr,ez = actual['z_representation'],origin['z_representation']
        require(all(_equal_volume(zr[k],ez[k]) for k in ('E','ratio')),'SUMMARY_DRILL_VALUES',message)
        row['z_representation'] = dict(zr,E=ez['E'],ratio=ez['ratio'])
    return sealed(row)['id']


def verify_field(summary,scene,profile,index,result):
    """Match the exact discrete contribution and tolerance-bound physical sums."""
    entry,context = summary['fields'][scene],summary['input']
    origin = entry['variants'][profile]['rows'][index]
    b = result['binding']
    actual = result['rows'][index]
    pair = context['profiles'][profile]
    message = 'Для точного перехода подключите исходные маски, план и диагностику этой сводки.'
    require(b['scene_id']==scene and b['snapshot_id']==context['snapshot_id']
            and b['analysis_group']==context['group'] and b['source_commit_sha256']==context['commit_sha256']
            and b['channels']==entry['source_channels']
            and result['reference_source']==context['p10_reference']
            and (actual['target'],actual['donor'])==(origin['target'],origin['donor'])
            and actual['target_profile']==pair['target_profile']
            and (actual['donor'] is None or actual['donor_profile']==pair['donor_profile']),
            'SUMMARY_DRILL_STALE',message)
    for z, expected in origin['values'].items():
        observed = actual['values'][z]
        for value in (*COUNTS,'state','reason'):
            require(observed[value]==expected[value],'SUMMARY_DRILL_VALUES',message)
        for value in ('V_um3','Vm_um3','V_P10_um3'):
            require(_equal_volume(observed[value],expected[value]),'SUMMARY_DRILL_VALUES',message)
    if 'id_ledger_sha256' in origin:
        require(_id_ledger(actual)==origin['id_ledger_sha256'],'SUMMARY_DRILL_STALE',message)
    elif actual['id']!=origin['id']:
        require(_restore_legacy_row(actual,origin,message)==origin['id'],'SUMMARY_DRILL_STALE',message)
    return origin['id']


def publication(summary, choice):
    return sealed(dict(schema=PUBLICATION,summary=summary,view=choice))


def write(path, summary, choice, *, cancel=None):
    data = canonical(publication(summary,choice))
    require(len(data)<=MAX_BYTES,'SUMMARY_SIZE','Сводка превышает размер переносимого файла.')
    check_cancel(cancel)
    atomic_bytes(Path(path),data)


def read(path, source=None, *, cancel=None):
    raw,_ = _read_bytes(Path(path),MAX_BYTES)
    check_cancel(cancel)
    artifact = verify_sealed(_json(raw),PUBLICATION)
    summary = verify_sealed(artifact['summary'],SCHEMA)
    context = verify_sealed(summary['input'],'compass.animal-field-summary-input/1')
    trace_contract = context.get('trace_contract')
    require(summary['biological_n']==1 and context['operator']==OPERATOR and trace_contract in (None,TRACE)
            and identity(context['mask_protocol'])==identity(S.PROFILE_PROTOCOL),
            'SUMMARY_VERSION','Версия оператора или строгого профиля не поддерживается.')
    if context.get('guard_profile'):
        from .measurement_guard import validate_reference
        profile = validate_reference(context['guard_profile'])
        require((context['p10_reference'] or {}).get('reference_id')==profile['id'],
                'SUMMARY_GUARD_REFERENCE','Эталон P10 не совпал с сохранённой сводкой.')
        if profile.get('experiment_id'):
            from .experiment_p10 import validate_scope
            scope = validate_scope(profile,context['p10_reference'].get('scope'),{context['source_project_id']},
                                   profile['environment_kind'])
            p=context['project']
            require(scope['project_id']==p['canonical_project_id']
                    and (not p['biological_unit_id'] or scope['biological_unit_id']==p['biological_unit_id']),
                    'SUMMARY_GUARD_REFERENCE','Общий эталон P10 относится к другому животному.')
    if source is not None:
        for key in ('snapshot_id','numeric_id','source_project_id','commit_sha256'):
            require(context[key]==source.passport[key], 'SUMMARY_FOREIGN',
                    'Сводка относится к другому численному снимку.')
    expected = context['expected_fields']
    valid_set = set(expected)
    rosters = context['rosters']
    require(valid_set==set(summary['fields']) and len(valid_set)==len(expected)
            and rosters['ALL_EXPECTED']['scene_ids']==expected
            and all(len(r['scene_ids'])==len(set(r['scene_ids'])) and set(r['scene_ids'])<=valid_set
                    and is_sha(r['id']) for r in rosters.values()),
            'SUMMARY_ROSTER','В сводке нарушена опись полей.')
    if S.BROAD in rosters:
        strict = verify_sealed(rosters[S.BROAD],'compass.summary-field-roster/1')
        require(strict['numeric_id']==context['numeric_id']
                and valid_set-set(strict['scene_ids'])==set(strict['diagnostic_exclusions'])
                and all(v and set(v)<={'AF488_REVIEW_QUEUE','AF488_P16_FAIL'}
                        for v in strict['diagnostic_exclusions'].values()),
                'SUMMARY_ROSTER','Диагностический состав относится к другому снимку или очереди.')
    if source is not None:
        require({k:v for k,v in rosters.items() if k!=S.BROAD}==source.cohorts,
                'SUMMARY_ROSTER','Решения по полям не совпали с численным снимком.')
    profiles = context['profiles']
    require({pair_id(p,p) for p in S.PROFILES}<=set(profiles) and len(profiles)<=len(S.PROFILES)+1
            and all(v['target_profile'] in S.PROFILES and v['donor_profile'] in S.PROFILES
                    and k==pair_id(v['target_profile'],v['donor_profile']) for k,v in profiles.items()),
            'SUMMARY_PROFILE','Нарушена опись профилей цели и донора.')
    for scene,field in summary['fields'].items():
        check_cancel(cancel)
        verify_sealed(field,FIELD)
        require(field['run_id']==context['id'] and field['scene_id']==scene
                and (set(field['variants'])==set(context['profiles']) or field['reason'] and not field['variants'])
                and all([(r['target'],r['donor']) for r in v['rows']]==list(G.ROWS)
                        and all(is_sha(r['id']) and (trace_contract is None or is_sha(r.get('id_ledger_sha256')))
                                for r in v['rows']) for v in field['variants'].values()),
                'SUMMARY_FIELD_SCOPE','Строка относится к другому набору опор, профилей или полю.')
    selection = dict(artifact['view'])
    selection.setdefault('support_index',0)
    choice = view(summary,cohort=selection['cohort'],profile=selection['profile'],zone=selection['zone'],
                  depth=selection['depth'],thickness=selection['thickness_um'],count_rule=selection['count_rule'],
                  support_index=selection['support_index'],
                  tissue_assumption=selection['tissue_model']=='ALL_OBSERVED_COMMON_CORE')
    require(choice==selection,'SUMMARY_VIEW','У сохранённого представления повреждены параметры.')
    return summary,choice
