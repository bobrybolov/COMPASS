"""Pinned full Cellpose backend and an explicitly synthetic threshold executor."""
import gc
from pathlib import Path
import numpy as np
from .core import atomic_json,file_hash,MODEL_SHA256
from .remote_contracts import read_json,require
from .xy2d_protocol import recipe,sample

class SyntheticBackend:
    kind='SYNTHETIC_XY_THRESHOLD_NOT_CPSAM'
    def __init__(self,data_root,dataset,target,*,no_gain=False,**_):
        self.root=Path(data_root);self.data=dataset;self.target=target;self.no_gain=no_gain;self.weight_bytes=1024;self.reserve_bytes=0
        self.runtime=dict(backend=self.kind,device='cpu',full_CPSAM=False,AMP=False,dtype='float32')
    def open(self,checkpoint,seed,binding):
        self.theta=.5 if self.no_gain else 1.2;self.update_index=0;self.binding=binding
        if checkpoint:
            s=read_json(checkpoint);require(s['binding']==binding,'XY2D_RESUME','Другой SYN checkpoint.');self.theta=s['theta'];self.update_index=s['update']
    def update(self,sources,step,seed,rate):
        row,_=sample(self.data['targets'][self.target],sources,seed,step)
        with np.load(self.root/row['file'],allow_pickle=False) as f:image,labels=f['image'],f['labels']
        if labels.any() and (labels==0).any():
            optimal=(float(np.median(image[labels>0]))+float(np.median(image[labels==0])))/2
            loss=(self.theta-optimal)**2
            if not self.no_gain:self.theta-=min(.2,rate*6000)*2*(self.theta-optimal)
        else:loss=0.
        self.update_index=step+1;return dict(loss=float(loss),lr=rate)
    def predict(self,image,profile,progress=lambda **kw:None,boundary=lambda:None):
        from scipy.ndimage import label
        from .sections import COMPONENT_CONNECTIVITY
        out=np.zeros(image.shape,np.uint32)
        for i,plane in enumerate(image):
            boundary();out[i]=label(plane>self.theta,structure=COMPONENT_CONNECTIVITY)[0]
            progress(stage='APPLY_XY',completed=i+1,total=len(image))
        return out
    def save(self,path,metadata):atomic_json(path,dict(binding=self.binding,theta=self.theta,update=self.update_index,metadata=metadata))
    def weights(self,path):atomic_json(path,dict(schema='compass.xy2d-synthetic-weights/1',theta=self.theta,model_kind=self.kind))
    def load_weights(self,path):self.theta=read_json(path)['theta']
    def checkpoint_bytes(self):return 4096
    def close(self):pass

class FullBackend:
    kind='FULL_CPSAM_V2_REAL_XY2D'
    def __init__(self,data_root,dataset,target,*,base,execution_profile=None,**_):
        self.root=Path(data_root);self.data=dataset;self.target=target;self.base=Path(base);self.execution_profile=execution_profile
        require(file_hash(self.base)==MODEL_SHA256,'BASE_MODEL_HASH','Нужны исходные закреплённые cpsam_v2.')
        self.weight_bytes=self.base.stat().st_size;self.reserve_bytes=2*1024**3;self.model=None;self.optimizer=None
        if execution_profile:
            from .server.qualification import runtime_inventory
            self.runtime=runtime_inventory(execution_profile)
        else:
            from .full_cellpose import runtime_check
            self.runtime=runtime_check(threads=2)
    def _load(self,path,expected,training):
        if self.execution_profile:
            from .server.qualification import load_model
            m,r=load_model(path,self.execution_profile,training=training,expected_sha256=expected);return m
        from .full_cellpose import load_full_model
        return load_full_model(path,expected_sha256=expected,checkpointed=training)
    def open(self,checkpoint,seed,binding):
        import torch
        self.close();self.binding=binding;self.update_index=0;torch.manual_seed(seed)
        self.model=self._load(self.base,MODEL_SHA256,True);cfg=recipe()['optimizer']
        if self.model.device.type=='cuda':torch.cuda.manual_seed_all(seed)
        self.optimizer=torch.optim.AdamW(self.model.net.parameters(),lr=cfg['warmup_start_lr'],betas=tuple(cfg['betas']),eps=cfg['eps'],weight_decay=cfg['weight_decay'],foreach=False,fused=False)
        if checkpoint:
            s=torch.load(checkpoint,map_location=self.model.device,weights_only=True,mmap=True)
            require(s['binding']==binding and s['runtime']==self.runtime,'XY2D_RESUME','Full checkpoint относится к другому плану/runtime.')
            self.model.net.load_state_dict(s['model']);self.optimizer.load_state_dict(s['optimizer']);torch.set_rng_state(s['CPU_RNG'].cpu())
            if self.model.device.type=='cuda':torch.cuda.set_rng_state_all(s['CUDA_RNG'])
            self.update_index=s['update'];del s
    def update(self,sources,step,seed,rate):
        from .real_training_data import crop_section
        from .server.training import update_model
        row,rng=sample(self.data['targets'][self.target],sources,seed,step);tile,choice=crop_section(self.root,row,rng)
        value=update_model(self.model.net,self.optimizer,tile,rate,recipe()['optimizer'],self.model.device);self.update_index=step+1
        return dict(value,selection=choice)
    def save(self,path,metadata):
        import torch
        from .server.training import durable_torch_save
        self.optimizer.zero_grad(set_to_none=True)
        durable_torch_save(path,dict(schema='compass.xy2d-full-state/1',binding=self.binding,runtime=self.runtime,update=self.update_index,
            metadata=metadata,model=self.model.net.state_dict(),optimizer=self.optimizer.state_dict(),CPU_RNG=torch.get_rng_state(),
            CUDA_RNG=torch.cuda.get_rng_state_all() if self.model.device.type=='cuda' else []))
    def weights(self,path):
        from .server.training import durable_torch_save
        durable_torch_save(path,self.model.net.state_dict())
    def load_weights(self,path):
        self.close();self.model=self._load(path,file_hash(Path(path)),False)
    def predict(self,image,profile,progress=lambda **kw:None,boundary=lambda:None):
        require(image.ndim==3 and image.dtype==np.float32 and np.isfinite(image).all(),'XY2D_IMAGE','Нужен конечный ZYX float32 вход.')
        import torch
        labels=np.zeros(image.shape,np.uint32);self.model.net.eval()
        for i,plane in enumerate(image):
            boundary();rgb=np.zeros((*plane.shape,3),np.float32);rgb[...,0]=plane
            with torch.no_grad():out=self.model.eval(rgb,**profile)[0]
            require(out.shape==plane.shape and out.dtype.kind in 'ui','XY2D_LABELS','Неверный 2D output.')
            labels[i]=out;progress(stage='APPLY_XY',completed=i+1,total=len(image))
        return labels
    def checkpoint_bytes(self):return 3*self.weight_bytes+64*1024**2
    def close(self):
        self.model=None;self.optimizer=None;gc.collect()
        import torch
        if torch.cuda.is_available():torch.cuda.empty_cache()
        else:
            from .full_cellpose import trim_cpu_memory
            trim_cpu_memory()
