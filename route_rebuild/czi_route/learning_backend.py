"""CPSAM warm start uses exact declared weights; resume restores the full state."""
import copy
from pathlib import Path

import numpy as np

from .core import atomic_json, file_hash
from .remote_contracts import digest, read_json, require
from . import experiment_manager as E
from .learning_data import arrays
from .learning_protocol import RECIPE, sample
from .xy_backend import FullBackend as XYFullBackend


def profile(root, sources, route):
    if route=='XY':
        from .xy_protocol import PROFILE
        return copy.deepcopy(PROFILE)
    from .adaptive_profiles import recipe, width_reference, target_profile
    refs=[]
    for source in sources:
        require(source['role']=='TRAIN','CHECK_TRAINING_FORBIDDEN','Профиль определяется только по gradient TRAIN.')
        _, labels, _=arrays(root,source)
        refs.append(dict(source=source['id'],**width_reference(labels,source['geometry']['spacing_zyx_um'])))
    require(refs,'LEARNING_PROFILE','Нет TRAIN для закрепления 3D профиля.')
    result=target_profile(recipe(),refs)
    result['learning_profile']=dict(schema='compass.learning-inference-profile/1',TRAIN=[s['id'] for s in sources],
                                    role='GRADIENT_TRAIN_ONLY',CHECK_used=False)
    return result


def evaluate(source, truth, labels, support, route):
    if route=='XY':
        from .xy_metrics import evaluate as metric
        return metric(truth,labels,support,source['geometry']['spacing_zyx_um'][1:])
    from .adaptive_metrics import evaluate as metric
    return metric(truth,labels,support)


class FullBackend(XYFullBackend):
    kind='FULL_CPSAM_V2_EXPERIMENT'

    def __init__(self, initial, expected_sha256, pool_root, data_dir, target, route, runtime,
                 *, execution_profile=None, boundary=lambda:None, progress=lambda **kw:None,recipe=RECIPE):
        self.base=Path(initial);self.initial_sha256=expected_sha256
        require(file_hash(self.base)==expected_sha256,'LEARNING_INITIAL_CHANGED','Изменились объявленные исходные веса.')
        self.pool_root=Path(pool_root);self.directory=Path(data_dir);self.data=read_json(self.directory/'dataset.json')
        self.target=target;self.route=route;self.runtime=runtime;self.execution_profile=execution_profile
        from .learning_protocol import recipe_for
        self.recipe=recipe_for(recipe);self.boundary=boundary;self.progress=progress;self.weight_bytes=self.base.stat().st_size
        self.reserve_bytes=2*1024**3;self.model=self.optimizer=None;self.loaded_update=0
        self.weight_hash=expected_sha256;self.inference_profile=None

    def _load(self,path,expected,training):
        if self.execution_profile:
            from .server.learning_preflight import load_initial
            model,actual=load_initial(path,self.execution_profile,expected,training=training)
            require(actual==self.runtime,'LEARNING_RUNTIME_CHANGED','Изменился qualified runtime.');return model
        from .full_cellpose import load_full_model,runtime_check
        require(runtime_check(2)==self.runtime,'LEARNING_RUNTIME_CHANGED','Фактическая CPU среда отличается от объявленной.')
        from .learning_tensor_io import mmap_safe
        return load_full_model(path,expected_sha256=expected,checkpointed=training,mmap=mmap_safe(path))

    def open(self,fold,checkpoint,seed,plan_hash):
        import torch
        self.close();self.model=self._load(self.base,self.initial_sha256,True);self.loaded_update=0;self.fold=fold;self.plan_hash=plan_hash
        self.weight_hash=self.initial_sha256 if checkpoint is None else file_hash(Path(checkpoint))
        torch.manual_seed(seed)
        if self.model.device.type=='cuda':torch.cuda.manual_seed_all(seed)
        cfg=self.recipe['optimizer']
        state=None
        if checkpoint:
            from .learning_tensor_io import load
            state=load(checkpoint,device=self.model.device);m=state['metadata']
            require(m.get('schema')=='compass.learning-full-state/1' and m['plan_sha256']==plan_hash and m['fold']==fold
                    and m['seed']==seed and m['runtime']==self.runtime and m['initial_sha256']==self.initial_sha256,
                    'LEARNING_RESUME_IDENTITY','Full-state относится к другим весам/плану/runtime.')
            if self.recipe.get('metric_policy'):require(m.get('sampler')==self.recipe['sampler'] and m.get('recipe_sha256')==digest(self.recipe),'LEARNING_RESUME_IDENTITY','Full-state относится к другому sampler/recipe.')
            self.model.net.load_state_dict(state['model'],strict=True,assign=self.model.device.type=='cpu')
        # On CPU bind mapped restored parameters before constructing AdamW.
        # This avoids a second resident 1.2 GB copy without changing arithmetic.
        self.optimizer=torch.optim.AdamW(self.model.net.parameters(),lr=cfg['warmup_start_lr'],betas=tuple(cfg['betas']),
                                        eps=cfg['eps'],weight_decay=cfg['weight_decay'],foreach=False,fused=False)
        if self.model.device.type=='cpu':
            from .full_cellpose import memory_bounded_optimizer
            self.optimizer=memory_bounded_optimizer(self.optimizer)
        if checkpoint:
            self.optimizer.load_state_dict(state['optimizer'])
            steps={float(v['step'].item()) for v in self.optimizer.state.values() if 'step' in v}
            require(type(m['update']) is int and m['update']>=0 and steps==({float(m['update'])} if m['update'] else set()),
                    'LEARNING_RESUME_IDENTITY','Full-state относится к другим весам/плану/runtime.')
            torch.set_rng_state(state['cpu_rng'].cpu())
            if self.model.device.type=='cuda':torch.cuda.set_rng_state_all([r.cpu() for r in state['cuda_rng']])
            self.loaded_update=m['update'];del state

    def update(self,sources,update,seed,lr):
        from .real_training_data import crop_section
        from .server.training import update_model
        row,rng=sample(self.data['targets'][self.target],sources,self.route,seed,update,recipe=self.recipe)
        tile,selection=crop_section(self.directory,row,rng)
        result=update_model(self.model.net,self.optimizer,tile,lr,self.recipe['optimizer'],self.model.device)
        self.loaded_update=update+1
        return dict(result,selection=selection,biological_unit_id=row['biological_unit_id'])

    def save_weights(self,path):
        # Gradients are neither inference weights nor resume state. Release them
        # before streaming large tensors on memory-limited CPU machines.
        if self.optimizer is not None:self.optimizer.zero_grad(set_to_none=True)
        super().save_weights(path)

    def predict_source(self,source,folder):
        image,truth,support=arrays(self.pool_root,source)
        if self.route=='XY':
            labels=self.prediction(image,folder,source['id'],source_z=source['geometry']['source_z'],capture_fields=getattr(self,'application_capture',False))
            if getattr(self,'application_capture',False):
                fields=[];vectors=[]
                for i in range(len(image)):
                    with np.load(Path(folder)/(f'z{i:03d}.npz'),allow_pickle=False) as a:fields.append(a['cellprob']);vectors.append(a['flow'])
                from .full_route_data import save_npz
                save_npz(Path(folder)/'fields.npz',dict(cellprob=np.stack(fields),flow=np.stack(vectors,axis=1)))
        else:
            require(self.inference_profile,'LEARNING_PROFILE','Нет закреплённого 3D профиля.')
            from .frozen_inference import predict_volume
            with np.load(E.checked(self.pool_root,source['data']),allow_pickle=False) as a:
                context=a['context_image'] if 'context_image' in a.files else image
            labels,vectors,logits,_,_=predict_volume(lambda:self.model,context,dict(spacing_zyx_um=source['geometry']['spacing_zyx_um']),
                    self.inference_profile,Path(folder)/'fields',dict(weights=self.weight_hash,source=source['id'],
                    profile_sha256=digest(self.inference_profile),runtime=self.runtime),device=self.model.device,
                    inference_tile_batch=self.execution_profile['inference_tile_batch'] if self.execution_profile else 1,
                    boundary=self.boundary,progress=self.progress)
            indices=source['geometry'].get('core_indices',list(range(len(image))));labels=labels[indices]
            if getattr(self,'application_capture',False):
                from .full_route_data import save_npz
                save_npz(Path(folder)/'fields.npz',dict(cellprob=np.asarray(logits[indices],np.float32),flow=np.asarray(vectors[:,indices],np.float32)))
        if source['reference_ready']:
            if self.recipe.get('metric_policy'):
                from .learning_check_metrics import evaluate as metric
                score=metric(truth,labels,support,source['geometry']['spacing_zyx_um'],self.route)
            else:score=evaluate(source,truth,labels,support,self.route)
        else:score=None
        return score,labels


class SyntheticBackend:
    """Analytical mechanics fixture, explicitly not a Cellpose or REAL result."""
    kind='SYNTHETIC_ANALYTICAL_EXPERIMENT_NOT_CPSAM'
    weight_bytes=4096
    reserve_bytes=0

    def __init__(self,initial,expected_sha256,pool_root,data_dir,target,route,runtime,*,boundary=lambda:None,progress=lambda **kw:None,**_):
        from .learning_protocol import recipe_for
        self.recipe=recipe_for(_.get('recipe',RECIPE))
        self.base=Path(initial);self.initial_sha256=expected_sha256;self.pool_root=Path(pool_root);self.directory=Path(data_dir)
        self.data=read_json(self.directory/'dataset.json');self.target=target;self.route=route;self.runtime=runtime
        self.boundary=boundary;self.progress=progress;self.loaded_update=0;self.level=0.;self.inference_profile=None;self.weight_hash=expected_sha256

    def checkpoint_bytes(self):return 16384

    def open(self,fold,checkpoint,seed,plan_hash):
        self.loaded_update=0;self.fold=fold;self.plan_hash=plan_hash;self.seed=seed
        require(file_hash(self.base)==self.initial_sha256,'LEARNING_INITIAL_CHANGED','Изменились SYN-веса.')
        self.level=read_json(self.base).get('level',0.)
        if checkpoint:
            s=read_json(checkpoint);m=s['metadata']
            require(m['plan_sha256']==plan_hash and m['fold']==fold and m['seed']==seed and m['initial_sha256']==self.initial_sha256,
                    'LEARNING_RESUME_IDENTITY','Чужое SYN полное состояние.')
            require(m['runtime']==self.runtime and type(m['update']) is int and m['update']>=0 and type(s['optimizer_update']) is int and s['optimizer_update']==m['update'],
                    'LEARNING_RESUME_IDENTITY','Чужое SYN полное состояние.')
            if self.recipe.get('metric_policy'):require(m.get('sampler')==self.recipe['sampler'] and m.get('recipe_sha256')==digest(self.recipe),'LEARNING_RESUME_IDENTITY','Изменён sampler/recipe SYN состояния.')
            self.loaded_update=m['update'];self.level=s['level']

    def update(self,sources,update,seed,lr):
        row,_=sample(self.data['targets'][self.target],sources,self.route,seed,update,recipe=self.recipe)
        self.loaded_update=update+1;self.level=min(.95,self.level+.004)
        return dict(loss=1./(1+update),lr=lr,gradient_parameters=4,fixture=True,biological_unit_id=row['biological_unit_id'])

    def save_checkpoint(self,path,metadata):
        atomic_json(path,dict(metadata=metadata,level=self.level,optimizer_update=self.loaded_update,fixture=True))

    def save_weights(self,path):atomic_json(path,dict(level=self.level,fixture=True,update=self.loaded_update))

    def open_weights(self,path,expected):
        require(file_hash(Path(path))==expected,'LEARNING_MODEL_CHANGED','Изменились SYN веса.')
        self.level=read_json(path)['level'];self.weight_hash=expected

    def predict_source(self,source,folder):
        self.boundary();image,truth,support=arrays(self.pool_root,source)
        if getattr(self,'application_capture',False):
            from .full_route_data import save_npz
            # Explicit analytic fixture from image intensities, never a recovery
            # of Cellpose diagnostics from accepted labels.
            field=np.asarray((image-.4)*10,np.float32);flow=np.zeros((2 if self.route=='XY' else 3,*image.shape),np.float32)
            save_npz(Path(folder)/'fields.npz',dict(cellprob=field,flow=flow))
        if truth is None:
            from scipy import ndimage
            if self.route=='XY':labels=np.stack([ndimage.label(plane>.4)[0] for plane in image]).astype(np.uint32)
            else:labels=ndimage.label(image>.4)[0].astype(np.uint32)
        else:labels=truth.copy()
        if self.level<.1:labels[:]=0
        if source['reference_ready'] and self.recipe.get('metric_policy'):
            from .learning_check_metrics import evaluate as score
            metric=score(truth,labels,support,source['geometry']['spacing_zyx_um'],self.route)
        else:metric=evaluate(source,truth,labels,support,self.route) if source['reference_ready'] else None
        return metric,labels

    def close(self):pass
