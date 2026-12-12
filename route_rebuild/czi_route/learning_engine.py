"""Durable candidate selection and fresh final training for one channel."""
from pathlib import Path

import numpy as np

from .core import atomic_json, file_hash
from .remote_contracts import read_json, digest, require
from . import learning_epoch_history as epochs_log
from .adaptive_storage import OwnedArtifacts
from .server.control import Boundary
from .learning_protocol import RECIPE, Controller, aggregate, dose, learning_rate, seed, choose
from .learning_backend import profile
from .learning_models import SCHEMA, accept
from . import experiment_manager as E


class Engine:
    def __init__(self, root, plan, target, factory, *, intent=lambda:None, progress=lambda **kw:None):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True);self.plan=plan;self.target=target
        self.pool_root=self.root.parents[1]/'pool';self.factory=factory;self.intent=intent;self.progress=progress
        self.sources={s['id']:s for s in plan['sources'] if s['target']==target};self.plan_hash=digest(plan)
        self.recipe=plan['recipe']
        self.calibration=None
        if plan.get('route_execution_contract'):
            from .learning_route_calibration import verify_target
            self.calibration=verify_target(self.root.parents[1]/'calibration'/(target+'.json'),plan,target)
        self.storage=OwnedArtifacts(self.root,self.plan_hash)
        path=self.root/'state.json'
        self.state=read_json(path) if path.exists() else dict(schema='compass.learning-state/1',plan_sha256=self.plan_hash,target=target,
                phase='PENDING',stages={},candidates={},evaluations={},selection=None,result=None)
        require(self.state['plan_sha256']==self.plan_hash and self.state['target']==target,'LEARNING_STATE_CHANGED','Чужое состояние канала.')
        for row in list(self.storage.ledger['files'].values()):self.storage.checked(row)
        if self.calibration is not None:
            for stage,st in self.state['stages'].items():
                self.checkpoint_event(stage,st['update'],st['checkpoint'])
        self.save()

    def save(self):atomic_json(self.root/'state.json',self.state)

    def boundary(self):
        value=self.intent()
        if value:raise Boundary(value)

    def retire_stages(self, prefix):
        names=[s for s in self.state['stages'] if s.startswith(prefix)]
        self.state['stages']={s:v for s,v in self.state['stages'].items() if s not in names};self.save()
        rows=[r for r in list(self.storage.ledger['files'].values()) if r['kind']=='CHECKPOINT' and r.get('group') in names]
        if rows:self.storage.release(rows,reason='DURABLE_SELECTION_FRESH_FINAL_OR_NEXT_CANDIDATE')

    def emit(self,stage,**kwargs):self.progress(stage=stage,target=self.target,**kwargs)

    def checkpoint(self,backend,stage,update,seed_,total):
        self.storage.room(backend.checkpoint_bytes(),backend.reserve_bytes)
        metadata=dict(schema='compass.learning-full-state/1',plan_sha256=self.plan_hash,fold=stage,update=update,
                seed=seed_,runtime=backend.runtime,initial_sha256=backend.initial_sha256,
                sampler=self.recipe.get('sampler','EQUAL_N_THEN_TRAIN_THEN_SECTION_V1'),controller=self.state['candidates'])
        if self.plan['schema'].endswith('/2'):metadata['recipe_sha256']=self.plan['recipe_sha256']
        row=self.storage.write(self.storage.unique('states/'+stage,'state.pt'),'CHECKPOINT',lambda p:backend.save_checkpoint(p,metadata),group=stage,update=update)
        self.state['stages'][stage]=dict(update=update,checkpoint=row);self.save()
        if self.plan['schema'].endswith('/2'):self.checkpoint_event(stage,update,row)
        self.storage.retain('CHECKPOINT',stage,2,protected=[s['checkpoint']['file'] for s in self.state['stages'].values()],replacement=row)
        self.emit('CHECKPOINT_SAVED',fold=stage,update=update,total=total,checkpoint_sha256=row['sha256'])

    def checkpoint_event(self,stage,update,row):
        # Reconstruct a lost event after the checkpoint/state atomic write.
        event=dict(stage=stage,update=update,sha256=row['sha256'],file=row['file'],plan_sha256=self.plan_hash)
        path=self.root/'checkpoint-history'/(stage+'-'+str(update)+'-'+row['sha256']+'.json')
        if path.exists():require(read_json(path)==event,'LEARNING_RESUME_IDENTITY','Full-state относится к другим весам/плану/runtime.')
        else:atomic_json(path,event)

    def train(self, backend, stage, sources, epochs, changes):
        n=dose([self.sources[s] for s in sources],self.plan['route'],recipe=self.recipe)['updates_per_epoch'];end=n*epochs
        old=self.state['stages'].get(stage);start=old['update'] if old else 0
        require(start<=end,'LEARNING_RESUME_DOSE','Checkpoint превышает закреплённую дозу.')
        if start==end:return
        initial_seed=seed(self.plan['seed'],self.target,stage)
        backend.open(stage,self.storage.checked(old['checkpoint']) if old else None,initial_seed,self.plan_hash)
        require(backend.loaded_update==start,'LEARNING_RESUME_DOSE','Не совпал sampler/full-state update.')
        step=saved=start
        try:
            while step<end:
                if self.intent():
                    if saved!=step:self.checkpoint(backend,stage,step,initial_seed,end)
                    self.boundary()
                self.storage.room(backend.checkpoint_bytes(),backend.reserve_bytes)
                lr=learning_rate(step,n,changes,recipe=self.recipe);detail=backend.update(sources,step,initial_seed,lr);step+=1
                self.emit('FINAL' if stage=='FINAL' else 'INNER',fold=stage,update=step,total=end,epoch=step/n,
                          epochs=epochs,updates_per_epoch=n,committed=saved,**detail)
                epochs_log.record(self.state,stage,step,n,lr,detail.get('loss'))
                if step%(10*n)==0 or step==end:
                    self.checkpoint(backend,stage,step,initial_seed,end);saved=step
        finally:backend.close()

    def inference(self,fit,validation=()):
        if self.calibration is None:
            return profile(self.pool_root,[self.sources[s] for s in fit],self.plan['route'])
        rows=[self.calibration['final'],*self.calibration['folds'].values()]
        candidates=[p for p in rows if p['fit']==list(fit) and p['validation']==list(validation)]
        require(len(candidates)==1 and digest(candidates[0]['profile'])==candidates[0]['profile_sha256'],
                'LEARNING_CALIBRATION_CHANGED','Калибровка относится к другому плану или каналу.')
        return candidates[0]['profile']

    def evidence(self):
        result=epochs_log.report_fields(self.state)
        if self.calibration is not None:
            from .learning_route_calibration import verify_target
            actual=verify_target(self.root.parents[1]/'calibration'/(self.target+'.json'),self.plan,self.target)
            require(actual==self.calibration,'LEARNING_CALIBRATION_CHANGED','Калибровка относится к другому плану или каналу.')
            counts={}
            for row in result['epoch_history']:
                counts[row['fold']]=counts.get(row['fold'],0)+row['updates_observed']
            history=[]
            for path in sorted((self.root/'checkpoint-history').glob('*.json')):
                event=read_json(path)
                require(event['plan_sha256']==self.plan_hash,'LEARNING_RESUME_IDENTITY','Full-state относится к другим весам/плану/runtime.')
                history.append(dict(event,retained=event['file'] in self.storage.ledger['files']))
            result.update(calibration_sha256=self.calibration['id'],actual_dose=dict(by_stage=counts,
                search=sum(u for stage,u in counts.items() if stage!='FINAL'),final=counts.get('FINAL',0),total=sum(counts.values())),
                checkpoint_history=history)
        return result

    def evaluation(self, backend, key, validation, fit, *, checkpoint=None, stage=None):
        previous=self.state['evaluations'].get(key)
        if previous:
            value=read_json(self.storage.checked(previous['report']))
            for row in value['masks'].values():self.storage.checked(row)
            require(value['profile']==self.inference(fit,validation) if self.calibration is not None else True,
                    'LEARNING_CALIBRATION_CHANGED','Калибровка относится к другому плану или каналу.')
            return value['metrics']
        self.boundary();inference=self.inference(fit,validation)
        if checkpoint:
            backend.open(stage,self.storage.checked(checkpoint),seed(self.plan['seed'],self.target,stage),self.plan_hash)
        else:backend.open_weights(backend.base,backend.initial_sha256)
        backend.inference_profile=inference
        try:
            metrics={};masks={}
            for source_id in validation:
                self.boundary();source=self.sources[source_id]
                value,mask=backend.predict_source(source,self.root/'inference'/key/source_id)
                require(value and (self.recipe.get('metric_policy') or value['positive_instances']>0) and all(type(value.get(k)) in (float,int) and np.isfinite(value[k]) for k in ('AP50','AP75')),
                        'LEARNING_VALIDATION_INCOMPLETE','Пустая GT или отсутствующая оценка не допускается к TRAIN-подбору.')
                metrics[source_id]=value
                from .full_route_data import save_npz
                masks[source_id]=self.storage.write(self.storage.unique('validation-masks',source_id+'.npz'),'MASK',
                        lambda p,m=mask:save_npz(p,dict(labels=np.asarray(m,np.uint32))),group=key)
                self.emit('TRAIN_VALIDATION',candidate=key,source=source_id,AP50=value['AP50'],AP75=value['AP75'])
            report=dict(metrics=metrics,masks=masks,profile=inference,profile_sha256=digest(inference),CHECK_used=False)
            row=self.storage.write(self.storage.unique('metrics',key+'.json'),'METRIC',lambda p:atomic_json(p,report),group=key)
            self.state['evaluations'][key]=dict(report=row);self.save();return metrics
        finally:backend.close()

    def candidate(self, index):
        item=self.plan['initializations'][self.target][index];backend=self.factory(item);key=str(index)
        old=self.state['candidates'].get(key)
        if old and old.get('selection'):return old['selection']
        needs_validation=self.plan['mode']=='ADAPTIVE' or len(self.plan['initializations'][self.target])>1
        if not needs_validation:
            result=dict(state='FIXED_DOSE',selected_epochs=100,score=None,LR_changes=[],CHECK_used=False)
            self.state['candidates'][key]=dict(selection=result);self.save();return result
        folds=self.plan['folds'][self.target];baseline={}
        for fold in folds:
            baseline.update(self.evaluation(backend,'C'+key+'-BASE-'+fold['id'],fold['validation'],fold['fit']))
        val_sources=[self.sources[s] for f in folds for s in f['validation']]
        base_score=aggregate(baseline,val_sources)
        controller=Controller.restore(old['controller'],baseline,recipe=self.recipe) if old and old.get('controller') else Controller(base_score,fixed=self.plan['mode']=='FIXED_100',recipe=self.recipe)
        while controller.state=='RUNNING':
            epoch=(controller.events[-1]['epoch'] if controller.events else 0)+10
            self.state['phase']='INNER';self.save();observed={}
            for fold in folds:
                stage='C'+key+'-'+fold['id']
                self.train(backend,stage,fold['fit'],epoch,controller.changes)
                observed.update(self.evaluation(backend,stage+'-E'+str(epoch),fold['validation'],fold['fit'],
                                                checkpoint=self.state['stages'][stage]['checkpoint'],stage=stage))
            event=controller.observe(epoch,aggregate(observed,val_sources),observed,baseline)
            self.state['candidates'][key]=dict(controller=controller.export(),baseline_individual=baseline);self.save()
            self.emit('TRAIN_SELECTION',candidate=index,epoch=epoch,AP50=event['score'],AP75=event['AP75'],admissible=event['admissible'],stop_reason=controller.state)
        result=controller.selection();self.state['candidates'][key]['selection']=result;self.save()
        if self.calibration is None or result['selected_epochs'] is not None or len(self.plan['initializations'][self.target])>1:
            self.retire_stages('C'+key+'-')
        return result

    def run(self):
        if self.state.get('result'):
            result=read_json(self.storage.checked(self.state['result']))
            require(read_json(self.root/'training-report.json')==result,'LEARNING_MODEL_REPORT','Нет связанного отчёта финального обучения.')
            return result
        selections={str(i):self.candidate(i) for i in range(len(self.plan['initializations'][self.target]))}
        selection=choose(selections,self.plan['initializations'][self.target])
        if selection is None:
            result=dict(state='NO_INNER_GAIN',model=None,candidates=selections,candidate_evidence=self.state['candidates'],plan_sha256=self.plan_hash,CHECK_used=False)
            result.update(self.evidence())
            atomic_json(self.root/'training-report.json',result)
            row=self.storage.write(self.storage.unique('results','result.json'),'RESULT',lambda p:atomic_json(p,result))
            self.state.update(phase='COMPLETE',result=row);self.save();self.emit('NO_INNER_GAIN');return result
        index=selection['selected_candidate'];chosen=selections[str(index)]
        if self.state['selection'] is not None:require(self.state['selection']==selection,'LEARNING_SELECTION_CHANGED','Изменился выбор до финального обучения.')
        self.state.update(selection=selection,phase='FINAL');self.save();atomic_json(self.root/'selection.json',selection)
        initial=self.plan['initializations'][self.target][index];backend=self.factory(initial)
        self.train(backend,'FINAL',list(self.sources),chosen['selected_epochs'],chosen['LR_changes'])
        final=self.state['stages']['FINAL']['checkpoint']
        backend.open('FINAL',self.storage.checked(final),seed(self.plan['seed'],self.target,'FINAL'),self.plan_hash)
        try:
            output=self.root/'last_model.pt'
            if not output.exists():self.storage.write(output,'WEIGHTS',backend.save_weights,group='FINAL')
            else:
                rows=[r for r in self.storage.ledger['files'].values() if r['file']=='last_model.pt']
                require(len(rows)==1,'LEARNING_MODEL_UNCOMMITTED','Нет verified final weights.');self.storage.checked(rows[0])
        finally:backend.close()
        output.chmod(0o444)
        inference=self.inference(list(self.sources))
        atomic_json(self.root/'inference-profile.json',inference)
        fitted_bio=sorted({s['biological_unit_id'] for s in self.sources.values()})
        exposure=dict(source_identities=sorted({s['native_identity'] for s in self.sources.values()}),biological_units=fitted_bio,history_known=initial['ancestry']['history_known'])
        card=dict(schema=SCHEMA,experiment_id=self.plan['experiment_id'],run_id=self.plan['run_id'],target=self.target,
                  route=self.plan['route'],data_environment=self.plan['data_environment'],model_engine=self.plan['model_engine'],model_kind=backend.kind,
                  plan_sha256=self.plan_hash,recipe_sha256=digest(self.recipe),selected_candidate=index,epochs=chosen['selected_epochs'],
                  dose=dose(list(self.sources.values()),self.plan['route'],recipe=self.recipe),updates=chosen['selected_epochs']*dose(list(self.sources.values()),self.plan['route'],recipe=self.recipe)['updates_per_epoch'],
                  base_root_sha256=self.recipe['root_base_sha256'],initialization_sha256=initial['weights']['sha256'],parent_model_id=initial['model_id'],
                  selection_model_ids=[i['model_id'] for i in self.plan['initializations'][self.target] if i['model_id']],
                  trained_biological_units=sorted(set(fitted_bio)|set(initial['trained_biological_units'])),exposure=exposure,
                  source_TRAIN=sorted(self.sources),inference_profile_sha256=digest(inference),runtime=backend.runtime,
                  fresh_final_from_declared_initial=True,new_final_optimizer=True,CHECK_used_for_selection=False,
                  scientific_qualification=False,file='last_model.pt',sha256=file_hash(output))
        result=dict(state='FINAL_MODEL_READY',plan_sha256=self.plan_hash,selection=selection,model=card,candidate_evidence=self.state['candidates'])
        result.update(self.evidence())
        atomic_json(self.root/'model-card.json',card);atomic_json(self.root/'training-report.json',result)
        atomic_json(self.root/'model-commit.json',dict(card_sha256=file_hash(self.root/'model-card.json'),plan_sha256=self.plan_hash,weights_sha256=card['sha256']))
        accept(self.root,self.plan)
        row=self.storage.write(self.storage.unique('results','result.json'),'RESULT',lambda p:atomic_json(p,result))
        self.state.update(phase='COMPLETE',result=row);self.save();self.emit('FINAL_MODEL_READY',model_sha256=card['sha256'],epoch=card['epochs'])
        return result
