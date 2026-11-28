"""Durable XY-only fixed100/adaptive engine with full-state checkpoint retention."""
from pathlib import Path
from .core import atomic_json,file_hash
from .remote_contracts import read_json,digest,require
from . import learning_epoch_history as epochs_log
from .adaptive_storage import OwnedArtifacts
from .server.control import Boundary
from .xy_protocol import RECIPE,PROFILE,FIXED,ADAPTIVE,Controller,learning_rate,recipe_for,stream_seed

class Engine:
    def __init__(self,root,backend,mode,*,seed=42,intent=lambda:None,progress=lambda **kw:None):
        require(mode in (FIXED,ADAPTIVE),'XY_MODE','Неизвестный XY режим.');self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True)
        self.backend=backend;self.mode=mode;self.seed=seed;self.intent=intent;self.progress=progress
        old_plan=read_json(self.root/'plan.json') if (self.root/'plan.json').exists() else None
        self.recipe=recipe_for(old_plan['recipe_sha256']) if old_plan else RECIPE
        self.plan=dict(schema='compass.xy-training-plan/1',mode=mode,seed=seed,recipe_sha256=digest(self.recipe),profile_sha256=digest(PROFILE),
            geometry='YX_ONLY',fold_sections_per_epoch=9,final_sections_per_epoch=18,**backend.identity())
        if self.recipe['revision']!='0.1':self.plan['seed_policy']=self.recipe['seed_policy']
        path=self.root/'plan.json'
        if path.exists():require(read_json(path)==self.plan,'XY_PLAN_CHANGED','Нужен исходный XY план и runtime для resume.')
        else:atomic_json(path,self.plan)
        self.plan_hash=digest(self.plan);self.storage=OwnedArtifacts(self.root,self.plan_hash)
        self.state=read_json(self.root/'state.json') if (self.root/'state.json').exists() else dict(schema='compass.xy-state/1',plan_sha256=self.plan_hash,phase='BASELINE' if mode==ADAPTIVE else 'FINAL',folds={},history={},baseline={},validations={},controller=None,best_pair=None)
        require(self.state['plan_sha256']==self.plan_hash,'XY_PLAN_CHANGED','Чужое состояние XY.')
        for row in list(self.storage.ledger['files'].values()):self.storage.checked(row)
        referenced=set()
        def references(value):
            if isinstance(value,dict):
                if 'file' in value and 'sha256' in value:referenced.add(value['file'])
                for v in value.values():references(v)
            elif isinstance(value,list):
                for v in value:references(v)
        references(self.state)
        self.storage.release([r for r in list(self.storage.ledger['files'].values()) if r['kind'] in ('CHECKPOINT','WEIGHTS','MASK')
            and r['file'] not in referenced and r['file']!='last_model.pt'],reason='XY_UNCOMMITTED_STATE_RECOVERY')
        self.save()
    def fold_seed(self,fold):return stream_seed(self.seed,self.backend.target,fold,self.recipe)
    def save(self):atomic_json(self.root/'state.json',self.state)
    def boundary(self):
        requested=self.intent()
        if requested:raise Boundary(requested)
    def emit(self,stage,**row):self.progress(stage=stage,target=self.backend.target,mode=self.mode,**row)
    def checkpoint(self,fold,update,total=None):
        self.storage.room(self.backend.checkpoint_bytes(),self.backend.reserve_bytes)
        metadata=dict(schema='compass.xy-full-state/1',plan_sha256=self.plan_hash,fold=fold,update=update,
            seed=self.fold_seed(fold),runtime=self.plan['runtime'],
            controller=self.state['controller'],sampler='HASHED_XY_EPOCH_UPDATE_9_OR_18')
        row=self.storage.write(self.storage.unique('states/'+fold,'state.pt'),'CHECKPOINT',lambda p:self.backend.save_checkpoint(p,metadata),group=fold,update=update)
        self.state['folds'][fold]=dict(update=update,checkpoint=row,lr=getattr(self,'last_lr',None));self.state['history'][fold]=(self.state['history'].get(fold,[])+[row])[-2:];self.save()
        self.storage.retain('CHECKPOINT',fold,2,protected=[s['checkpoint']['file'] for s in self.state['folds'].values()],replacement=row)
        self.emit('CHECKPOINT_SAVED',fold=fold,update=update,total=total,committed=update,sections_per_epoch=18 if fold=='FINAL' else 9,lr=getattr(self,'last_lr',None))
    def train(self,fold,sources,end,changes=()):
        old=self.state['folds'].get(fold);start=old['update'] if old else 0;require(start<=end,'XY_EXPOSURE','Checkpoint превышает нужную дозу.')
        if start==end:return
        checkpoint=self.storage.checked(old['checkpoint']) if old else None
        self.backend.open(fold,checkpoint,self.fold_seed(fold),self.plan_hash)
        require(self.backend.loaded_update==start,'XY_RESUME_EXPOSURE','Не совпал sampler/full-state update.')
        step=saved=start;n=9*len(sources);self.last_lr=learning_rate(max(0,start-1),n,changes)
        try:
            while step<end:
                if self.intent():
                    if step!=saved:self.checkpoint(fold,step,total=end)
                    self.boundary()
                self.storage.room(0,self.backend.reserve_bytes)
                self.last_lr=learning_rate(step,n,changes)
                detail=self.backend.update(sources,step,self.fold_seed(fold),self.last_lr);step+=1
                self.emit('FINAL' if fold=='FINAL' else 'INNER',fold=fold,update=step,total=end,committed=saved,sections_per_epoch=n,epoch=step/n,**detail)
                epochs_log.record(self.state,fold,step,n,self.last_lr,detail.get('loss'))
                if step%(10*n)==0 or step==end:
                    self.checkpoint(fold,step,total=end);saved=step
        finally:self.backend.close()
    def validation(self,name,fold,source,checkpoint=None):
        previous=self.state['validations'].get(name)
        if previous:return read_json(self.storage.checked(previous['metric'])),previous
        self.emit('BASELINE' if fold=='BASE' else 'VALIDATE_PAIR',fold=fold,source=source,update=None,completed=0,total=9,sections_per_epoch=None,committed=None,lr=None)
        self.boundary();self.backend.open(fold,self.storage.checked(checkpoint) if checkpoint else None,self.fold_seed(fold),self.plan_hash)
        try:
            value,labels=self.backend.validation(source,self.root/'validation-work'/name)
            from .full_route_data import save_npz
            mask=self.storage.write(self.storage.unique('validation-masks',name+'.npz'),'MASK',lambda p:save_npz(p,dict(labels=labels)),group='VALIDATION')
            metric=self.storage.write(self.storage.unique('metrics',name+'.json'),'METRIC',lambda p:atomic_json(p,value),group='VALIDATION')
            row=dict(mask=mask,metric=metric);self.state['validations'][name]=row;self.save()
            # Plane files are restart scratch, after durable metric+mask only.
            work=self.root/'validation-work'/name
            for p in work.glob('*'):
                if p.is_file() and not p.is_symlink() and (p.name=='binding.json' or p.stem.startswith('z') and p.stem[1:].isdigit() and p.suffix in ('.npz','.json')):
                    descriptor=self.storage.register(p,'VALIDATION_TEMP');self.storage.release([descriptor],reason='XY_VALIDATION_METRIC_COMMITTED')
            return value,row
        finally:self.backend.close()
    def commit_pair(self,event):
        if self.state.get('committed_pair')==event['id']:return
        old=self.state['best_pair'];names={fold:f"{event['epoch']:03d}-"+fold for fold in ('A_to_B','B_to_A')}
        if event['admissible'] and (not old or event['score']>old['score']):
            weights={}
            for fold in names:
                cp=self.state['folds'][fold]['checkpoint'];self.backend.open(fold,self.storage.checked(cp),self.fold_seed(fold),self.plan_hash)
                try:weights[fold]=self.storage.write(self.storage.unique('best-weights',fold+'.pt'),'WEIGHTS',self.backend.save_weights,group='BEST_PAIR')
                finally:self.backend.close()
            self.state['best_pair']=dict(event=event['id'],epoch=event['epoch'],score=event['score'],weights=weights,masks={f:self.state['validations'][n]['mask'] for f,n in names.items()});self.save()
            if old:self.storage.release(list(old['weights'].values()),reason='VERIFIED_NEW_XY_BEST_PAIR',replacement=weights['A_to_B'])
        retained={v['mask']['file'] for k,v in self.state['validations'].items() if k.startswith('baseline-')}
        if self.state['best_pair']:retained|={r['file'] for r in self.state['best_pair']['masks'].values()}
        self.storage.release([r for r in list(self.storage.ledger['files'].values()) if r['kind']=='MASK' and r['file'] not in retained],reason='XY_METRIC_COMMITTED_INTERMEDIATE_MASK')
        self.state['committed_pair']=event['id'];self.save()
    def run(self):
        if self.state.get('result'):
            row=self.state['result'];return read_json(self.storage.checked(row))
        sources=self.plan['sources'];require(len(sources)==2 and len(set(sources))==2,'XY_GROUPS','Нужны два различных TRAIN.')
        if self.mode==ADAPTIVE:
            for source in sources:
                if source not in self.state['baseline']:
                    value,_=self.validation('baseline-'+source,'BASE',source);self.state['baseline'][source]=value;self.save()
            controller=Controller.restore(self.state['controller']) if self.state['controller'] else Controller(sources,self.state['baseline'])
            if controller.events:self.commit_pair(controller.events[-1])
            while controller.state=='RUNNING':
                epoch=(controller.events[-1]['epoch'] if controller.events else 0)+10;self.state['phase']='INNER';self.save()
                for fold,source in zip(('A_to_B','B_to_A'),sources):self.train(fold,[source],epoch*9,controller.changes)
                self.state['phase']='VALIDATE_PAIR';self.save();folds={}
                for fold,a,b in [('A_to_B',*sources),('B_to_A',*reversed(sources))]:
                    value,_=self.validation(f'{epoch:03d}-'+fold,fold,b,self.state['folds'][fold]['checkpoint'])
                    folds[fold]=dict(value,gradient_source=a,validation_source=b,updates=epoch*9)
                event=controller.observe(epoch,folds);self.state['controller']=controller.export();self.save();self.commit_pair(event)
                self.emit('VALIDATE_PAIR',epoch=epoch,last_AP50=event['score'],best_AP50=controller.best,stop_reason=controller.state)
            selection=controller.selection()
        else:selection=dict(state='FIXED_DOSE',selected_epochs=100,final_updates=1800,LR_changes=[],stop_reason='FIXED_100_COMPLETED',CHECK_used=False)
        self.state['selection']=selection;self.save();atomic_json(self.root/'selection.json',selection)
        if selection['selected_epochs']:
            # No inner optimizer/fold weight is inherited by the final model.
            inner=[r for r in list(self.storage.ledger['files'].values()) if r['kind']=='CHECKPOINT' and r.get('group')!='FINAL']
            self.state['folds']={k:v for k,v in self.state['folds'].items() if k=='FINAL'}
            self.state['history']={k:v for k,v in self.state['history'].items() if k=='FINAL'};self.save()
            self.storage.release(inner,reason='DURABLE_XY_SELECTION_FRESH_FINAL')
            self.state['phase']='FINAL';self.save();self.train('FINAL',sources,selection['final_updates'],selection['LR_changes'])
            cp=self.state['folds']['FINAL']['checkpoint'];self.backend.open('FINAL',self.storage.checked(cp),self.fold_seed('FINAL'),self.plan_hash)
            try:
                path=self.root/'last_model.pt'
                if not path.exists():self.storage.write(path,'WEIGHTS',self.backend.save_weights,group='FINAL')
            finally:self.backend.close()
            card=dict(schema='compass.xy-model/1',target=self.backend.target,model_kind=self.backend.kind,mode=self.mode,geometry='YX_ONLY',
                epochs=selection['selected_epochs'],updates=selection['final_updates'],sections_per_epoch=18,source_TRAIN=sources,
                base_sha256=RECIPE['base_sha256'],recipe_sha256=digest(self.recipe),profile_sha256=digest(PROFILE),training_input_sha256=self.plan['input_sha256'],
                plan_sha256=self.plan_hash,runtime=self.plan['runtime'],selection=selection,sha256=file_hash(path),file='last_model.pt',fresh_final_from_base=True,
                final_learning_rate=learning_rate(selection['final_updates']-1,18,selection['LR_changes']),CHECK_used=False,scientific_qualification=False)
            atomic_json(self.root/'model_manifest.json',card)
        else:card=None
        report=dict(schema='compass.xy-training-report/1',target=self.backend.target,mode=self.mode,selection=selection,model=card,
            state='FINAL_MODEL_READY' if card else 'NO_INNER_GAIN',plan_sha256=self.plan_hash,controller=self.state['controller'],scientific_qualification=False)
        report.update(epochs_log.report_fields(self.state))
        self.state['result']=self.storage.write(self.root/'training-report.json','REPORT',lambda p:atomic_json(p,report),group='FINAL');self.state['phase']=report['state'];self.save();return report
