"""Versioned multi-n dose and ancestry-clean TRAIN validation. CHECK has no API."""
import copy
import math
from collections import defaultdict

import numpy as np

from .core import TARGETS, MODEL_SHA256
from .remote_contracts import digest, require
from .xy_protocol import RECIPE as XY_RECIPE
from . import experiment_manager as E

RECIPE = dict(schema='compass.experiment-learning-recipe/1', revision='1.0',
              status='OWNER_ACCEPTED_IMPLEMENTATION_NOT_SCIENTIFICALLY_QUALIFIED',
              root_base_sha256=MODEL_SHA256, fixed_epochs=100, maximum_epochs=100, checkpoint_epochs=10,
              epoch_definition='EQUAL_N_EXPOSURES_NOT_EQUAL_HISTORICAL_TOTAL',
              exposures_per_n=dict(XY=18, ORTHOGONAL=50), batch_size=1,
              optimizer=copy.deepcopy(XY_RECIPE['optimizer']), controller=copy.deepcopy(XY_RECIPE['controller']),
              source_balance='EQUAL_N_THEN_TRAIN_THEN_SECTION', CHECK_tuning=False,
              final_initialization='FRESH_FROM_DECLARED_PARENT_NEW_OPTIMIZER', validation='WHOLE_NEW_N_OR_TWO_UNSEEN_STACKS')

# A new workflow never reinterprets an existing frozen recipe or schedule.
MULTIPROJECT_RECIPE=copy.deepcopy(RECIPE)
MULTIPROJECT_RECIPE.update(schema='compass.experiment-learning-recipe/2',revision='2.0',
    sampler='EQUAL_N_CONTINUOUS_TRAIN_VISITS_V2',metric_policy='COMPASS_OBJECT_MATCHING_V2',
    checkpoint_retention='TWO_VERIFIED_FULL_STATES_PLUS_IMMUTABLE_EVENT_HISTORY')


def recipe_for(value):
    for recipe in (RECIPE,MULTIPROJECT_RECIPE):
        if value==recipe or value==digest(recipe):return copy.deepcopy(recipe)
    require(False,'LEARNING_RECIPE_CHANGED','Неизвестная редакция закреплённого рецепта.')


def seed(base, target, stage):
    require(type(base) is int and 0 <= base < 2**31 and target in TARGETS, 'LEARNING_SEED', 'Неверный seed/канал.')
    return int(digest(dict(seed=base, target=target, stage=stage))[:8], 16) % (2**31-1)


def dose(sources, route, *, recipe=RECIPE):
    recipe=recipe_for(recipe)
    require(route in recipe['exposures_per_n'] and sources and all(s['role']=='TRAIN' for s in sources),
            'CHECK_TRAINING_FORBIDDEN', 'Доза рассчитывается только для TRAIN.')
    groups=defaultdict(set)
    for s in sources:groups[s['biological_unit_id']].add(s['id'])
    quota=recipe['exposures_per_n'][route]
    result=dict(updates_per_epoch=quota*len(groups), biological_units=len(groups), exposures_per_n=quota,
                source_exposures_per_epoch={k:quota/len(ids) for k,ids in sorted(groups.items())},
                unique_TRAIN=len({s['native_identity'] for s in sources}), historical_exposure_equalized=False)
    if recipe==MULTIPROJECT_RECIPE:
        result.update(source_shares={s['id']:1/(len(groups)*len(groups[s['biological_unit_id']])) for s in sources},
                      sampler=recipe['sampler'],fixed100_updates=100*quota*len(groups))
    return result


def folds(sources, known, *, base_seed=42):
    require(sources and all(s['role']=='TRAIN' for s in sources), 'CHECK_TRAINING_FORBIDDEN', 'Нужны TRAIN.')
    require(known['history_known'], 'WAIT_TRAIN_VALIDATION', 'История исходных весов неполная; выберите BASE или фиксированную дозу.')
    sources=sorted(sources,key=lambda s:s['id'])
    clean=[s for s in sources if s['native_identity'] not in known['source_identities']]
    by_n=defaultdict(list)
    for s in clean:by_n[s['biological_unit_id']].append(s)
    unseen_n={n:rows for n,rows in by_n.items() if n not in known['biological_units']}
    if len(unseen_n)>=2:
        order=sorted(unseen_n,key=lambda n:digest(dict(seed=base_seed,biological_unit=n)))
        validation=[sum((unseen_n[n] for n in order[i::2]),[]) for i in (0,1)]
        scope='HELD_OUT_BIOLOGICAL_N'
    else:
        eligible=sorted((n,rows) for n,rows in by_n.items() if len(rows)>=2)
        require(eligible, 'WAIT_TRAIN_VALIDATION', 'Нужны два не виденных предшественником TRAIN или несколько новых n. CHECK использовать нельзя.')
        _, rows=eligible[0];rows=sorted(rows,key=lambda s:s['id'])
        validation=[rows[::2],rows[1::2]];scope='WITHIN_ONE_N_HELD_OUT_WHOLE_STACK'
    result=[]
    for i, val in enumerate(validation):
        ids={s['native_identity'] for s in val}
        fit=[s for s in sources if s['native_identity'] not in ids]
        require(fit and val and not ids.intersection(known['source_identities']), 'WAIT_TRAIN_VALIDATION', 'Не удалось получить чистый TRAIN fold.')
        if scope=='HELD_OUT_BIOLOGICAL_N':
            held={s['biological_unit_id'] for s in val}
            fit=[s for s in fit if s['biological_unit_id'] not in held]
        result.append(dict(id='FOLD_'+str(i+1),fit=[s['id'] for s in fit],validation=[s['id'] for s in val],scope=scope))
    require(all(r['fit'] and r['validation'] for r in result),'WAIT_TRAIN_VALIDATION','Пустая TRAIN сторона.')
    return result


def common_ancestry(value, model_ids):
    rows=[E.exposures(value,m) for m in model_ids]
    return dict(source_identities=sorted({s for row in rows for s in row['source_identities']}),
                biological_units=sorted({s for row in rows for s in row['biological_units']}),
                history_known=all(row['history_known'] for row in rows))


def sample(rows, source_ids, route, base_seed, update, *, recipe=RECIPE):
    """Exact equal-n quota, balanced TRAIN visits; independent deterministic crop RNG."""
    selected=[r for r in rows if r['source'] in source_ids]
    require(selected and {r['source'] for r in selected}==set(source_ids), 'LEARNING_DATASET_SCOPE', 'Нет выбранных TRAIN sections.')
    require(type(update) is int and update>=0,'LEARNING_UPDATE','Неверный счётчик.')
    groups=defaultdict(lambda:defaultdict(list))
    for r in selected:groups[r['biological_unit_id']][r['source']].append(r)
    recipe=recipe_for(recipe);quota=recipe['exposures_per_n'][route];names=sorted(groups);count=quota*len(names)
    epoch,offset=divmod(update,count)
    rng=np.random.default_rng(int(digest(dict(seed=base_seed,epoch=epoch,stream='N_SCHEDULE'))[:16],16))
    schedule=[(name,i) for i in range(quota) for name in names]
    name,visit=schedule[int(rng.permutation(count)[offset])]
    srcs=sorted(groups[name])
    absolute=visit+epoch*quota if recipe==MULTIPROJECT_RECIPE else visit+epoch
    src=srcs[absolute%len(srcs)];idx=(visit+epoch*quota)//len(srcs) if recipe==MULTIPROJECT_RECIPE else visit//len(srcs)
    sections=sorted(groups[name][src],key=lambda r:r['id'])
    choice=np.random.default_rng(int(digest(dict(seed=base_seed,epoch=epoch,source=src,stream='SECTION'))[:16],16))
    row=sections[int(choice.permutation(len(sections))[idx%len(sections)])]
    crop=np.random.default_rng(int(digest(dict(seed=base_seed,update=update,stream='CROP_D4'))[:16],16))
    return row,crop


def learning_rate(update, updates_per_epoch, changes=(), *, recipe=RECIPE):
    require(update>=0 and updates_per_epoch>0,'LEARNING_DOSE','Неверная доза.')
    cfg=recipe_for(recipe)['optimizer'];warm=cfg['warmup_epochs']*updates_per_epoch
    rate=cfg['warmup_start_lr']+(cfg['peak_lr']-cfg['warmup_start_lr'])*min(update/max(1,warm-1),1.)
    for change in changes:
        if update>=change['after_epoch']*updates_per_epoch:rate=change['lr']
    return rate


def aggregate(metrics, sources):
    require(set(metrics)=={s['id'] for s in sources},'LEARNING_VALIDATION_INCOMPLETE','Неполный набор TRAIN оценок.')
    by_n=defaultdict(list)
    for source in sources:
        row=metrics[source['id']]
        require(all(type(row.get(k)) in (int,float) and math.isfinite(row[k]) for k in ('AP50','AP75')),
                'LEARNING_VALIDATION_INCOMPLETE','Отсутствующая оценка не является нулём или plateau.')
        by_n[source['biological_unit_id']].append(row)
    return {k:sum(sum(r[k] for r in rows)/len(rows) for rows in by_n.values())/len(by_n) for k in ('AP50','AP75')}


def choose(selections,initializations):
    eligible=[(int(i),r) for i,r in selections.items() if r['selected_epochs'] is not None]
    if not eligible:return None
    maximum=max(r['score'] for _,r in eligible if r['score'] is not None) if any(r['score'] is not None for _,r in eligible) else None
    tied=[(i,r) for i,r in eligible if maximum is None or r['score'] is not None and abs(r['score']-maximum)<=1e-8]
    index,selected=min(tied,key=lambda x:(initializations[x[0]]['model_id'] is not None,initializations[x[0]]['model_id'] or ''))
    return dict(selected,selected_candidate=index,candidates=selections,reason='MAX_EQUAL_N_TRAIN_AP50_STABLE_BASE_THEN_MODEL_ID_TIE',CHECK_used=False)


class Controller:
    def __init__(self, baseline, *, fixed=False,recipe=RECIPE):
        require(all(type(baseline.get(k)) in (float,int) and math.isfinite(baseline[k]) for k in ('AP50','AP75')),
                'LEARNING_VALIDATION_INCOMPLETE','Нет исходной TRAIN оценки.')
        self.recipe=recipe_for(recipe)
        self.baseline=baseline;self.fixed=fixed;self.events=[];self.changes=[];self.state='RUNNING';self.best=-math.inf;self.anchor=-math.inf;self.flat=0;self.bad=0

    def observe(self, epoch, metrics, individual, baseline_individual):
        cfg=self.recipe['controller']
        require(self.state=='RUNNING' and epoch==(self.events[-1]['epoch']+10 if self.events else 10)
                and epoch<=100 and set(individual)==set(baseline_individual), 'LEARNING_CONTROLLER_ORDER','Нарушен порядок внутренней проверки.')
        if self.recipe==MULTIPROJECT_RECIPE:
            require(individual and all(type(r.get(k)) in (int,float) and math.isfinite(r[k])
                    for r in [metrics,*individual.values(),*baseline_individual.values()] for k in ('AP50','AP75')),
                    'LEARNING_VALIDATION_INCOMPLETE','Неполная TRAIN-проверка не является plateau или нулём.')
        admissible=all(individual[s]['AP75']>=baseline_individual[s]['AP75']-cfg['max_regression']-1e-12
                       and individual[s]['AP50']>=baseline_individual[s]['AP50']-cfg['max_regression']-1e-12 for s in individual)
        score=metrics['AP50'];improved=admissible and score>self.anchor+cfg['min_improvement']-1e-12
        if improved:self.anchor=score;self.flat=0
        else:self.flat+=1
        self.best=max(self.best,score) if admissible else self.best
        self.bad=self.bad+1 if self.best!=-math.inf and score<self.best-cfg['deterioration'] else 0
        event=dict(epoch=epoch,score=score,AP75=metrics['AP75'],admissible=admissible,individual=copy.deepcopy(individual))
        self.events.append(event)
        if epoch==100:self.state='MAXIMUM_EPOCHS'
        elif not self.fixed and self.bad>=cfg['deterioration_checks']:self.state='DETERIORATION'
        elif not self.fixed and self.flat>=cfg['plateau_checks']:
            if len(self.changes)<cfg['max_reductions']:
                previous=self.changes[-1]['lr'] if self.changes else self.recipe['optimizer']['peak_lr']
                self.changes.append(dict(after_epoch=epoch,lr=max(cfg['min_lr'],previous*cfg['reduction_factor'])));self.flat=0
            else:self.state='PLATEAU'
        return event

    def selection(self):
        require(self.state!='RUNNING','LEARNING_SELECTION_RUNNING','TRAIN-подбор ещё не завершён.')
        cfg=self.recipe['controller']
        if self.fixed:
            selected=self.events[-1] if self.events[-1]['admissible'] else None
        else:
            allowed=[r for r in self.events if r['admissible'] and r['score']>=self.best-cfg['tolerance']-1e-12
                     and r['score']>=self.baseline['AP50']+cfg['minimum_gain']-1e-12]
            selected=min(allowed,key=lambda r:r['epoch']) if allowed else None
        return dict(state='SELECTED_TRAINING_POLICY' if selected else 'NO_INNER_GAIN',selected_epochs=selected['epoch'] if selected else None,
                    score=selected['score'] if selected else None,LR_changes=[r for r in self.changes if selected and r['after_epoch']<selected['epoch']],
                    stop_reason=self.state,CHECK_used=False,convergence_claim=False)

    def export(self):
        value=dict(baseline=self.baseline,fixed=self.fixed,events=self.events,changes=self.changes,state=self.state)
        if self.recipe==MULTIPROJECT_RECIPE:value['recipe_sha256']=digest(self.recipe)
        return value

    @classmethod
    def restore(cls, state, baseline_individual, *, recipe=RECIPE):
        obj=cls(state['baseline'],fixed=state['fixed'],recipe=recipe)
        for event in state['events']:
            result=obj.observe(event['epoch'],dict(AP50=event['score'],AP75=event['AP75']),event['individual'],baseline_individual)
            require(result==event,'LEARNING_CONTROLLER_CHANGED','Не воспроизводится журнал TRAIN.')
        require(obj.export()==state,'LEARNING_CONTROLLER_CHANGED','Изменён TRAIN controller.')
        return obj
