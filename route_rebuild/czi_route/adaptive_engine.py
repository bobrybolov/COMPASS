"""Durable paired TRAIN engine. Backends own tensor math, never policy decisions."""
import copy,errno,time,shutil
from pathlib import Path
from .core import atomic_json,file_hash
from . import learning_epoch_history as epochs_log
from .remote_contracts import read_json,require,digest
from .adaptive_protocol import AdaptiveController,learning_rate,protocol,protocol_identity
from .adaptive_storage import OwnedArtifacts,StoragePressure

class AdaptiveEngine:
    def __init__(self,root,backend,*,progress=lambda **kw:None,intent=lambda:None,seed=42):
        self.root=Path(root).resolve();self.root.mkdir(parents=True,exist_ok=True);self.backend=backend
        self.progress=progress;self.intent=intent;self.seed=seed;self.profile=protocol()
        self.plan=dict(schema='compass.adaptive-plan/1',protocol_sha256=protocol_identity(),protocol=self.profile,seed=seed,**backend.identity())
        self.plan_hash=digest(self.plan);self.path=self.root/'run-state.json';self.storage=OwnedArtifacts(self.root,self.plan_hash)
        if (self.root/'plan.json').exists():require(read_json(self.root/'plan.json')==self.plan,'ADAPTIVE_RESUME_IDENTITY','План, TRAIN, профиль или runtime изменились; не продолжать автоматически.')
        else:atomic_json(self.root/'plan.json',self.plan)
        if self.path.exists():
            self.state=read_json(self.path);require(self.state['plan_sha256']==self.plan_hash,'ADAPTIVE_RESUME_IDENTITY','Состояние принадлежит другому плану.')
        else:
            self.state=dict(schema='compass.adaptive-state/1',plan_sha256=self.plan_hash,phase='BASELINE',folds={},checkpoint_history={},baseline={},validations={},controller=None,best_pair=None,final=None,state='RUNNING')
            self.save()
        for row in list(self.storage.ledger['files'].values()):
            if row['kind'] in ('CHECKPOINT','WEIGHTS','MASK'):self.storage.checked(row)
        if 'checkpoint_history' in self.state:
            committed={r['file'] for rows in self.state['checkpoint_history'].values() for r in rows}
            uncommitted=[r for r in self.storage.ledger['files'].values() if r['kind']=='CHECKPOINT' and r['file'] not in committed]
            self.storage.release(uncommitted,reason='CHECKPOINT_NOT_COMMITTED_IN_ENGINE_JOURNAL_REPLAY_SUFFIX')
        masks={r['mask']['file'] for r in self.state['validations'].values()}
        self.storage.release([r for r in self.storage.ledger['files'].values() if r['kind']=='MASK' and r['file'] not in masks],reason='MASK_NOT_COMMITTED_IN_VALIDATION_JOURNAL')
        refs={r['file'] for r in (self.state.get('best_pair') or {}).get('weights',{}).values()}
        orphan=[r for r in self.storage.ledger['files'].values() if r['kind']=='WEIGHTS' and r.get('group')=='BEST_PAIR' and r['file'] not in refs]
        self.storage.release(orphan,reason='INTERRUPTED_BEST_PAIR_TRANSACTION_NOT_REFERENCED')
    def save(self):atomic_json(self.path,self.state)
    def emit(self,stage,**kw):
        from .adaptive_storage import estimate
        controller=self.state.get('controller') or {};events=controller.get('events',[])
        folds={f:r['update'] for f,r in self.state['folds'].items()}
        if kw.get('fold') and kw.get('update') is not None:folds[kw['fold']]=kw['update']
        if stage not in ('INNER','FINAL') or not hasattr(self,'storage_snapshot'):
            checkpoints=[r['size_bytes'] for r in self.storage.ledger['files'].values() if r['kind']=='CHECKPOINT']
            self.storage_snapshot=dict(estimate(self.backend.weight_bytes,checkpoint_bytes=max(checkpoints) if checkpoints else self.backend.checkpoint_bytes(),checkpoint_measured=bool(checkpoints),cache_bytes=getattr(self.backend,'cache_bytes',0),reserve_bytes=self.backend.reserve_bytes),available_bytes=shutil.disk_usage(self.root).free)
        value=dict(stage=stage,phase=self.state['phase'],target=self.plan['target'],epoch_limit=100,fold_updates=folds,
            best_AP50=controller.get('best'),last_AP50=events[-1]['score'] if events else None,selected_epochs=self.state.get('selection',{}).get('selected_epochs'),storage=self.storage_snapshot)
        value.update(kw);self.progress(**value)
    def boundary(self):
        intent=self.intent()
        if intent:
            from .server.control import Boundary
            raise Boundary(intent)
    def record_metric(self,name,value):
        path=self.root/'metrics'/(name+'.json');path.parent.mkdir(parents=True,exist_ok=True)
        if path.exists():require(read_json(path)==value,'ADAPTIVE_METRIC_CHANGED','Оценка уже опубликована с другими данными.')
        else:atomic_json(path,value)
        return dict(file=str(path.relative_to(self.root)),sha256=file_hash(path))
    def load_metric(self,row):return read_json(self.storage.checked(row))
    def checkpoint(self,fold,step,controller):
        self.backend.zero_grad();self.emit('SAVE_GPU_CHECKPOINT',fold=fold,update=step,sections_per_epoch=50 if fold=='FINAL' else 25,committed=self.state['folds'].get(fold,{}).get('update',0))
        self.storage.room(self.backend.checkpoint_bytes(),self.backend.reserve_bytes)
        path=self.storage.unique('states/'+fold,'state.pt')
        metadata=dict(schema='compass.adaptive-full-state/1',plan_sha256=self.plan_hash,fold=fold,update=step,controller=controller,seed=self.seed,sampler='HASH_SEED_EPOCH_UPDATE_SOURCE_PASSES',runtime=self.plan['runtime'])
        row=self.storage.write(path,'CHECKPOINT',lambda stage:self.backend.save_checkpoint(stage,metadata),group=fold,update=step)
        history=self.state.setdefault('checkpoint_history',{});history[fold]=(history.get(fold,[])+[row])[-2:]
        self.state['folds'][fold]=dict(update=step,checkpoint=row);self.save()
        self.storage.retain('CHECKPOINT',fold,2,protected=[r['checkpoint']['file'] for r in self.state['folds'].values()],replacement=row)
        self.emit('GPU_CHECKPOINT_SAVED',fold=fold,update=step,committed=step,sections_per_epoch=50 if fold=='FINAL' else 25)
    def train_block(self,fold,sources,end_update,controller=None,changes=()):
        saved=self.state['folds'].get(fold);start=saved['update'] if saved else 0
        require(start<=end_update,'ADAPTIVE_EXPOSURE','Сохранённая доза превышает текущий блок.')
        if start==end_update:return
        checkpoint=self.storage.checked(saved['checkpoint']) if saved else None
        if saved:self.storage.protected.add(saved['checkpoint']['file'])
        # Every new fold/final is freshly initialized; no fold optimizer is inherited.
        self.backend.open(fold,checkpoint,seed=self.seed+{'A_to_B':101,'B_to_A':202,'FINAL':303}[fold],expected_plan=self.plan_hash)
        if checkpoint:require(self.backend.loaded_update==start,'ADAPTIVE_EXPOSURE','Счётчик full state не совпал с sampler update.')
        step=start;last_saved=start;n=25*len(sources)
        try:
            while step<end_update:
                requested=self.intent()
                if requested:
                    if step!=last_saved:self.checkpoint(fold,step,controller)
                    self.boundary()
                self.storage.room(0,self.backend.reserve_bytes)
                rate=learning_rate(step,n,changes)
                tick=time.monotonic();detail=self.backend.update(fold,sources,step,self.seed,rate);step+=1
                epochs_log.record(self.state,fold,step,n,rate,detail.get('loss'))
                self.emit('FINAL' if fold=='FINAL' else 'INNER',fold=fold,update=step,completed=step,total=end_update,committed=last_saved,
                    sections_per_epoch=n,seconds=time.monotonic()-tick,selected_epochs=self.state.get('selection',{}).get('selected_epochs'),**detail)
                if step==1 or step%(10*n)==0 or step==end_update:
                    self.checkpoint(fold,step,controller);last_saved=step
        except StoragePressure:
            # Only checkpointed epoch history is resumable. Keep diagnostics
            # of the discarded suffix separately; never double-count it.
            self.state['epoch_history']=read_json(self.path).get('epoch_history',{})
            self.state.update(state='PAUSED_DISK',uncommitted_updates=step-last_saved);self.save();raise
        finally:
            self.backend.close()
            if saved:self.storage.protected.discard(saved['checkpoint']['file'])
    def validate(self,name,fold,source,checkpoint=None,epoch=0):
        if name in self.state['validations']:
            row=self.state['validations'][name];self.storage.checked(row['metric']);self.backend.release_validation_work(self.root/'validation-work'/name,row['metric']);return read_json(self.root/row['metric']['file']),row
        self.boundary();self.emit('BASELINE' if fold=='BASE' else 'VALIDATE_PAIR',fold=fold,epoch=epoch,validation_source=source)
        self.backend.open(fold,self.storage.checked(checkpoint) if checkpoint else None,seed=self.seed,expected_plan=self.plan_hash)
        try:
            value,mask=self.backend.validate(source,self.root/'validation-work'/name)
            # Metrics, matches and support must commit before temporary fields can go.
            metric_path=self.record_metric(name,value);metric=self.storage.register(self.root/metric_path['file'],'METRIC',group=name)
            mask_path=self.storage.unique('validation-masks',name+'.npz')
            masks=self.storage.write(mask_path,'MASK',lambda stage:self.backend.save_mask(stage,mask),group=name)
            row=dict(metric=metric,mask=masks,source=source,fold=fold,epoch=epoch,checkpoint_sha256=checkpoint['sha256'] if checkpoint else self.plan['base_model_sha256'])
            self.state['validations'][name]=row;self.save()
            self.backend.release_validation_work(self.root/'validation-work'/name,metric_path)
            return value,row
        finally:self.backend.close()
    def keep_best(self,event,rows):
        old=self.state.get('best_pair')
        if not event['admissible'] or old and event['score']<=old['score']:return
        weights={}
        for fold in ('A_to_B','B_to_A'):
            checkpoint=self.state['folds'][fold]['checkpoint'];self.backend.open(fold,self.storage.checked(checkpoint),seed=self.seed,expected_plan=self.plan_hash)
            try:
                self.storage.room(self.backend.weight_bytes,self.backend.reserve_bytes)
                path=self.storage.unique('best-weights',fold+'.pt')
                weights[fold]=self.storage.write(path,'WEIGHTS',self.backend.save_weights,group='BEST_PAIR',update=event['epoch'])
            finally:self.backend.close()
        self.state['best_pair']=dict(event_id=event['id'],epoch=event['epoch'],score=event['score'],weights=weights,masks={f:r['mask'] for f,r in rows.items()});self.save()
        if old:
            self.storage.release(list(old['weights'].values()),reason='NEW_VERIFIED_BEST_PAIR',replacement=next(iter(weights.values())))
            self.storage.release(list(old['masks'].values()),reason='NEW_VERIFIED_BEST_MASKS',replacement=rows['A_to_B']['mask'])
    def finalize_pair(self,event):
        if self.state.get('committed_pair_id')==event['id']:return
        rows={fold:self.state['validations'][f"{event['epoch']:03d}-"+fold] for fold in ('A_to_B','B_to_A')}
        self.keep_best(event,rows)
        retained={r['mask']['file'] for name,r in self.state['validations'].items() if name.startswith('baseline-')}
        if self.state['best_pair']:retained|={r['file'] for r in self.state['best_pair']['masks'].values()}
        self.storage.release([r['mask'] for r in rows.values() if r['mask']['file'] not in retained and r['mask']['file'] in self.storage.ledger['files']],reason='METRICS_COMMITTED_INTERMEDIATE_MASKS')
        self.state['committed_pair_id']=event['id'];self.save()

    def run(self):
        s=self.state;s['state']='RUNNING';self.save();sources=self.plan['sources']
        if s.get('result'):
            self.storage.checked(s['result']);return read_json(self.root/s['result']['file'])
        for source in sources:
            if source not in s['baseline']:
                value,row=self.validate('baseline-'+source,'BASE',source);s['baseline'][source]=value;self.save()
        controller=AdaptiveController.restore(s['controller']) if s['controller'] else AdaptiveController(sources,s['baseline'],self.plan['profile_sha256'])
        if controller.events:self.finalize_pair(controller.events[-1])
        while controller.state_name=='RUNNING':
            epoch=(controller.events[-1]['epoch'] if controller.events else 0)+10
            s['phase']='INNER';self.save()
            for fold,source in zip(('A_to_B','B_to_A'),sources):self.train_block(fold,[source],epoch*25,controller.state(),controller.changes)
            s['phase']='VALIDATE_PAIR';self.save();folds={};rows={}
            for fold,a,b in [('A_to_B',*sources),('B_to_A',*reversed(sources))]:
                cp=s['folds'][fold]['checkpoint'];value,row=self.validate(f'{epoch:03d}-'+fold,fold,b,cp,epoch)
                folds[fold]=dict(value,gradient_source=a,validation_source=b,role=self.plan.get('source_role','TRAIN'),updates=epoch*25,checkpoint_sha256=cp['sha256']);rows[fold]=row
            payload=dict(epoch=epoch,space='ACQUIRED_CORE_3D',profile_sha256=self.plan['profile_sha256'],folds=folds)
            event=controller.observe(dict(payload,id=digest(payload)))
            # Journal first; a crash repeats the same event ID, never double-counts it.
            self.record_metric('paired-'+str(epoch),event);s['controller']=controller.state();self.save()
            self.finalize_pair(event)
            self.emit('VALIDATE_PAIR',epoch=epoch,last_AP50=event['score'],best_AP50=controller.best,stop_reason=controller.state_name)
        selection=controller.select();s['selection']=selection;s['phase']='SELECT';self.save();atomic_json(self.root/'selection.json',selection)
        selection_descriptor=self.storage.register(self.root/'selection.json','SELECTION',group='FINAL')
        # The selected policy is durable. Inner optimizer states have no role in fresh final training.
        self.storage.release([r for r in list(self.storage.ledger['files'].values()) if r['kind']=='CHECKPOINT' and r.get('group')!='FINAL'],reason='VERIFIED_SELECTED_POLICY_RELEASE_INNER_OPTIMIZERS',replacement=selection_descriptor)
        s['folds']={k:v for k,v in s['folds'].items() if k=='FINAL'};s['checkpoint_history']={k:v for k,v in s.get('checkpoint_history',{}).items() if k=='FINAL'};self.save()
        card=None
        if selection['state']=='SELECTED_TRAINING_POLICY':
            s['phase']='FINAL';self.save();self.train_block('FINAL',sources,selection['final_updates'],controller.state(),selection['LR_changes'])
            self.boundary();saved=s['folds']['FINAL']['checkpoint'];self.backend.open('FINAL',self.storage.checked(saved),seed=self.seed+303,expected_plan=self.plan_hash)
            try:
                path=self.root/'last_model.pt'
                if not path.exists():
                    self.storage.room(self.backend.weight_bytes,self.backend.reserve_bytes);weights=self.storage.write(path,'WEIGHTS',self.backend.save_weights,group='FINAL',update=selection['final_updates'])
                else:
                    require('last_model.pt' in self.storage.ledger['files'],'ADAPTIVE_ARTIFACT_CHANGED','Итоговые веса не зарегистрированы в этом запуске.')
                    weights=self.storage.ledger['files']['last_model.pt'];self.storage.checked(weights)
                card=dict(schema='compass.adaptive-model/1',model_kind=self.backend.model_kind,target=self.plan['target'],file=path.name,sha256=weights['sha256'],
                    epochs=selection['selected_epochs'],updates=selection['final_updates'],sections_per_epoch=50,fold_sections_per_epoch=25,
                    source_TRAIN=sources,CHECK_arrays_read=0,selection='FRESH_BASE_TWO_TRAIN_SELECTED_POLICY',selected_policy=selection,
                    protocol_sha256=protocol_identity(),input_manifest_sha256=self.plan['input_manifest_sha256'],dataset_sha256=self.plan['dataset_sha256'],
                    profile_sha256=self.plan['profile_sha256'],plan_sha256=self.plan_hash,runtime=self.plan['runtime'],base_model_sha256=self.plan['base_model_sha256'],
                    fresh_final_from_base=True,new_final_optimizer=True,new_final_sampler=True,inner_validation_scope='TRAIN_ONLY_NOT_INDEPENDENT_TEST',
                    quality_metrics=None,scientific_model_C=False,scientific_qualification=False)
                atomic_json(self.root/'model_manifest.json',card);self.storage.register(self.root/'model_manifest.json','MODEL_CARD',group='FINAL')
            finally:self.backend.close()
        self.boundary()
        result=dict(schema='compass.adaptive-result/1',operation='FINETUNE_ADAPTIVE',target=self.plan['target'],state='FINAL_MODEL_READY' if card else 'NO_INNER_GAIN',
            selection=selection,model=card,plan_sha256=self.plan_hash,controller=controller.state(),CHECK_arrays_read=0,quality_metrics=None,scientific_model_C=False)
        result.update(epochs_log.report_fields(self.state))
        atomic_json(self.root/'adaptive-report.json',result);descriptor=self.storage.register(self.root/'adaptive-report.json','RESULT',group='FINAL')
        s.update(phase='DONE',state='SUCCEEDED',result=descriptor);self.save()
        # Terminal decisions are already durable; retain no optimizer or inner weight copies.
        self.storage.release([r for r in list(self.storage.ledger['files'].values()) if r['kind']=='CHECKPOINT' or r['kind']=='WEIGHTS' and r.get('group')=='BEST_PAIR'],reason='VERIFIED_FINAL_OR_NO_GAIN_TERMINAL_RELEASE',replacement=descriptor)
        s['folds']={};s['checkpoint_history']={}
        if s.get('best_pair'):s['best_pair']['weights_released']=True;s['best_pair']['weights']={}
        self.save()
        self.emit('DONE' if card else 'NO_INNER_GAIN',selected_epochs=selection['selected_epochs'],stop_reason=selection['stop_reason'],update=selection['final_updates'],committed=selection['final_updates'],sections_per_epoch=50,completed=selection['final_updates'],total=selection['final_updates'],best_AP50=controller.best)
        return result
