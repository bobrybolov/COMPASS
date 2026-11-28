"""Separate XY-only P07/P08/P09 recipe; no changes to the 3D/fixed50 protocols."""
import copy, math
from .core import TARGETS, MODEL_SHA256, identity, RouteError
from .remote_contracts import require

FIXED='XY2D_FIXED100'
ADAPTIVE='XY2D_ADAPTIVE'
MODES=(FIXED,ADAPTIVE)
OPERATIONS=('FINETUNE_XY2D_FIXED100','FINETUNE_XY2D_ADAPTIVE')

def recipe():
    return dict(schema='compass.xy2d-recipe/1',revision='0.1',dimension='ACQUIRED_XY_2D',
        base_sha256=MODEL_SHA256,sections_per_source=9,batch_size=1,crop_size=256,
        orientations=['YX'],component_connectivity=4,known_background_support=1,padding_support=0,
        normalization=dict(domain='CORE_PLUS_OBSERVED_HALO_2',quantiles=[1.,99.8],method='linear_float64',clip=True,model_normalize=False),
        optimizer=dict(name='AdamW',peak_lr=1e-5,weight_decay=.1,betas=[.9,.999],eps=1e-8,
            warmup_epochs=10,warmup_start_lr=1e-6,gradient_global_norm_clip=1.,foreach=False,fused=False),
        inference=dict(batch_size=1,normalize=False,resample=True,do_3D=False,stitch_threshold=0.,
            flow_threshold=.4,cellprob_threshold=0.,min_size=0,max_size_fraction=1.,niter=200,
            augment=False,tile_overlap=.1,bsize=256,rescale=1.,diameter=None,channel_axis=2),
        controller=dict(check_every_epochs=10,max_epochs=100,min_improvement=.005,tolerance=.005,
            plateau_checks=3,max_reductions=2,reduction_factor=.5,min_lr=2.5e-6,
            deterioration=.03,deterioration_checks=2,max_regression=.02),
        checkpoint_every_epochs=10,first_update_checkpoint=True,checkpoint_retention=2,
        scientific_qualification=False,CHECK_parameter_selection=False)

def protocol_hash():return identity(recipe())

def selected_targets(targets):
    require(isinstance(targets,list) and targets and len(targets)==len(set(targets)) and set(targets)<=set(TARGETS),
            'XY2D_TARGETS','Выберите хотя бы один канал без повторов.')
    return [t for t in TARGETS if t in targets]

def lr(update,n,changes=()):
    cfg=recipe()['optimizer'];value=cfg['warmup_start_lr']+(cfg['peak_lr']-cfg['warmup_start_lr'])*min(1.,update/max(1,10*n-1))
    for change in changes:
        if update>=change['after_epoch']*n:value=change['lr']
    return value

def sample(rows,sources,seed,update):
    import numpy as np
    chosen=[r for r in rows if r['source'] in sources];n=9*len(sources)
    require(len(chosen)==n and len({r['id'] for r in chosen})==n and all(r['orientation']=='YX' for r in chosen),
            'XY2D_EXPOSURE','На каждый TRAIN нужны ровно9 разных acquired XY.')
    epoch,offset=divmod(update,n)
    rng=np.random.default_rng(int(identity(dict(seed=seed,epoch=epoch,sources=sources))[:16],16))
    crop=np.random.default_rng(int(identity(dict(seed=seed,update=update,sources=sources,kind='XY2D_D4_CROP'))[:16],16))
    return chosen[int(rng.permutation(n)[offset])],crop

class Controller:
    def __init__(self,sources,baseline):
        require(len(sources)==2 and len(set(sources))==2 and set(baseline)==set(sources),'XY2D_FOLDS','Нужны два независимых TRAIN.')
        for row in baseline.values():self.validate(row)
        self.sources=list(sources);self.baseline=copy.deepcopy(baseline);self.events=[];self.changes=[]
        self.best=self.anchor=sum(r['AP50'] for r in baseline.values())/2
        self.bad=self.deterioration=0;self.state='RUNNING'
    @staticmethod
    def validate(row):
        require(row.get('space')=='ACQUIRED_XY_2D' and row.get('positive_instances',0)>0,'XY2D_VALIDATION','Нужна полная положительная TRAIN XY reference.')
        require(all(type(row.get(k)) in (int,float) and math.isfinite(row[k]) and 0<=row[k]<=1 for k in ('AP50','AP75')),
                'XY2D_VALIDATION','Отсутствующая оценка не является plateau.')
    def observe(self,epoch,folds):
        cfg=recipe()['controller'];require(self.state=='RUNNING' and epoch==(self.events[-1]['epoch'] if self.events else 0)+10 and epoch<=100,'XY2D_EVENT_ORDER','Нужна следующая полная пара TRAIN folds.')
        require(set(folds)==set(self.sources),'XY2D_VALIDATION','Нужны обе held-out TRAIN оценки.')
        for row in folds.values():self.validate(row)
        score=sum(r['AP50'] for r in folds.values())/2
        admissible=all(folds[s][k]>=self.baseline[s][k]-cfg['max_regression']-1e-12 for s in self.sources for k in ('AP50','AP75'))
        if admissible:self.best=max(self.best,score)
        if admissible and score>=self.anchor+cfg['min_improvement']-1e-12:self.anchor=score;self.bad=0
        else:self.bad+=1
        self.deterioration=self.deterioration+1 if score<=self.best-cfg['deterioration']+1e-12 else 0
        action='CONTINUE'
        if self.deterioration>=2:self.state=action='VALIDATION_DETERIORATION'
        elif self.bad>=3:
            if len(self.changes)<2:
                rate=max(cfg['min_lr'],1e-5*.5**(len(self.changes)+1));self.changes.append(dict(after_epoch=epoch,lr=rate));self.bad=0;action='REDUCE_LR'
            else:self.state=action='PLATEAU'
        if epoch==100 and self.state=='RUNNING':self.state=action='LIMIT_REACHED'
        event=dict(epoch=epoch,folds=copy.deepcopy(folds),score=score,admissible=admissible,action=action)
        self.events.append(event);return event
    def selection(self):
        require(self.state!='RUNNING','XY2D_SELECTION','Поиск ещё не завершён.')
        baseline=sum(r['AP50'] for r in self.baseline.values())/2
        rows=[r for r in self.events if r['admissible'] and r['score']>=self.best-.005-1e-12 and r['score']>=baseline+.005-1e-12]
        epochs=min(r['epoch'] for r in rows) if rows else None
        return dict(state='SELECTED' if epochs else 'NO_INNER_GAIN',selected_epochs=epochs,
            final_updates=18*epochs if epochs else None,fold_updates=9*epochs if epochs else None,
            LR_changes=[r for r in self.changes if epochs and r['after_epoch']<epochs],stop_reason=self.state,
            search_capped=bool(self.events and self.events[-1]['epoch']==100),convergence_claim=False,
            space='ACQUIRED_XY_2D',CHECK_arrays_read=0)
    def snapshot(self):return dict(sources=self.sources,baseline=self.baseline,events=self.events)
    @classmethod
    def restore(cls,value):
        c=cls(value['sources'],value['baseline'])
        for event in value['events']:
            require(c.observe(event['epoch'],event['folds'])==event,'XY2D_CONTROLLER_CHANGED','Не воспроизводится журнал выбора.')
        return c
