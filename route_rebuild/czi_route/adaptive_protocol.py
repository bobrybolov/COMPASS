"""Separate P08/0.5: epochs are per-stack passes, never old M-cycles."""
from __future__ import annotations

import copy
import math
from pathlib import Path

from .core import RouteError, file_hash, identity
from .remote_contracts import read_json

MODE = 'ADAPTIVE_TWO_TRAIN'
OPERATION = 'FINETUNE_ADAPTIVE'
TARGET_OPERATION = 'FINETUNE_ADAPTIVE_TARGET'


def protocol():
    root=Path(__file__).with_name('spec')
    binding=read_json(root/'ADAPTIVE_TRAIN_SOURCE_MANIFEST.json')['protocols']['P08']
    path=(root/binding['path']).resolve()
    if not path.is_relative_to(root.resolve()) or file_hash(path)!=binding['sha256']:
        raise RouteError('ADAPTIVE_PROTOCOL_CHANGED','Изменился закреплённый адаптивный P08.')
    value=read_json(path)
    if value.get('revision')!='0.5' or value.get('mode')!=MODE:
        raise RouteError('ADAPTIVE_PROTOCOL_CHANGED','Нужен отдельный адаптивный P08/0.5.')
    return value


def protocol_identity():
    return identity(protocol())


def sample_for_update(rows,seed,update,*,sources,maximum_epochs=100):
    """25/fold or 50/final, one visit/section/epoch. Local RNG only."""
    import numpy as np
    if (len(sources) not in (1,2) or len(set(sources))!=len(sources)
            or len(rows)!=25*len(sources) or {r['source'] for r in rows}!=set(sources)
            or len({r['id'] for r in rows})!=len(rows)):
        raise RouteError('ADAPTIVE_EXPOSURE','Нужны отдельные TRAIN группы:25 сечений на стек.')
    for source in sources:
        if {o:sum(r['source']==source and r['orientation']==o for r in rows)
                for o in ('YX','ZX','ZY')}!={'YX':9,'ZX':8,'ZY':8}:
            raise RouteError('ADAPTIVE_EXPOSURE','Состав одного стека:9 YX +8 ZX +8 ZY.')
    if type(update) is not int or not 0<=update<maximum_epochs*len(rows):
        raise RouteError('ADAPTIVE_EXPOSURE','Update вне закреплённой дозы.')
    epoch,offset=divmod(update,len(rows))
    rng=np.random.default_rng(int(identity(dict(seed=seed,epoch=epoch,sources=list(sources)))[:16],16))
    row=rows[int(rng.permutation(len(rows))[offset])]
    crop_rng=np.random.default_rng(int(identity(dict(seed=seed,update=update,kind='adaptive_crop_D4',sources=list(sources)))[:16],16))
    return row,crop_rng


def learning_rate(update,sections_per_epoch,changes=()):
    cfg=protocol()['optimizer']
    if type(update) is not int or update<0 or sections_per_epoch not in (25,50):
        raise RouteError('ADAPTIVE_LR','Неверная ось эпох адаптивного обучения.')
    warmup=cfg['warmup_epochs']*sections_per_epoch
    value=cfg['warmup_start_lr']+(cfg['peak_lr']-cfg['warmup_start_lr'])*min(1.,update/max(1,warmup-1))
    for change in changes:
        if update>=change['after_epoch']*sections_per_epoch:value=change['lr']
    return value


def metric(row):
    if row.get('space')!='ACQUIRED_CORE_3D' or type(row.get('positive_instances')) is not int or row['positive_instances']<1:
        raise RouteError('INSUFFICIENT_INNER_VALIDATION_SUPPORT','Нужен положительный полный acquired-core3D TRAIN reference.')
    for key in ('AP50','AP75'):
        value=row.get(key)
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not 0<=value<=1:
            raise RouteError('TRAIN_VALIDATION_INCOMPLETE','Ошибка или отсутствующая метрика не является plateau.')


class AdaptiveController:
    def __init__(self,sources,baseline,profile_sha256):
        if len(sources)!=2 or len(set(sources))!=2 or set(baseline)!=set(sources):
            raise RouteError('ADAPTIVE_TRAIN_GROUPS','Нужны два различных TRAIN и обе исходные3D оценки.')
        for row in baseline.values():metric(row)
        self.sources=list(sources);self.baseline=copy.deepcopy(baseline)
        self.profile_sha256=profile_sha256;self.protocol_sha256=protocol_identity()
        self.events=[];self.changes=[];self.anchor=sum(row['AP50'] for row in baseline.values())/2
        self.best=self.anchor;self.bad=0;self.deterioration=0;self.state_name='RUNNING'

    def observe(self,event):
        cfg=protocol()['controller'];payload={k:v for k,v in event.items() if k!='id'}
        if event.get('id')!=identity(payload):raise RouteError('ADAPTIVE_EVENT_CHANGED','Изменилось событие взаимной3D проверки.')
        if any(e['id']==event['id'] for e in self.events):return dict(action='DUPLICATE_IGNORED',event_id=event['id'])
        epoch=event.get('epoch');expected=(self.events[-1]['epoch'] if self.events else 0)+cfg['check_every_epochs']
        if self.state_name!='RUNNING' or type(epoch) is not int or epoch!=expected or epoch>cfg['max_epochs_per_fold']:
            raise RouteError('ADAPTIVE_EVENT_ORDER','Нужна следующая полная пара на общей оси эпох.')
        if event.get('profile_sha256')!=self.profile_sha256 or event.get('space')!='ACQUIRED_CORE_3D':
            raise RouteError('ADAPTIVE_VALIDATION_PROFILE','Изменилась frozen3D проверка.')
        folds=event.get('folds',{})
        if set(folds)!={'A_to_B','B_to_A'}:raise RouteError('TRAIN_VALIDATION_INCOMPLETE','Нужны обе взаимные проверки.')
        rows=[]
        for name,a,b in [('A_to_B',*self.sources),('B_to_A',*reversed(self.sources))]:
            row=folds[name];metric(row)
            if (row.get('gradient_source')!=a or row.get('validation_source')!=b or row.get('role') not in ('TRAIN','TRAIN_DEVELOPMENT','DEMO_TRAIN')
                    or row.get('updates')!=epoch*25 or not row.get('checkpoint_sha256')):
                raise RouteError('CHECK_TRAINING_FORBIDDEN','Нарушена группировка TRAIN/fold или экспозиция25 сечений.')
            rows.append((b,row))
        score=sum(row['AP50'] for _,row in rows)/2
        admissible=all(row[key]>=self.baseline[s][key]-cfg['max_'+key+'_regression']-1e-12 for s,row in rows for key in ('AP50','AP75'))
        if admissible:self.best=max(self.best,score)
        if admissible and score>=self.anchor+cfg['min_improvement']-1e-12:self.anchor=score;self.bad=0
        else:self.bad+=1
        self.deterioration=self.deterioration+1 if score<=self.best-cfg['deterioration']+1e-12 else 0
        action='CONTINUE'
        if self.deterioration>=cfg['deterioration_checks']:self.state_name=action='VALIDATION_DETERIORATION'
        elif self.bad>=cfg['plateau_checks']:
            if len(self.changes)<cfg['max_reductions']:
                lr=max(cfg['min_lr'],protocol()['optimizer']['peak_lr']*cfg['reduction_factor']**(len(self.changes)+1))
                self.changes.append(dict(after_epoch=epoch,lr=lr));self.bad=0;action='REDUCE_LR'
            else:self.state_name=action='PLATEAU'
        if epoch==cfg['max_epochs_per_fold'] and self.state_name=='RUNNING':self.state_name=action='LIMIT_REACHED'
        row=dict(copy.deepcopy(event),score=score,admissible=admissible,action=action,best=self.best,anchor=self.anchor)
        self.events.append(row);return row

    def select(self):
        if self.state_name=='RUNNING':raise RouteError('TRAIN_SELECTION_NOT_TERMINAL','Поиск ещё не завершён.')
        cfg=protocol()['selection'];baseline=sum(r['AP50'] for r in self.baseline.values())/2
        candidates=[r for r in self.events if r['admissible'] and r['score']>=self.best-cfg['tolerance']-1e-12 and r['score']>=baseline+cfg['minimum_gain']-1e-12]
        chosen=min(candidates,key=lambda r:r['epoch']) if candidates else None
        epochs=chosen['epoch'] if chosen else None
        return dict(schema='compass.adaptive-selection/1',state='SELECTED_TRAINING_POLICY' if chosen else 'NO_INNER_GAIN',
                    selected_epochs=epochs,fold_updates=epochs*25 if epochs else None,final_updates=epochs*50 if epochs else None,
                    event_id=chosen['id'] if chosen else None,baseline_AP50=baseline,best_admissible_AP50=self.best,
                    stop_reason=self.state_name,search_capped=bool(self.events and self.events[-1]['epoch']>=protocol()['controller']['max_epochs_per_fold']),convergence_claim=False,
                    LR_changes=[c for c in self.changes if epochs and c['after_epoch']<epochs],
                    exposure_transfer='SAME_EPOCH_PASSES_PER_STACK',profile_sha256=self.profile_sha256,protocol_sha256=self.protocol_sha256,
                    CHECK_arrays_read=0,scientific_qualification=False)

    def state(self):return copy.deepcopy(self.__dict__)

    @classmethod
    def restore(cls,state):
        obj=cls(state['sources'],state['baseline'],state['profile_sha256'])
        derived={'score','admissible','action','best','anchor'}
        for row in state['events']:obj.observe({k:v for k,v in row.items() if k not in derived})
        if obj.state()!=state:raise RouteError('ADAPTIVE_CONTROLLER_CHANGED','Не воспроизводится контроллер/протокол адаптивного обучения.')
        return obj
