"""Optimizer evidence committed with the same checkpoint update."""
from datetime import datetime, timezone
import math

from .analysis_contracts import require


def record(state,fold,update,size,lr,loss):
    """Record one completed update. Resume can leave a partially observed epoch."""
    require(type(update) is int and update>0 and type(size) is int and size>0
            and math.isfinite(lr) and lr>0,'LEARNING_EPOCH_HISTORY','Неверный адрес шага обучения.')
    epoch=(update-1)//size+1
    streams=state.setdefault('epoch_history',{})
    rows=streams.setdefault(fold,[])
    if not rows or rows[-1]['epoch']!=epoch:
        require(not rows or epoch>rows[-1]['epoch'],'LEARNING_EPOCH_HISTORY','Эпоха повторена.')
        rows.append(dict(fold=fold,epoch=epoch,start_update=(epoch-1)*size+1,end_update=epoch*size,
                         first_measured=update,last_measured=update-1,updates_observed=0,
                         lr_min=lr,lr_max=lr,lr_last=lr,loss_count=0,loss_sum=0.))
    row=rows[-1]
    require(row['end_update']==epoch*size and update==row['last_measured']+1,
            'LEARNING_EPOCH_HISTORY','Шаг обучения расходится с восстановленным журналом.')
    row.update(last_measured=update,updates_observed=row['updates_observed']+1,
               lr_min=min(row['lr_min'],lr),lr_max=max(row['lr_max'],lr),lr_last=lr)
    if type(loss) in (int,float) and math.isfinite(loss):
        row['loss_count']+=1
        row['loss_sum']+=float(loss)


def export(state):
    rows=[]
    for fold,events in sorted(state.get('epoch_history',{}).items()):
        for event in events:
            size=event['end_update']-event['start_update']+1
            total=event['loss_sum']
            rows.append(dict({k:v for k,v in event.items() if k!='loss_sum'},
                             loss_mean=total/size if event['loss_count']==size and math.isfinite(total) else None))
    return rows


def report_fields(state):
    return dict(epoch_history=export(state),recorded_at_utc=datetime.now(timezone.utc).isoformat(timespec='seconds'))


def audit(rows):
    """Check persisted optimizer observations without filling old gaps."""
    latest={}
    require(isinstance(rows,list),'LEARNING_EPOCH_HISTORY','Неверная таблица эпох.')
    for row in rows:
        fold=row['fold']
        epoch=row['epoch']
        lo,hi=row['start_update'],row['end_update']
        first,last=row['first_measured'],row['last_measured']
        observed,counts=row['updates_observed'],row['loss_count']
        size=hi-lo+1
        loss=row['loss_mean']
        require(isinstance(fold,str) and fold and all(type(v) is int for v in
                (epoch,lo,hi,first,last,observed,counts)) and size>0 and epoch>latest.get(fold,0)
                and lo==(epoch-1)*size+1 and lo<=first<=last<=hi and observed==last-first+1
                and 0<=counts<=observed
                and all(type(row[k]) in (int,float) and math.isfinite(row[k]) for k in ('lr_min','lr_last','lr_max'))
                and 0<row['lr_min']<=row['lr_last']<=row['lr_max']
                and (loss is None or counts==size and type(loss) in (int,float) and math.isfinite(loss)),
                'LEARNING_EPOCH_HISTORY','Эпоха содержит противоречивые наблюдения loss или LR.')
        latest[fold]=epoch
    return rows
