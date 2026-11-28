"""Paired RAW / W / adaptive XY CHECK. Independent of the canonical P17 route."""
from itertools import product
from pathlib import Path

import numpy as np

from .analysis_contracts import TARGETS, atomic_json, file_hash, identity, read, require, sealed, verify_sealed
from .analysis_xy_qc_contracts import hex_digest
from .core import MODEL_SHA256
from .xy_protocol import ADAPTIVE, PROFILE
from . import xy_volume_input as I, xy_volume_workflow as W

SCHEMA = 'compass.xy-check-abc/1'
RAW = 'compass.xy-check-raw-preparation/1'
ARMS = ('A_XY_BASE_RAW', 'B_XY_BASE_W', 'C_XY_ADAPTIVE_W')
CONTRASTS = (('B−A', 1, 0), ('C−B', 2, 1), ('C−A', 2, 0))


def raw_scene(context, source, preparation, *, boundary):
    """Resolve an original CZI by its preparation hash, native scene and channels."""
    from .comparison_inputs import _raw
    scene_id = source['scene_key']
    snapshot = context['snapshot']
    scene = next((r['value'] for r in snapshot['records'] if r['kind']=='scene' and r['id']==scene_id), None)
    require(scene and preparation.get('schema')=='external-p05-scene-publication/1',
            'XY_ABC_RAW_SOURCE_MISSING', 'Нужен исходный CZI с зарегистрированным manifest W.')
    item = preparation['source_item']
    channels = {row['semantic_target']:row['native_channel_index'] for row in item['channels']}
    require(preparation['scene_key']==item['scene_key']==scene_id and
            preparation['source_file_sha256']==scene['source_sha256'] and
            preparation['native_scene_index']==scene['selectors'].get('S',0) and
            channels==scene['channel_map'] and scene['shape_yx']==item['native_shape_zyx'][1:] and
            np.allclose(scene['spacing_xyz_um'][::-1],item['native_spacing_zyx_um'],rtol=0,atol=1e-10),
            'XY_ABC_RAW_BINDING', 'Native CZI не совпал с подготовкой CHECK.')
    core = item['provisional_core_source_z_0based']
    require(core,'XY_ABC_RAW_GRID','Нет приобретённого окна CHECK.')
    context_z = [z for z in item['observed_source_z_0based'] if core[0]-2<=z<=core[-1]+2]
    require(core and set(core)<=set(context_z), 'XY_ABC_RAW_GRID', 'Нет приобретённых слоёв окна CHECK.')
    # _raw and its CZI reader call check_cancel between acquired planes.
    class Boundary:
        def is_set(self):
            boundary()
            return False
    arrays, actual = _raw(snapshot,scene,None,context.get('native_root'),Boundary(),source_z=context_z)
    return arrays, {**actual,'id':scene_id}, core


def raw_image(data, actual, core, grid, *, target, project_id, W_sha256):
    from .geometry import area_resample
    from .training_plan import explicit_normalization
    z = actual['source_z']
    shape = tuple(grid['shape_zyx'][1:])
    raw = data[target]
    sx, sy, dz = actual['spacing_xyz_um']
    require(core==grid['source_z'] and len(core)==len(grid['core_indices']) and raw.shape[0]==len(z)
            and set(core)<=set(z) and np.allclose(
                [dz,sy*raw.shape[1]/shape[0],sx*raw.shape[2]/shape[1]],grid['spacing_zyx_um'],rtol=0,atol=1e-10),
            'XY_ABC_RAW_GRID', 'Физическая XY-площадка или Z расходятся с W CHECK.')
    resampled = area_resample(raw, shape)
    lo, hi = np.percentile(resampled.astype(np.float64),[1,99.8],method='linear')
    require(hi>lo,'XY_ABC_RAW_RANGE','Вырожденные границы RAW CHECK.')
    image = explicit_normalization(resampled[[z.index(k) for k in core]],float(lo),float(hi),clip=True)
    recipe = sealed(dict(schema=RAW,project_id=project_id,scene_id=actual['id'],target=target,
        raw_source_sha256=actual['source_sha256'],source_selectors=actual['selectors'],
        native_channel=actual['channel_map'][target],W_preparation_sha256=W_sha256,
        normalization=dict(policy='P01_P99_8_OBSERVED_CORE_PLUS_2',source_z=z,lower=float(lo),upper=float(hi)),
        grid=grid,model_input_sha256=I.image_hash(image),operator='ONE_PHYSICAL_AREA_RESAMPLE_THEN_EXPLICIT_NORMALIZATION'))
    return image, recipe


def _checked_rows(path, environment, project_id):
    report = W.read_report(path,strict=True)
    require(report['scope']=='CHECK' and report['environment_kind']==environment and report['project_id']==project_id,
            'XY_ABC_SCOPE','Нужен CHECK текущего проекта и среды.')
    rows = {}
    for row in report['rows']:
        key = row['scene_id'], row['target'], row['mode']
        require(key not in rows,'XY_ABC_SCOPE','В одном канале CHECK нужен единственный замороженный метод.')
        value = dict(state=row['state'],reason=row.get('reason'),method=row['method'],metrics=row.get('metrics'))
        if row.get('unit'):
            neutral = Path(path).parent / row['unit']
            neutral = neutral.parent/'input/input.json'
            neutral_input = I.read(neutral,False)
            require(neutral_input['role']=='CHECK' and row['input_sha256']==file_hash(neutral),
                    'XY_ABC_SOURCE','Чужая роль или XY-маска CHECK.')
            value['binding'] = dict(**neutral_input['provenance'],grid=row['grid'],
                profile_sha256=row['profile_sha256'],GT_identity=row.get('GT_identity'),
                support_sha256=neutral_input['files']['observation_support.ome.tif'],
                assembly_runtime_sha256=file_hash(neutral.parent.parent/'runtime.json'),
                unit_sha256=row['unit_sha256'],evaluation_sha256=row.get('evaluation_sha256'))
        rows[key] = value
    return rows


def publish(path, check, raw, work, *, project_id, targets, weights, environment='REAL'):
    """Only committed CHECK masks and original 3D-GT evaluation may enter."""
    path = Path(path)
    check = Path(check); raw = Path(raw); work = Path(work)
    check_rows = _checked_rows(check,environment,project_id)
    raw_rows = _checked_rows(raw,environment,project_id)
    scenes = sorted({s for s,_,_ in check_rows})
    require(len(scenes)==4 and set(check_rows)==set(product(scenes,targets,('BASE',ADAPTIVE)))
            and set(raw_rows)==set(product(scenes,targets,('BASE',))),
            'XY_ABC_SCOPE','Серия XY требует те же четыре CHECK, BASE и adaptive.')
    rows = []
    for scene,target in product(scenes,targets):
        a = raw_rows[scene,target,'BASE']
        p = work/'BASE'/scene/target/'raw-preparation.json'
        if a.get('binding'):
            recipe = verify_sealed(read(p),RAW)
            a = dict(a,raw_preparation=recipe)
        rows.append(dict(scene_id=scene,target=target,arms=dict(zip(ARMS,(
            a,check_rows[scene,target,'BASE'],check_rows[scene,target,ADAPTIVE]),strict=True))))
    value = sealed(dict(schema=SCHEMA,project_id=project_id,environment=environment,
        scene_ids=scenes,targets=list(targets),weights=weights,rows=rows,
        CHECK_used_to_select=False,scientific_qualification=False,
        source_reports=dict(W=file_hash(check),RAW=file_hash(raw))))
    validate(value)
    if path.exists():
        require(read(path)==value,'XY_ABC_CHANGED','Нужна отдельная редакция сравнения XY.')
    else:
        atomic_json(path,value)
    return value


def validate(value):
    verify_sealed(value,SCHEMA)
    targets=value['targets'];scenes=value['scene_ids']
    require(value['environment'] in ('REAL','SYNTHETIC') and value['CHECK_used_to_select'] is False
        and value['scientific_qualification'] is False and len(scenes)==len(set(scenes))==4
        and targets and tuple(targets)==tuple(t for t in TARGETS if t in targets)
        and set(value['weights'])==set(targets) and all(hex_digest(h) for h in value['weights'].values())
        and all(hex_digest(value['source_reports'].get(k)) for k in ('W','RAW')),
        'XY_ABC_SCOPE','Неполный или чужой CHECK XY контракт.')
    require([(r['scene_id'],r['target']) for r in value['rows']]==list(product(scenes,targets)),
        'XY_ABC_SCOPE','Состав CHECK сравнения изменён.')
    for row in value['rows']:
        require(set(row['arms'])==set(ARMS),'XY_ABC_SCOPE','Неполная тройка A/B/C.')
        for arm, cell in row['arms'].items():
            binding = cell.get('binding')
            if binding is None:
                require(cell['state']!='COMPLETE' and not cell.get('metrics'),
                        'XY_ABC_BINDING','Нельзя оценивать отсутствующую маску.')
                continue
            require(all(hex_digest(binding.get(key)) for key in ('weights_sha256','model_input_sha256',
                'preparation_sha256','inference_profile_sha256','profile_sha256','unit_sha256','support_sha256',
                'assembly_runtime_sha256'))
                and binding['mode']==(ADAPTIVE if arm==ARMS[2] else 'BASE')
                and binding['inference_profile_sha256']==identity(PROFILE)
                and binding['weights_sha256']==(value['weights'][row['target']] if arm==ARMS[2] else MODEL_SHA256),
                'XY_ABC_BINDING','Не совпала модель или профиль inference соответствующей ветви.')
            if cell['state']=='COMPLETE':
                require(hex_digest(binding.get('evaluation_sha256')) and binding.get('GT_identity') and cell['metrics'],
                        'XY_ABC_BINDING','Не закреплена оценка по объёмной GT.')
            if arm==ARMS[0]:
                from .xy_volume_project import RAW_SUPPORT
                require(value['environment']=='SYNTHETIC' or binding['support_origin']==RAW_SUPPORT,
                        'XY_ABC_BINDING','Ветвь A требует явно объявленный RAW-вход.')
                p=verify_sealed(cell.get('raw_preparation'),RAW)
                require(p['project_id']==value['project_id'] and p['scene_id']==row['scene_id']
                    and p['target']==row['target'] and hex_digest(p['raw_source_sha256'])
                    and p['id']==binding['preparation_sha256'] and p['grid']['source_z']==binding['grid']['source_z']
                    and p['model_input_sha256']==binding['model_input_sha256'],
                    'XY_ABC_BINDING','Не совпал закреплённый RAW-вход.')
    return value


def pair_reason(left, right):
    if left['state']!='COMPLETE' or right['state']!='COMPLETE':
        return left.get('reason') or right.get('reason') or 'XY_ABC_CHECK_NOT_EVALUATED'
    a,b = left['binding'],right['binding']
    for key in ('grid','GT_identity','profile_sha256','support_sha256','inference_profile_sha256','assembly_runtime_sha256'):
        if a[key]!=b[key]:
            return 'XY_ABC_DIFFERENT_'+key.upper()
    if a['model_runtime']!=b['model_runtime'] or a['model_runtime']['state']!='KNOWN':
        return 'XY_ABC_RUNTIME_UNMATCHED'
    raw = right.get('raw_preparation')
    if raw:
        if raw['W_preparation_sha256']!=a['preparation_sha256']:
            return 'XY_ABC_RAW_W_LINEAGE_CHANGED'
    elif any(a[k]!=b[k] for k in ('preparation_sha256','model_input_sha256')):
        return 'XY_ABC_W_CHANGED'
    return None


def complete_from_auto(auto_root, destination, *, native_root=None, base_checkpoint=None, seconds=7200):
    """An addressed RAW supplement for an existing, fully bound XY CHECK run."""
    import fcntl
    import time
    from . import xy_volume_auto as A, xy_volume_selection as S
    from .xy_volume_auto_check import prepare

    auto_root=Path(auto_root).resolve(strict=True);dest=Path(destination).resolve()
    require(not dest.is_relative_to(auto_root) and type(seconds) is int and 10<=seconds<=604800,
            'XY_ABC_SCOPE','Выберите отдельную папку дополнения и конечный лимит.')
    p=A.plan(auto_root);selected=auto_root/'frozen/selected-set.json';check=auto_root/'check/report.json'
    require(p['environment_kind']=='REAL' and p.get('source'),'XY_ABC_SCOPE','Нужен реальный автоматический цикл XY.')
    targets=p['targets'];weights={t:m['checkpoint_sha256'] for t,m in p['application']['models'].items()}
    existing=_checked_rows(check,'REAL',p['project_id'])
    require({mode for _,_,mode in existing}=={'BASE',ADAPTIVE},'XY_ABC_SCOPE','Нужен замороженный BASE/adaptive CHECK.')
    profiles=S.profiles(selected)
    methods={t:m for t,m in profiles}
    context=dict(p['source'])
    if native_root:context['native_root']=str(Path(native_root).resolve(strict=True))
    if base_checkpoint:context['base_checkpoint']=str(Path(base_checkpoint).resolve(strict=True))
    dest.mkdir(parents=True,exist_ok=True);raw=dest/'raw';work=dest/'inference'
    binding=dict(auto_plan_sha256=file_hash(auto_root/'auto-plan.json'),check_sha256=file_hash(check),
        selection_sha256=file_hash(selected),native_root=context.get('native_root'),base_checkpoint=context.get('base_checkpoint'))
    start=time.monotonic()
    def remaining():return int(seconds-(time.monotonic()-start))
    def boundary():
        if remaining()<=0:raise W.Held('PAUSED_LIMIT')
    with (dest/'owner.lock').open('a+b') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:require(False,'XY_ABC_RUNNING','Это дополнение уже выполняется.')
        path=dest/'binding.json'
        if path.is_file():require(read(path)==binding,'XY_ABC_CHANGED','Для другой редакции нужна новая папка.')
        else:atomic_json(path,binding)
        A._prepare(dest,'raw',lambda folder:prepare(p['xy_run'],folder,work,list(set(methods.values())),
            profiles,targets,methods,authority_bundle=p['authority_bundle'],
            boundary=boundary,maximum_seconds=remaining,raw_context=context))
        W.control(raw,'RUN')
        W.run(raw,python=p['python'],external_boundary=boundary)
        boundary()
        return publish(dest/'xy-check-abc.json',check,raw/'report.json',work,
            project_id=p['project_id'],targets=targets,weights=weights)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description='COMPASS · дополнение BASE RAW к принятому XY CHECK')
    parser.add_argument('--auto',required=True)
    parser.add_argument('--output',required=True)
    parser.add_argument('--native-root')
    parser.add_argument('--base-checkpoint')
    parser.add_argument('--seconds',type=int,default=7200)
    args=parser.parse_args()
    result=complete_from_auto(args.auto,args.output,native_root=args.native_root,
                             base_checkpoint=args.base_checkpoint,seconds=args.seconds)
    print(Path(args.output).resolve()/'xy-check-abc.json',result['id'])
