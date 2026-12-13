"""Frozen training plans and TRAIN-only O06 evidence; never resolves science policy."""
from __future__ import annotations

import copy
from pathlib import Path
import numpy as np

from .core import RouteError, TARGETS, MODEL_SHA256, atomic_json, file_hash, identity, read_specification, check_cancel
from .datasets import inside, train_role, training_coverage, load_reference, HUMAN_CLASS, sample_source_digest, sample_core
from .project import now
from .training_math import parameters, protocol


def scientific_questions():
    doc = read_specification('registers/decisions_and_open_questions.json')
    return {q['id']: q for q in doc['open_questions'] if q['id'] in ['O06', 'O07', 'O15']}


def train_sources(project):
    sample = project.get('sample', 'current') or {}
    if not sample.get('frozen') or sample.get('stale'):
        raise RouteError('FROZEN_SAMPLE_REQUIRED', 'Сначала зафиксируйте два TRAIN и четыре CHECK.')
    members = copy.deepcopy(sample.get('selected', []))
    selected = [m for m in members if train_role(m['role'])]
    if any(sample_source_digest(m) is None for m in selected):
        raise RouteError("TRAIN_SOURCE_SHA_INVALID", "Проверьте SHA-256 исходного CZI для TRAIN и привязку выборки.")
    train_hashes = {m['source_sha256'].lower() for m in selected}
    if len(selected) != 2 or len(train_hashes) != 2:
        raise RouteError('TWO_TRAIN_SOURCES_REQUIRED', 'Нужны ровно два разных frozen TRAIN источника.')
    # A missing CHECK digest is not evidence that the two sets are disjoint.
    others = [m for m in members if not train_role(m['role'])]
    if any(sample_source_digest(m) is None for m in others):
        raise RouteError('CHECK_SOURCE_SHA_INVALID', 'Проверьте SHA-256 исходного CZI для CHECK, чтобы подтвердить разделение TRAIN и CHECK.')
    if train_hashes.intersection(m['source_sha256'].lower() for m in others):
        raise RouteError('CHECK_TRAINING_FORBIDDEN', 'Один источник не может одновременно входить в TRAIN и CHECK.')
    if not sample.get('freeze_id') or any(sample_core(m) is None for m in selected):
        raise RouteError('SAMPLE_METADATA_INCOMPLETE', 'Проверьте редакцию выборки и границы Z для TRAIN.')
    # Metadata firewall precedes all artifact paths, reads and worker requests.
    result = []
    for member in selected:
        scene = project.get('scene', member['scene_key']) or {}
        prepared = project.get('prepared', member['scene_key'])
        row = dict(member, name=scene.get('file_name', member['scene_key'])+' · '+scene.get('name',''),
                   native_source_z=scene.get('source_z'), prepared=copy.deepcopy(prepared))
        if prepared and prepared.get('manifest', {}).get('source_sha256') != member['source_sha256']:
            raise RouteError('TRAIN_SOURCE_CHANGED', 'Подготовка не соответствует frozen TRAIN источнику.')
        result.append(row)
    return sample, result


def create_plan(project, target, seed=42, microbatch=1, threads=1, wall_seconds=3600):
    if target not in TARGETS or not (type(seed) is int and 0 <= seed <= 2**31-1):
        raise RouteError('TRAIN_PLAN_ARGUMENT', 'Выберите целевой канал и целочисленный seed.')
    if microbatch not in (1, 2, 3) or threads not in (1, 2, 3, 4) or not 60 <= wall_seconds <= 21600:
        raise RouteError('TRAIN_RESOURCE_PLAN', 'Нужны явные ограниченные microbatch, CPU threads и время.')
    sample, sources = train_sources(project)
    questions = scientific_questions(); blockers = []
    if not questions['O06'].get('resolved'):
        blockers.append({'code': 'BLOCKED_NORMALIZATION_PROFILE', 'message': 'O06: полный продуктовый профиль ещё не зафиксирован. В этой ветке core + observed halo 2 приняты владельцем; clipping для реального дообучения остаётся отдельным решением.'})
    # A qualified full acquired-3D validation path is a technical prerequisite,
    # never replaced by training loss, a 2D preview or scalar fixture.
    blockers.append({'code': 'FULL_3D_VALIDATOR_NOT_QUALIFIED', 'message': 'Нужен закреплённый full-3D route/profile для обеих TRAIN проверок (T34/O15).'})
    from .datasets import reference_status
    refs = [r for r in project.list('reference') if train_role(r.get('lineage',{}).get('role'))
            and reference_status(project,r)['usable']]
    tasks = {t['id']: t for t in project.list('annotation_task')}
    source_rows = []
    for member in sources:
        candidates = [r for r in refs if r.get('lineage', {}).get('scene_key') == member['scene_key']
                      and r.get('lineage', {}).get('target') == target and train_role(r.get('lineage', {}).get('role'))
                      and not tasks.get(r.get('task_id'), {'stale': True}).get('stale', False)]
        candidates.sort(key=lambda r: (r.get('at',''), r['id']))
        ref = candidates[-1] if candidates else None
        engineering = project.meta('validation_scope') == 'ENGINEERING_GUI_TEST' or (ref and ref.get('validation_scope') == 'ENGINEERING_GUI_TEST')
        human = ref is not None and ref.get('reference_class') == HUMAN_CLASS and not engineering
        code = 'MISSING_HUMAN_TRAIN_REFERENCE' if not ref else 'ENGINEERING_REFERENCE_NOT_HUMAN_GT' if not human else 'FROZEN_HUMAN_REFERENCE'
        if not human:
            blockers.append({'code': code, 'source': member['scene_key'], 'message': 'Нужна законченная человеческая 3D GT этого TRAIN/канала.'})
        prepared = member['prepared']; pm = (prepared or {}).get('manifest', {})
        preparation_ready = bool(prepared and not prepared.get('stale') and pm.get('method') == 'P05/3.0' and pm.get('channels'))
        if not preparation_ready:
            blockers.append({'code': 'PREPARATION_LINEAGE_INCOMPLETE', 'source': member['scene_key'],
                             'message': 'Аннотационный импорт не устанавливает полный P05/3.0 training-compatible W профиль.'})
        source_rows.append({'source': member['scene_key'], 'source_sha256': member['source_sha256'], 'name': member['name'],
                            'role': member['role'], 'core_source_z': member['core_source_z'],
                            'reference_id': ref['id'] if ref else None, 'reference_state': code,
                            'working_sha256': prepared['artifact']['sha256'] if prepared else None,
                            'preparation_manifest_hash': identity(pm) if pm else None,
                            'preparation_ready_technical': preparation_ready})
    inputs = {'target': target, 'sample_freeze_id': sample['freeze_id'], 'sources': source_rows,
              'seed': seed, 'final_seed': seed+1, 'resources': {'microbatch': microbatch, 'threads': threads, 'loader_workers': 0, 'wall_seconds': wall_seconds},
              'parameters': parameters(), 'P08_semantic_sha256': identity(protocol()), 'questions_hash': identity(questions),
              'model_sha256': MODEL_SHA256, 'model': 'cpsam_v2', 'device': 'cpu', 'dtype': 'float32',
              'normalization_policy': None, 'validation_profile': None,
              'folds': [{'id':'A_to_B','gradient_sources':[source_rows[0]['source']], 'validation_source':source_rows[1]['source']},
                        {'id':'B_to_A','gradient_sources':[source_rows[1]['source']], 'validation_source':source_rows[0]['source']}],
              'effective_batch_inner': 3, 'effective_batch_final': 6,
              'M': None, 'K': None, 'M_state':'REQUIRES_BOTH_VALIDATED_TILE_POOLS', 'K_state':'REQUIRES_MEASURED_FULL_3D_COST',
              'scope':'LOCAL_PER_TARGET_ONLY_NO_POOLED_PRODUCT_TRAINING'}
    return {'schema':'czi-route.training-plan/1','id':identity(inputs),'at':now(),'inputs':inputs,'blockers':blockers,
            'state':'BLOCKED' if blockers else 'READY_FOR_PREFLIGHT', 'human_GT_complete':sum(s['reference_state']=='FROZEN_HUMAN_REFERENCE' for s in source_rows),
            'human_GT_expected':2,'engineering_only':True if project.meta('validation_scope')=='ENGINEERING_GUI_TEST' else False,
            'scientific_qualification':'NOT_ESTABLISHED','CHECK_array_access':'FORBIDDEN'}


def save_plan(project, plan):
    path = project.directory/'training'/'plans'/(plan['id']+'.json')
    if not path.exists():
        atomic_json(path, plan)
    else:
        import json
        old=json.loads(path.read_text())
        if old['inputs'] != plan['inputs'] or old['id'] != plan['id']:
            raise RouteError('TRAIN_PLAN_CHANGED', 'Повреждён неизменяемый план.')
        plan=old
    project.put('training_plan',plan['id'],dict(plan,path=str(path.relative_to(project.directory))))
    return plan


def validate_product_start(project, plan):
    # Rebuild every metadata gate before opening masks, W or model weights.
    p=plan['inputs'];fresh=create_plan(project,p['target'],p['seed'],p['resources']['microbatch'],p['resources']['threads'],p['resources']['wall_seconds'])
    if fresh['id'] != plan['id']:
        raise RouteError('TRAIN_PLAN_STALE', 'Входы плана изменились; создайте новую версию.')
    if fresh['blockers']:
        raise RouteError(fresh['blockers'][0]['code'],
                         'Дообучение пока не готово. '+fresh['blockers'][0]['message']+
                         ' Все недостающие входы перечислены на странице «План и готовность».',blockers=fresh['blockers'])
    return fresh


def normalization_request(project, use_context=False):
    sample, sources=train_sources(project)
    selection=project.get('training_context_selection',sample['freeze_id'])
    for row in sources:
        prepared=row['prepared']
        row['working_set']='CURRENT_ANNOTATION_WORKING'
        if use_context:
            import json
            candidates=[r for r in project.list('training_context') if r.get('scene_key')==row['scene_key']
                        and r.get('sample_freeze_id')==sample['freeze_id']
                        and r.get('source_sha256')==row['source_sha256']
                        and r.get('manifest',{}).get('core_source_z')==row['core_source_z']]
            if selection:
                candidates=[r for r in candidates if r['id'] in selection['context_ids']]
            if not candidates:
                raise RouteError('TRAIN_CONTEXT_REQUIRED','Сначала подготовьте отдельный P05-контекст обоих TRAIN.')
            if len(candidates)!=1:
                raise RouteError('TRAIN_CONTEXT_AMBIGUOUS','Есть несколько W-контекстов. Нажмите «Подготовить W-контекст», чтобы явно закрепить текущую пару; история сохранится.')
            context=candidates[0];folder=inside(project.directory,context['path'])
            saved=json.loads((folder/'manifest.json').read_text())
            if any(saved.get(k)!=context.get(k) for k in saved):
                raise RouteError('TRAIN_CONTEXT_CHANGED','Изменился манифест отдельного W-контекста.')
            artifact_path=inside(folder,context['artifact']['path'])
            prepared={'manifest':context['manifest'],'artifact':dict(context['artifact'],
                         path=str(artifact_path.relative_to(project.directory)))}
            row['working_set']='INDEPENDENT_P05_CONTEXT_NOT_GT_WORKING'
        if not prepared or prepared.get('stale'):
            raise RouteError('PREPARED_TRAIN_MISSING','Для пилота нужна текущая W обоих TRAIN.',source=row['scene_key'])
        path=inside(project.directory,prepared['artifact']['path'])
        row['artifact_path']=str(path)
        # Only image provenance is transferred, not annotation/prelabel arrays.
        row['prepared']={'manifest':prepared['manifest'],'artifact':{'sha256':prepared['artifact']['sha256']}}
    return {'sample_freeze_id':sample['freeze_id'],'sources':sources,'targets':list(TARGETS),'P08_hash':identity(protocol()),
            'O06':scientific_questions()['O06'],'scope':'TRAIN_ONLY_IMAGE_PILOT_NOT_MODEL_PROFILE'}


def normalization_pilot(request, directory, cancel=None, progress=None):
    sources=request['sources']
    if len(sources)!=2 or any(not train_role(s.get('role')) for s in sources):
        raise RouteError('CHECK_TRAINING_FORBIDDEN','O06 пилот читает только два TRAIN источника.')
    if len({s['source_sha256'] for s in sources})!=2:
        raise RouteError('TWO_TRAIN_SOURCES_REQUIRED','Источники пилота должны различаться по содержимому.')
    targets=request.get('targets',list(TARGETS))
    if not targets or len(set(targets))!=len(targets) or not set(targets)<=set(TARGETS):
        raise RouteError('TRAINING_TARGET','Нужен явный непустой набор целевых каналов.')
    rows=[]
    for si,source in enumerate(sources):
        check_cancel(cancel);path=Path(source['artifact_path']);prepared=source['prepared'];pm=prepared['manifest']
        if file_hash(path,cancel)!=prepared['artifact']['sha256']:
            raise RouteError('TRAIN_WORKING_CHANGED','Изменилась W пилота.')
        acquired=pm['source_z'];core=source['core_source_z'];native=source.get('native_source_z') or acquired
        if not core or core!=list(range(core[0],core[-1]+1)) or not set(core)<=set(acquired):
            raise RouteError('TRAIN_CORE_MAP','Нужен непрерывный core внутри prepared W.')
        context=[z for z in native if core[0]-2<=z<=core[-1]+2]
        domains={'CORE_ONLY':core,'CORE_PLUS_OBSERVED_HALO_2':context,'PREPARED_FULL_STACK':acquired,'FULL_OBSERVED_STACK':native}
        # NPZ is lazy: read W keys only. Never load V, prelabels or GT/support.
        with np.load(path,allow_pickle=False) as arrays:
            for target in targets:
                check_cancel(cancel)
                if 'W_'+target not in arrays.files:
                    raise RouteError('TRAIN_WORKING_CHANNEL_MISSING','Нет рабочей W целевого канала.',target=target)
                W=arrays['W_'+target]
                if W.ndim!=3 or len(W)!=len(acquired) or W.dtype.kind!='f' or not np.isfinite(W).all():
                    raise RouteError('TRAIN_WORKING_GRID','Нужна конечная рабочая W с явным source-Z.')
                for domain,indices in domains.items():
                    row={'source':source['scene_key'],'name':source['name'],'role':source['role'],'target':target,'domain':domain,
                         'working_set':source.get('working_set','CURRENT_ANNOTATION_WORKING'),
                         'requested_source_z':indices,'available_source_z':acquired,'working_sha256':prepared['artifact']['sha256'],
                         'preparation_hash':identity(pm),'preparation_method':pm.get('method','EXTERNAL_ANNOTATION_INPUT'),
                         'support_basis':'DECLARED_FULL_FOV_IMAGE_SUPPORT_NOT_GT_MASK', 'quantile_method':'linear_float64_P1_P99.8_PROPOSED_ENGINEERING_ESTIMATOR'}
                    if not set(indices)<=set(acquired):
                        row.update(state='MISSING_WORKING_CONTEXT',P1=None,P99_8=None,pixels=None,
                                   missing_source_z=sorted(set(indices)-set(acquired)))
                    else:
                        values=W[[acquired.index(z) for z in indices]].astype(np.float64).ravel()
                        lo,hi=np.percentile(values,[1,99.8],method='linear')
                        row.update(state='DESCRIPTIVE_ONLY_NOT_ACCEPTED' if hi>lo else 'NOT_SCORABLE',P1=float(lo),P99_8=float(hi),pixels=int(values.size),
                                   min=float(values.min()),max=float(values.max()),fraction_below_P1=float(np.mean(values<lo)),fraction_above_P99_8=float(np.mean(values>hi)),
                                   same_domain_as_core=indices==core,clipping_policy='UNRESOLVED_NOT_APPLIED',model_input_written=False)
                    rows.append(row)
                if progress:progress(si*len(targets)+targets.index(target)+1,2*len(targets),'O06: описательные P1/P99.8 только по W TRAIN')
        if file_hash(path,cancel)!=prepared['artifact']['sha256']:
            raise RouteError('TRAIN_WORKING_CHANGED','Вход изменился во время пилота.')
    inputs={'request':request,'code_sha256':file_hash(Path(__file__)),'estimator':'NUMPY_PERCENTILE_LINEAR_FLOAT64','quantiles':[1,99.8]}
    result={'schema':'czi-route.normalization-pilot/1','id':identity(inputs),'at':now(),'inputs':inputs,'rows':rows,
            'O06_resolved':False,'state':'DESCRIPTIVE_TRAIN_ONLY_PILOT','model_profile_accepted':False,'GT_array_access':False,'CHECK_array_access':'FORBIDDEN',
            'old_working_arrays_unchanged':True,'scientific_qualification':'NOT_ESTABLISHED','normalization_applied_to_training':False}
    root=Path(directory)/'training'/'normalization_pilots';path=root/(result['id']+'.json')
    if path.exists():
        import json
        existing=json.loads(path.read_text())
        if existing['inputs']!=inputs:raise RouteError('NORMALIZATION_PILOT_CHANGED','Изменился ранее сохранённый пилот.')
        return dict(existing,path=str(path.relative_to(directory)),cache_reused=True)
    atomic_json(path,result)
    return dict(result,path=str(path.relative_to(directory)),cache_reused=False)


def explicit_normalization(working, low, high, *, clip):
    """Prototype numerical operator; caller must supply an accepted external support policy."""
    if type(clip) is not bool or not np.isfinite([low,high]).all() or high<=low:
        raise RouteError('BLOCKED_NORMALIZATION_PROFILE','Нужны явные границы, политика clipping и ненулевой диапазон.')
    if working.dtype.kind!='f' or not np.isfinite(working).all():
        raise RouteError('TRAIN_WORKING_GRID','Нормализация принимает конечную рабочую W.')
    normalized=(working.astype(np.float64)-low)/(high-low)
    if clip:normalized=np.clip(normalized,0,1)
    return normalized.astype(np.float32)


def training_report(project, target):
    """Human-readable report and machine state, without inventing AP/model completion."""
    import html,json
    plan=create_plan(project,target)
    pilots=project.list('normalization_pilot');capabilities=project.list('training_capability')
    runs=[]
    for row in project.list('training_run'):
        directory=inside(project.directory,row['path'])
        try:
            state=json.loads((directory/'run.json').read_text());state['path']=row['path'];runs.append(state)
        except (OSError,ValueError):runs.append(dict(row,state='RECOVERY_BLOCKED'))
    payload={'schema':'czi-route.training-report/1','at':now(),'plan':plan,'normalization_pilots':pilots,
             'capabilities':capabilities,'image_only_contexts':project.list('training_context'),
             'runs':runs,'real_fine_tuning':'NOT_RUN','final_model_C':None,
             'human_GT_created_by_this_increment':False,'scientific_qualification':'NOT_ESTABLISHED'}
    report_id=identity(payload);folder=project.directory/'training'/'reports'/report_id
    atomic_json(folder/'report.json',payload)
    table=''.join('<tr><td>'+html.escape(b['code'])+'</td><td>'+html.escape(b['message'])+'</td></tr>' for b in plan['blockers'])
    rtable=''.join('<tr><td>'+html.escape(r['run_id'])+'</td><td>'+html.escape(r['state'])+'</td><td>'+html.escape(str(r.get('updates',{})))+'</td></tr>' for r in runs)
    content='<!doctype html><html lang="ru"><meta charset="utf-8"><title>Дообучение — состояние</title><style>body{font:16px sans-serif;max-width:1100px;margin:2em auto;color:#233}td,th{padding:10px;border:1px solid #ccd}table{border-collapse:collapse}code{word-break:break-all}</style><h1>Дообучение: '+html.escape(target)+'</h1><p>Реальное дообучение: НЕ ВЫПОЛНЕНО. Модель C не создана. Фантомы — отдельная проверка исполнителя.</p><h2>План и недостающие входы</h2><p>Человеческая GT: '+str(plan['human_GT_complete'])+'/2.</p><table>'+table+'</table><h2>Технические запуски на фантомах</h2><table>'+rtable+'</table><h2>O06</h2><p>В этой ветке приняты core + observed halo 2; полный продуктовый профиль, включая clipping, ещё не зафиксирован. Пилот описывает только TRAIN и не принимает профиль автоматически.</p><p>Полное состояние и ссылки: <a href="report.json">report.json</a>.</p></html>'
    from .core import atomic_bytes
    atomic_bytes(folder/'report.html',content.encode())
    return {'id':report_id,'path':str(folder.relative_to(project.directory)),'html':content,'payload':payload}


def cumulative_study(*args, **kwargs):
    """Freeze a separate TRAIN-only, update-matched research schedule."""
    from .learning_cumulative import freeze
    return freeze(*args, **kwargs)
