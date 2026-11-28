"""Separate XY-only contracts. The 25/50-section 3D protocols stay strict."""
import copy, math
import numpy as np
from .core import TARGETS, MODEL_SHA256
from .remote_contracts import digest, require

FIXED='FINETUNE_XY_FIXED_100'
ADAPTIVE='FINETUNE_XY_ADAPTIVE'
CHECK='CHECK_XY_2D'
OPERATIONS=(FIXED,ADAPTIVE,CHECK)
from .remote_contracts import read_json
from pathlib import Path
from .core import file_hash
_RECIPE_ROOT=Path(__file__).parent/'spec/revisions/2026-11-04'
_RECIPE_PINS={'0.1':'8e06d54ceaed77296c0a7597e1a6479ad2d438136966e62ac0c4e6cf58b9e799','0.2':'380f2c028049d1d1790903b95c60415dd2c6e734b9e83a7eba17bfdda393dad9'}
RECIPES={}
for _version,_pin in _RECIPE_PINS.items():
    _path=_RECIPE_ROOT/('XY_RECIPE_'+_version.replace('.','_')+'.json')
    require(file_hash(_path)==_pin,'XY_RECIPE_CHANGED','Изменился закреплённый XY рецепт.')
    RECIPES[_version]=read_json(_path)
LEGACY_RECIPE=RECIPES['0.1'];RECIPE=RECIPES['0.2'];PROFILE=RECIPE['profile']

def recipe_for(sha):
    recipe=next((r for r in RECIPES.values() if digest(r)==sha),None)
    require(recipe is not None,'XY_RECIPE_CHANGED','Неизвестный закреплённый XY рецепт.');return recipe

def stream_seed(seed,target,fold,recipe=RECIPE):
    require(target in TARGETS and fold in ('BASE','A_to_B','B_to_A','FINAL'),'XY_SEED_SCOPE','Неизвестный target/fold RNG.')
    if recipe['revision']=='0.1':return seed+{'A_to_B':101,'B_to_A':202,'FINAL':303,'BASE':0}[fold]
    return int(digest(dict(policy=recipe['seed_policy'],seed=seed,target=target,fold=fold))[:16],16)%(2**63-1)

def targets(value):
    require(isinstance(value,(list,tuple)) and value and len(set(value))==len(value)
            and set(value)<=set(TARGETS),'XY_TARGETS','Выберите хотя бы один уникальный канал.')
    return [t for t in TARGETS if t in value]

def learning_rate(update,n,changes=()):
    c=RECIPE['optimizer'];require(n in (9,18) and type(update) is int and update>=0,'XY_EXPOSURE','Неверная ось XY эпох.')
    lr=c['warmup_start_lr']+(c['peak_lr']-c['warmup_start_lr'])*min(1.,update/(10*n-1))
    for change in changes:
        if update>=change['after_epoch']*n:lr=change['lr']
    return lr

def sample(rows,sources,seed,update):
    require(len(sources) in (1,2) and len(set(sources))==len(sources),'XY_GROUPS','Нужны один fold TRAIN или оба final TRAIN.')
    rows=[r for r in rows if r['source'] in sources];n=9*len(sources)
    require(len(rows)==n and len({r['id'] for r in rows})==n and
        all(sum(r['source']==s and r['orientation']=='YX' for r in rows)==9 for s in sources),
        'XY_EXPOSURE','Нужны ровно9 приобретённых XY на каждый TRAIN, без ZX/YZ.')
    require(type(update) is int and 0<=update<100*n,'XY_EXPOSURE','Update вне XY-дозы.')
    epoch,offset=divmod(update,n)
    rng=np.random.default_rng(int(digest(dict(seed=seed,epoch=epoch,sources=sources))[:16],16))
    crop=np.random.default_rng(int(digest(dict(seed=seed,update=update,sources=sources,kind='XY_CROP_D4'))[:16],16))
    return rows[int(rng.permutation(n)[offset])],crop

def metric(row):
    require(row.get('space')=='ACQUIRED_CORE_XY_2D' and type(row.get('positive_instances')) is int and row['positive_instances']>0,
            'XY_VALIDATION_SUPPORT','Нужна положительная полная XY reference исключённого TRAIN.')
    for k in ('AP50','AP75'):
        v=row.get(k);require(type(v) in (int,float) and math.isfinite(v) and 0<=v<=1,'XY_VALIDATION_METRIC','Ошибка не является plateau.')

class Controller:
    def __init__(self,sources,baseline):
        require(len(sources)==2 and len(set(sources))==2 and set(baseline)==set(sources),'XY_GROUPS','Нужны обе TRAIN группы.')
        for r in baseline.values():metric(r)
        self.sources=list(sources);self.baseline=copy.deepcopy(baseline);self.events=[];self.changes=[]
        self.anchor=self.best=sum(r['AP50'] for r in baseline.values())/2
        self.bad=self.deterioration=0;self.state='RUNNING'
    def observe(self,epoch,folds):
        require(self.state=='RUNNING' and epoch==(self.events[-1]['epoch'] if self.events else 0)+10 and epoch<=100,
                'XY_EVENT_ORDER','Нужна следующая полная пара TRAIN-проверок.')
        require(set(folds)=={'A_to_B','B_to_A'},'XY_VALIDATION_PAIR','Ожидаются две взаимные проверки.')
        for name,a,b in [('A_to_B',*self.sources),('B_to_A',*reversed(self.sources))]:
            r=folds[name];metric(r)
            require(r['gradient_source']==a and r['validation_source']==b and r['updates']==epoch*9,
                    'CHECK_TRAINING_FORBIDDEN','Нарушена изоляция XY TRAIN/fold.')
        c=RECIPE['controller'];score=sum(r['AP50'] for r in folds.values())/2
        admissible=all(r[k]>=self.baseline[r['validation_source']][k]-c['max_regression']-1e-12 for r in folds.values() for k in ('AP50','AP75'))
        if admissible:self.best=max(self.best,score)
        if admissible and score>=self.anchor+c['min_improvement']-1e-12:self.anchor=score;self.bad=0
        else:self.bad+=1
        self.deterioration=self.deterioration+1 if score<=self.best-c['deterioration']+1e-12 else 0
        if self.deterioration>=c['deterioration_checks']:self.state='VALIDATION_DETERIORATION'
        elif self.bad>=c['plateau_checks']:
            if len(self.changes)<c['max_reductions']:
                self.changes.append(dict(after_epoch=epoch,lr=max(c['min_lr'],1e-5*c['reduction_factor']**(len(self.changes)+1))));self.bad=0
            else:self.state='PLATEAU'
        if self.state=='RUNNING' and epoch==100:self.state='LIMIT_REACHED'
        e=dict(epoch=epoch,folds=copy.deepcopy(folds),score=score,admissible=admissible,action=self.state,changes=copy.deepcopy(self.changes))
        e['id']=digest(e);self.events.append(e);return e
    def selection(self):
        require(self.state!='RUNNING','XY_SELECTION','Взаимные проверки ещё не завершены.')
        c=RECIPE['controller'];baseline=sum(v['AP50'] for v in self.baseline.values())/2
        candidates=[e for e in self.events if e['admissible'] and e['score']>=self.best-c['tolerance']-1e-12 and e['score']>=baseline+c['minimum_gain']-1e-12]
        e=min(candidates,key=lambda r:r['epoch']) if candidates else None;n=e['epoch'] if e else None
        return dict(state='SELECTED_TRAINING_POLICY' if e else 'NO_INNER_GAIN',selected_epochs=n,
            fold_updates=9*n if n else None,final_updates=18*n if n else None,stop_reason=self.state,
            search_capped=self.events[-1]['epoch']==100,convergence_claim=False,baseline_AP50=baseline,
            best_AP50=self.best,event_id=e['id'] if e else None,LR_changes=[v for v in self.changes if n and v['after_epoch']<n],CHECK_used=False)
    def export(self):return dict(sources=self.sources,baseline=self.baseline,events=copy.deepcopy(self.events),changes=copy.deepcopy(self.changes),state=self.state)
    @classmethod
    def restore(cls,state):
        obj=cls(state['sources'],state['baseline'])
        for e in state['events']:require(obj.observe(e['epoch'],e['folds'])==e,'XY_CONTROLLER_CHANGED','Не воспроизводится журнал XY выбора.')
        require(obj.export()==state,'XY_CONTROLLER_CHANGED','Изменён XY-controller.');return obj
