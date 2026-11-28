"""Full pinned CPSAM/AdamW backend; no CHECK loader, no implicit CPU/GPU switch."""
import gc,shutil
from pathlib import Path
import numpy as np
from .core import MODEL_SHA256,file_hash
from .remote_contracts import digest,read_json,require
from .adaptive_protocol import sample_for_update,protocol
from .real_training_data import checked_file,crop_section
from .adaptive_metrics import evaluate

class FullBackend:
    model_kind='FULL_CPSAM_V2_REAL_ADAPTIVE'
    def __init__(self,base,dataset_dir,validation_dir,profile,target,*,runtime,execution_profile=None,boundary=lambda:None,progress=lambda **kw:None,reserve_bytes=2*1024**3):
        self.base=Path(base);require(file_hash(self.base)==MODEL_SHA256,'BASE_MODEL_HASH','Неверные исходные веса CPSAM.')
        self.data_dir=Path(dataset_dir);self.data=read_json(self.data_dir/'dataset.json');self.validation_dir=Path(validation_dir);self.validation=read_json(self.validation_dir/'validation-data.json')
        self.profile=profile;self.target=target;self.runtime=runtime;self.execution_profile=execution_profile;self.boundary=boundary;self.progress=progress
        self.cache_bytes=sum(p.stat().st_size for p in {*(self.data_dir/r['file'] for rows in self.data['targets'].values() for r in rows),*(self.validation_dir/r['file'] for rows in self.validation['targets'].values() for r in rows.values())});self.weight_bytes=self.base.stat().st_size;self.reserve_bytes=reserve_bytes;self.model=None;self.optimizer=None;self.loaded_state=None
        require(self.validation['profile_sha256']==digest(profile) and self.validation['input_manifest_sha256']==self.data['input_manifest_sha256'],'ADAPTIVE_DATA_BINDING','Валидация относится к другим TRAIN.')
    def identity(self):return dict(target=self.target,sources=self.validation['sources'],source_role='TRAIN',input_manifest_sha256=self.data['input_manifest_sha256'],
        dataset_sha256=file_hash(self.data_dir/'dataset.json'),validation_data_sha256=file_hash(self.validation_dir/'validation-data.json'),profile_sha256=digest(self.profile),base_model_sha256=MODEL_SHA256,runtime=self.runtime,environment_kind='REAL')
    def checkpoint_bytes(self):return 3*self.weight_bytes+64*1024**2
    def open(self,fold,checkpoint,*,seed,expected_plan):
        import torch
        self.close();self.fold=fold;self.expected_plan=expected_plan;self.root_checkpoint=checkpoint;self.loaded_update=0
        if self.execution_profile:
            from .server.qualification import load_model
            self.model,actual=load_model(self.base,self.execution_profile,training=True)
            require(actual==self.runtime,'GPU_RUNTIME_CHANGED','Изменился runtime адаптивного обучения.')
        else:
            from .full_cellpose import load_full_model
            self.model=load_full_model(self.base,checkpointed=True)
        torch.manual_seed(seed)
        if self.model.device.type=='cuda':torch.cuda.manual_seed_all(seed)
        cfg=protocol()['optimizer'];self.optimizer=torch.optim.AdamW(self.model.net.parameters(),lr=cfg['warmup_start_lr'],betas=tuple(cfg['betas']),eps=cfg['eps'],weight_decay=cfg['weight_decay'],foreach=False,fused=False)
        if checkpoint:
            state=torch.load(checkpoint,map_location=self.model.device,weights_only=True,mmap=True);meta=state['metadata']
            require(meta['schema']=='compass.adaptive-full-state/1' and meta['plan_sha256']==expected_plan and meta['fold']==fold and meta['runtime']==self.runtime,'ADAPTIVE_RESUME_IDENTITY','Full state относится к другому плану/fold/runtime.')
            self.model.net.load_state_dict(state['model']);self.optimizer.load_state_dict(state['optimizer'])
            torch.set_rng_state(state['cpu_rng'].cpu())
            if self.model.device.type=='cuda':torch.cuda.set_rng_state_all([s.cpu() for s in state['cuda_rng']])
            self.loaded_state=state;self.loaded_update=meta['update']
    def update(self,fold,sources,step,seed,lr):
        from .server.training import update_model
        row,rng=sample_for_update(self.data['targets'][self.target] if len(sources)==2 else [r for r in self.data['targets'][self.target] if r['source'] in sources],seed+{'A_to_B':101,'B_to_A':202,'FINAL':303}[fold],step,sources=sources)
        tile,selection=crop_section(self.data_dir,row,rng)
        result=update_model(self.model.net,self.optimizer,tile,lr,protocol()['optimizer'],self.model.device)
        return dict(result,selection=selection)
    def zero_grad(self):
        if self.optimizer:self.optimizer.zero_grad(set_to_none=True)
    def save_checkpoint(self,path,metadata):
        import torch
        from .server.training import durable_torch_save
        durable_torch_save(path,dict(metadata=metadata,model=self.model.net.state_dict(),optimizer=self.optimizer.state_dict(),cpu_rng=torch.get_rng_state(),
            cuda_rng=torch.cuda.get_rng_state_all() if self.model.device.type=='cuda' else []))
    def save_weights(self,path):
        from .server.training import durable_torch_save
        self.zero_grad();durable_torch_save(path,self.model.net.state_dict())
    def validate(self,source,folder):
        import torch
        from .frozen_inference import predict_volume
        from .adaptive_profiles import validation_profile
        profile=validation_profile(self.profile,self.target,source)
        row=self.validation['targets'][self.target][source]
        with np.load(checked_file(self.validation_dir,row),allow_pickle=False) as arrays:image,truth,support=[arrays[k] for k in ('image','labels','support')]
        cpu_rng=torch.get_rng_state();cuda_rng=torch.cuda.get_rng_state_all() if self.model.device.type=='cuda' else []
        try:
            grid=dict(spacing_zyx_um=row['spacing_zyx_um'])
            binding=dict(plan_sha256=self.expected_plan,fold=self.fold,source=source,model_state='BASE' if self.fold=='BASE' else file_hash(self.root_checkpoint) if self.root_checkpoint else digest(dict(fold=self.fold,folder=str(folder))),profile_sha256=digest(profile))
            labels,_,_,_,_=predict_volume(lambda:self.model,image,grid,profile,Path(folder)/'fields',binding,
                device=self.model.device,inference_tile_batch=self.execution_profile['inference_tile_batch'] if self.execution_profile else 1,boundary=self.boundary,progress=lambda **kw:self.progress(target=self.target,fold=self.fold,phase='BASELINE' if self.fold=='BASE' else 'VALIDATE_PAIR',update=self.loaded_update,committed=self.loaded_update,sections_per_epoch=25,**kw))
            core=labels[row['core_indices']];return evaluate(truth,core,support),core
        finally:
            torch.set_rng_state(cpu_rng)
            if cuda_rng:torch.cuda.set_rng_state_all(cuda_rng)
    def save_mask(self,path,mask):
        from .full_route_data import save_npz
        save_npz(path,dict(labels=np.asarray(mask,np.uint32)))
    def release_validation_work(self,folder,metric):
        # The folder is under this engine's validation-work and contains only its Fields ledger.
        folder=Path(folder);fields=folder/'fields';binding=fields/'binding.json'
        if not binding.exists():return
        for meta in fields.glob('*.json'):
            if meta.name=='binding.json':continue
            row=read_json(meta);p=meta.with_suffix('.npz')
            require(p.is_file() and file_hash(p)==row['sha256'],'ADAPTIVE_ARTIFACT_CHANGED','Повреждены временные поля до очистки.')
            p.unlink();meta.unlink()
        binding.unlink();fields.rmdir();folder.rmdir()
    def close(self):
        if self.model is None:return
        import torch
        self.loaded_state=None;self.optimizer=None;self.model=None;gc.collect()
        if torch.cuda.is_available():torch.cuda.empty_cache()
        else:
            from .full_cellpose import trim_cpu_memory
            trim_cpu_memory()
