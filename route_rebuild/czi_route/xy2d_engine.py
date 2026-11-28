"""One XY-only target: fixed100 or paired TRAIN selection and fresh final."""
from pathlib import Path
import time
import numpy as np
from .core import atomic_json,file_hash,identity
from .remote_contracts import read_json,require
from .adaptive_storage import OwnedArtifacts,StoragePressure
from .server.control import Boundary
from .xy2d_protocol import FIXED,ADAPTIVE,Controller,recipe,protocol_hash,lr

class Engine:
    def __init__(self,root,plan,backend,*,intent=lambda:None,progress=lambda **kw:None):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=True);self.plan=plan;self.backend=backend;self.intent=intent;self.progress=progress
        self.hash=identity(plan);self.storage=OwnedArtifacts(self.root,self.hash)
        p=self.root/'plan.json'
        if p.exists():require(read_json(p)==plan,'XY2D_PLAN_CHANGED','Нужен исходный план XY2D.')
        else:atomic_json(p,plan)
        p=self.root/'state.json'
        self.state=read_json(p) if p.exists() else dict(schema='compass.xy2d-engine-state/1',plan_sha256=self.hash,
            phase='PENDING',folds={},validations={},baseline={},controller=None,selection=None,result=None)
        require(self.state['plan_sha256']==self.hash and plan['protocol_sha256']==protocol_hash(),'XY2D_PLAN_CHANGED','Изменился XY2D план/протокол.')
    def save(self):atomic_json(self.root/'state.json',self.state)
    def boundary(self):
        value=self.intent()
        if value:raise Boundary(value)
    def emit(self,**value):
        self.progress(target=self.plan['target'],mode=self.plan['mode'],dimension='ACQUIRED_XY_2D',phase=self.state['phase'],epoch_limit=100,**value)
    def seed(self,fold):return self.plan['seed']+{'A_to_B':101,'B_to_A':202,'FINAL':303,'BASE':0}[fold]
    def binding(self,fold):return dict(plan_sha256=self.hash,fold=fold,runtime=self.plan['runtime'])
    def checkpoint(self,fold,step,controller):
        path=self.storage.unique('states/'+fold,'state.pt')
        self.storage.room(self.backend.checkpoint_bytes(),self.backend.reserve_bytes)
        row=self.storage.write(path,'CHECKPOINT',lambda p:self.backend.save(p,dict(fold=fold,update=step,controller=controller,
            sampler='HASH_EPOCH_UPDATE_SOURCE_PASSES',seed=self.seed(fold))),group=fold,update=step)
        self.state['folds'][fold]=dict(update=step,checkpoint=row);self.save()
        self.storage.retain('CHECKPOINT',fold,2,protected=[v['checkpoint']['file'] for v in self.state['folds'].values()],replacement=row)
        self.emit(stage='CHECKPOINT_SAVED',fold=fold,update=step,committed=step,sections_per_epoch=18 if fold=='FINAL' else 9)
    def train(self,fold,sources,end,changes=(),controller=None):
        saved=self.state['folds'].get(fold);start=saved['update'] if saved else 0
        require(start<=end,'XY2D_EXPOSURE','Сохранённая доза больше выбранной.')
        if start==end:return
        descriptor=saved['checkpoint'] if saved else None
        path=self.storage.checked(descriptor) if descriptor else None
        if descriptor:self.storage.protected.add(descriptor['file'])
        self.backend.open(path,self.seed(fold),self.binding(fold));step=start;committed=start;n=9*len(sources)
        require(self.backend.update_index==start,'XY2D_RESUME','Счётчик полного checkpoint не совпал с sampler.')
        self.state['phase']='FINAL' if fold=='FINAL' else 'INNER';self.save()
        try:
            while step<end:
                if self.intent():
                    if step!=committed:self.checkpoint(fold,step,controller)
                    self.boundary()
                self.storage.room(0,self.backend.reserve_bytes)
                detail=self.backend.update(sources,step,self.seed(fold),lr(step,n,changes));step+=1
                self.emit(stage='TRAIN_XY',fold=fold,update=step,completed=step,total=end,sections_per_epoch=n,committed=committed,**detail)
                if step==1 or step%(10*n)==0 or step==end:self.checkpoint(fold,step,controller);committed=step
        finally:
            self.backend.close()
            if descriptor:self.storage.protected.discard(descriptor['file'])
    def validate(self,name,fold,source,checkpoint=None):
        if name in self.state['validations']:
            row=self.state['validations'][name];return read_json(self.storage.checked(row))
        self.boundary();self.state['phase']='BASELINE' if fold=='BASE' else 'VALIDATE_PAIR';self.save()
        self.backend.open(self.storage.checked(checkpoint) if checkpoint else None,self.seed(fold),self.binding(fold))
        try:
            descriptor=self.backend.data['volumes'][self.plan['target']][source]
            path=self.backend.root/descriptor['file'];require(file_hash(path)==descriptor['sha256'],'XY2D_DATA_CHANGED','Изменился TRAIN validation volume.')
            with np.load(path,allow_pickle=False) as f:image,truth,support=[f[k] for k in ('image','labels','support')]
            def update(**kw):self.emit(validation_source=source,fold=fold,**kw)
            predicted=self.backend.predict(image,recipe()['inference'],update,self.boundary)
            from .xy2d_metrics import evaluate
            value=evaluate(truth,predicted,support,descriptor['source_z'],descriptor['spacing_zyx_um'][1:])
            value.update(source=source,fold=fold,checkpoint_sha256=checkpoint['sha256'] if checkpoint else self.plan['base_sha256'])
            path=self.root/'metrics'/(name+'.json');atomic_json(path,value)
            row=self.storage.register(path,'METRIC',group=name);self.state['validations'][name]=row;self.save();return value
        finally:self.backend.close()
    def run(self):
        s=self.state;sources=self.plan['sources']
        if s['result']:return read_json(self.storage.checked(s['result']))
        if self.plan['mode']==FIXED:
            selection=dict(state='SELECTED',selected_epochs=100,final_updates=1800,fold_updates=None,
                           LR_changes=[],selection='LAST_AFTER_EPOCH_100',CHECK_arrays_read=0)
        elif not s['selection']:
            for source in sources:
                if source not in s['baseline']:s['baseline'][source]=self.validate('baseline-'+source,'BASE',source);self.save()
            c=Controller.restore(s['controller']) if s['controller'] else Controller(sources,s['baseline'])
            while c.state=='RUNNING':
                epoch=(c.events[-1]['epoch'] if c.events else 0)+10
                for fold,source in zip(('A_to_B','B_to_A'),sources):self.train(fold,[source],epoch*9,c.changes,c.snapshot())
                values={}
                for fold,a,b in [('A_to_B',*sources),('B_to_A',*reversed(sources))]:
                    cp=s['folds'][fold]['checkpoint'];values[b]=self.validate(f'{epoch:03d}-'+fold,fold,b,cp)
                event=c.observe(epoch,values);s['controller']=c.snapshot();self.save()
                atomic_json(self.root/'metrics'/('pair-'+str(epoch)+'.json'),event)
                self.emit(stage='VALIDATE_PAIR',epoch=epoch,last_AP50=event['score'],best_AP50=c.best,stop_reason=c.state)
            selection=c.selection()
        else:selection=s['selection']
        s['selection']=selection;self.save();atomic_json(self.root/'selection.json',selection)
        selected=self.storage.register(self.root/'selection.json','SELECTION',group='FINAL')
        # Inner AdamW states are not inherited by the new two-TRAIN final.
        inner=[r for r in list(self.storage.ledger['files'].values()) if r['kind']=='CHECKPOINT' and r.get('group')!='FINAL']
        if inner:self.storage.release(inner,reason='VERIFIED_XY_SELECTION_NEW_FINAL',replacement=selected)
        s['folds']={k:v for k,v in s['folds'].items() if k=='FINAL'};self.save();card=None
        if selection['state']=='SELECTED':
            self.train('FINAL',sources,selection['final_updates'],selection['LR_changes'])
            self.boundary();saved=s['folds']['FINAL']['checkpoint'];self.backend.open(self.storage.checked(saved),self.seed('FINAL'),self.binding('FINAL'))
            try:
                path=self.root/'last_model.pt'
                if not path.exists():
                    self.storage.room(self.backend.weight_bytes,self.backend.reserve_bytes)
                    row=self.storage.write(path,'WEIGHTS',self.backend.weights,group='FINAL',update=selection['final_updates'])
                else:
                    row=self.storage.ledger['files'].get('last_model.pt');require(row,'XY2D_MODEL_UNCOMMITTED','Весам нет commit.');self.storage.checked(row)
                card=dict(schema='compass.xy2d-model/1',model_kind=self.backend.kind,dimension='ACQUIRED_XY_2D',mode=self.plan['mode'],
                    target=self.plan['target'],file='last_model.pt',sha256=row['sha256'],source_TRAIN=sources,
                    epochs=selection['selected_epochs'],updates=selection['final_updates'],sections_per_epoch=18,
                    protocol_sha256=protocol_hash(),profile_sha256=identity(recipe()['inference']),plan_sha256=self.hash,
                    dataset_sha256=self.plan['dataset_sha256'],input_manifest_sha256=self.plan['input_manifest_sha256'],
                    base_sha256=self.plan['base_sha256'],runtime=self.plan['runtime'],selection=selection,
                    fresh_final_from_base=True,CHECK_arrays_read=0,scientific_model_C=False,scientific_qualification=False)
                atomic_json(self.root/'model_manifest.json',card)
            finally:self.backend.close()
        result=dict(schema='compass.xy2d-training-result/1',state='FINAL_MODEL_READY' if card else 'NO_INNER_GAIN',
                    target=self.plan['target'],mode=self.plan['mode'],selection=selection,model=card,
                    protocol_sha256=protocol_hash(),plan_sha256=self.hash,environment_kind=self.plan['environment_kind'],
                    CHECK_arrays_read=0,scientific_qualification=False)
        path=self.root/'training-report.json';atomic_json(path,result);s['result']=self.storage.register(path,'RESULT',group='FINAL')
        s['phase']='COMPLETE';self.save();self.emit(stage='COMPLETE',selected_epochs=selection['selected_epochs']);return result
