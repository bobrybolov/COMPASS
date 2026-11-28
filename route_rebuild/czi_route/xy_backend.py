"""Full pinned CPSAM updates and independent acquired-XY predictions."""
import gc,time
from pathlib import Path
import numpy as np
from .core import MODEL_SHA256,file_hash,atomic_json
from .remote_contracts import digest,read_json,require
from .xy_protocol import RECIPE,PROFILE,sample
from .real_training_data import crop_section,checked_file

class FullBackend:
    kind='FULL_CPSAM_V2_REAL_XY'
    def __init__(self,base,data_dir,target,runtime,*,profile=None,boundary=lambda:None,progress=lambda **kw:None):
        self.base=Path(base);self.directory=Path(data_dir);self.data=read_json(self.directory/'dataset.json');self.target=target
        self.runtime=runtime;self.execution_profile=profile;self.boundary=boundary;self.progress=progress
        self.weight_bytes=self.base.stat().st_size;self.reserve_bytes=2*1024**3;self.model=self.optimizer=None;self.loaded_update=0
        require(file_hash(self.base)==MODEL_SHA256,'XY_BASE','Нужны исходные cpsam_v2.');self.weight_hash=MODEL_SHA256
    def identity(self):return dict(target=self.target,sources=self.data['sources'],input_sha256=self.data['input_sha256'],dataset_sha256=file_hash(self.directory/'dataset.json'),runtime=self.runtime)
    def checkpoint_bytes(self):return 3*self.weight_bytes+64*1024**2
    def _load(self,path,expected,training):
        if self.execution_profile:
            from .server.qualification import load_model
            model,actual=load_model(path,self.execution_profile,training=training,expected_sha256=expected)
            require(actual==self.runtime,'XY_RUNTIME_CHANGED','Изменился runtime.');return model
        from .full_cellpose import load_full_model
        return load_full_model(path,expected_sha256=expected,checkpointed=training)
    def open(self,fold,checkpoint,seed,plan_hash):
        import torch
        self.close();self.model=self._load(self.base,MODEL_SHA256,True);self.loaded_update=0;self.fold=fold
        self.weight_hash=MODEL_SHA256 if checkpoint is None else file_hash(Path(checkpoint))
        torch.manual_seed(seed)
        if self.model.device.type=='cuda':torch.cuda.manual_seed_all(seed)
        c=RECIPE['optimizer'];self.optimizer=torch.optim.AdamW(self.model.net.parameters(),lr=c['warmup_start_lr'],betas=tuple(c['betas']),eps=c['eps'],weight_decay=c['weight_decay'],foreach=False,fused=False)
        if checkpoint:
            state=torch.load(checkpoint,map_location=self.model.device,weights_only=True,mmap=True);m=state['metadata']
            require(m['plan_sha256']==plan_hash and m['fold']==fold and m['runtime']==self.runtime and m['seed']==seed,'XY_RESUME_IDENTITY','Checkpoint относится к другому XY плану/runtime.')
            self.model.net.load_state_dict(state['model']);self.optimizer.load_state_dict(state['optimizer']);torch.set_rng_state(state['cpu_rng'].cpu())
            if self.model.device.type=='cuda':torch.cuda.set_rng_state_all([v.cpu() for v in state['cuda_rng']])
            self.loaded_update=m['update'];del state
    def update(self,sources,update,seed,lr):
        from .server.training import update_model
        row,rng=sample(self.data['targets'][self.target],sources,seed,update);tile,selection=crop_section(self.directory,row,rng)
        result=update_model(self.model.net,self.optimizer,tile,lr,RECIPE['optimizer'],self.model.device)
        return dict(result,selection=selection)
    def save_checkpoint(self,path,metadata):
        import torch
        from .server.training import durable_torch_save
        self.optimizer.zero_grad(set_to_none=True)
        durable_torch_save(path,dict(metadata=metadata,model=self.model.net.state_dict(),optimizer=self.optimizer.state_dict(),cpu_rng=torch.get_rng_state(),cuda_rng=torch.cuda.get_rng_state_all() if self.model.device.type=='cuda' else []))
    def save_weights(self,path):
        from .server.training import durable_torch_save
        durable_torch_save(path,self.model.net.state_dict())
    def open_weights(self,path,expected):
        self.close();self.model=self._load(Path(path),expected,False);self.weight_hash=expected
    def prediction(self,image,folder,source,*,source_z=None,capture_logits=True,capture_fields=False):
        from .full_route_data import save_npz
        folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
        require(isinstance(source_z,list) and len(source_z)==len(image) and source_z==sorted(set(source_z)) and all(type(z) is int for z in source_z),'XY_PREDICTION_GRID','Нужны фактические source Z каждой XY плоскости.')
        binding=dict(weights=self.weight_hash,source=source,source_z=source_z,target=self.target,image_sha256=digest(dict(shape=list(image.shape),bytes_hash=__import__('hashlib').sha256(image.tobytes()).hexdigest())),profile_sha256=digest(PROFILE),runtime=self.runtime)
        pointer=folder/'binding.json'
        if pointer.exists():require(read_json(pointer)==binding,'XY_PREDICTION_CHANGED','Изменился frozen XY inference input.')
        else:atomic_json(pointer,binding)
        rows=[];self.model.net.eval()
        for i,plane in enumerate(image):
            self.boundary();path=folder/(f'z{i:03d}.npz');meta=path.with_suffix('.json')
            if meta.exists():
                commit=read_json(meta)
                require(commit['schema']=='compass.xy-plane-prediction/1' and commit['plane_index']==i and commit['source_z']==source_z[i]
                    and commit['binding_sha256']==digest(binding) and file_hash(path)==commit['sha256'],'XY_PREDICTION_CHANGED','Изменена сохранённая XY маска/плоскость.')
                with np.load(path,allow_pickle=False) as a:
                    labels=a['labels']
                    if capture_fields:require({'cellprob','flow'}<=set(a.files),'APPLICATION_FIELDS_MISSING','Сохранённая плоскость не содержит исходные logits/flows. Нужна новая generation, не реконструкция из масок.')
            else:
                raw=np.zeros((*plane.shape,3),np.float32);raw[...,0]=plane
                labels,flows,_=self.model.eval(raw,**PROFILE['inference']);labels=np.asarray(labels,np.uint32)
                require(labels.shape==plane.shape,'XY_PREDICTION_GRID','Cellpose вернул другую сетку.')
                # Cellpose returns [RGB, dP, cellprob]. Keep its native logits
                # for each target; cached labels without logits remain usable.
                payload=dict(labels=labels);extra={}
                if capture_logits or capture_fields:
                    cellprob=np.asarray(flows[2])
                    require(cellprob.dtype==np.float32 and cellprob.shape==plane.shape,'QC_CAPTURE_GRID','Cellpose вернул неверное поле cellprob.')
                    payload['cellprob']=cellprob
                    extra=dict(cellprob_threshold=PROFILE['inference']['cellprob_threshold'],cellprob_axes='YX',cellprob_dtype='float32')
                if capture_fields:
                    flow=np.asarray(flows[1]);require(flow.dtype==np.float32 and flow.shape==(2,*plane.shape) and np.isfinite(flow).all(),
                        'APPLICATION_FIELDS_GRID','Неверные исходные XY flows Cellpose.')
                    payload['flow']=flow;extra['flow_axes']='CYX'
                save_npz(path,payload);atomic_json(meta,dict(schema='compass.xy-plane-prediction/1',sha256=file_hash(path),binding_sha256=digest(binding),plane_index=i,source_z=source_z[i],target=self.target,axes='YX',dtype='uint32',scientific_qualification=False,**extra))
            require(labels.shape==plane.shape and labels.dtype==np.uint32,'XY_PREDICTION_GRID','Неверная XY маска.')
            rows.append(labels);self.progress(stage='XY_INFERENCE',target=self.target,source=source,completed=i+1,total=len(image))
        return np.stack(rows)
    def validation(self,source,folder):
        d=self.data['volumes'][self.target][source]
        with np.load(checked_file(self.directory,d),allow_pickle=False) as a:image,truth,support=[a[k] for k in ('image','labels','support')]
        from .xy_metrics import evaluate
        labels=self.prediction(image,folder,source,source_z=d['geometry']['source_z'],capture_logits=self.target=='488_soma');return evaluate(truth,labels,support,d['geometry']['spacing_zyx_um'][1:]),labels
    def close(self):
        self.optimizer=None;self.model=None;gc.collect()
        from .full_cellpose import trim_cpu_memory
        trim_cpu_memory()

class SyntheticBackend:
    """Analytical route fixture, explicitly incapable of producing real models."""
    kind='SYNTHETIC_XY_NOT_CPSAM'
    weight_bytes=1024;reserve_bytes=0
    def __init__(self,target,*,gain=True,delay=0.,boundary=lambda:None,progress=lambda **kw:None):
        self.target=target;self.gain=gain;self.delay=delay;self.boundary=boundary;self.progress=progress;self.loaded_update=0
        self.data=dict(sources=['SYNTH_XY_A','SYNTH_XY_B'],input_sha256=digest(dict(fixture='XY',target=target)))
        self.runtime=dict(device='cpu',dtype='float64',fixture='ANALYTICAL_NOT_CPSAM')
    def identity(self):return dict(target=self.target,sources=self.data['sources'],input_sha256=self.data['input_sha256'],dataset_sha256=digest(self.data),runtime=self.runtime)
    def checkpoint_bytes(self):return 4096
    def open(self,fold,checkpoint,seed,plan_hash):
        self.loaded_update=0;self.fold=fold;self.plan_hash=plan_hash;self.seed=seed
        if checkpoint:
            v=read_json(checkpoint);require(v['metadata']['plan_sha256']==plan_hash and v['metadata']['fold']==fold,'XY_RESUME_IDENTITY','Чужая SYN точка.');self.loaded_update=v['metadata']['update']
    def update(self,sources,update,seed,lr):
        if self.delay:time.sleep(self.delay)
        self.loaded_update=update+1;return dict(loss=1/(1+update),lr=lr,gradient_parameters=4,fixture=True)
    def save_checkpoint(self,path,metadata):atomic_json(path,dict(metadata=metadata,sampler_update=self.loaded_update,fixture=True))
    def save_weights(self,path):atomic_json(path,dict(update=self.loaded_update,gain=self.gain,fixture=True))
    def open_weights(self,path,expected):
        require(file_hash(Path(path))==expected,'XY_MODEL_CHANGED','Изменились SYN веса.');v=read_json(path);self.loaded_update=v['update'];self.gain=v['gain'];self.fold='FINAL'
    @staticmethod
    def phantom(source,target):
        z,y,x=np.indices((9,32,32));truth=np.zeros((9,32,32),np.uint32)
        truth[((y-10)**2+(x-10)**2<20)&(z>0)]=1
        truth[((y-23)**2+(x-22)**2<12)&(z>2)]=2
        return (truth>0).astype(np.float32),truth,np.ones(truth.shape,np.uint8)
    def prediction(self,image,folder,source,*,source_z=None):
        from .full_route_data import save_npz
        folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);_,truth,_=self.phantom(source,self.target)
        labels=truth.copy() if self.gain and self.loaded_update else np.zeros_like(truth)
        for i in range(9):
            self.boundary();path=folder/(f'z{i:03d}.npz');save_npz(path,dict(labels=labels[i]));atomic_json(path.with_suffix('.json'),dict(schema='compass.xy-plane-prediction/1',sha256=file_hash(path),fixture=True,plane_index=i,source_z=(source_z or list(range(9)))[i],target=self.target))
            self.progress(stage='XY_INFERENCE',target=self.target,source=source,completed=i+1,total=9)
        return labels
    def validation(self,source,folder):
        from .xy_metrics import evaluate
        image,truth,support=self.phantom(source,self.target);p=self.prediction(image,folder,source);return evaluate(truth,p,support),p
    def close(self):pass
