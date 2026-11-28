"""Small 3D learning fixture for lifecycle tests. Never a Cellpose substitute."""
from pathlib import Path
import numpy as np
from .core import atomic_json,file_hash
from .remote_contracts import digest,read_json,require
from .synthetic_3d import phantom,normalized_core
from .adaptive_metrics import evaluate

class SyntheticBackend:
    model_kind='SYNTHETIC_ADAPTIVE_THRESHOLD_NOT_CPSAM'
    weight_bytes=1024;reserve_bytes=0
    def __init__(self,target='488_soma',*,gain=True,delay=0):
        self.target=target;self.gain=gain;self.delay=delay;self.model=None;self.opened=[]
        self.volumes={s:phantom(seed) for s,seed in [('SYN_TRAIN_A',12),('SYN_TRAIN_B',42)]}
        self.runtime=dict(device='cpu',kind='SYNTHETIC_NUMPY_THRESHOLD_NOT_CPSAM',dtype='float64',optimizer='ENGINEERING_SUPERVISED_THRESHOLD',AMP=False)
    def identity(self):return dict(target=self.target,sources=list(self.volumes),source_role='DEMO_TRAIN',input_manifest_sha256=digest(dict(fixture='two-3D-phantoms',seed=[12,42])),
        dataset_sha256=digest(dict(shapes=[13,32,32],TRAIN=2)),profile_sha256=digest(dict(threshold='learned',space='acquired-core3D')),base_model_sha256=digest(dict(initial=1.2 if self.gain else .5)),runtime=self.runtime,environment_kind='SYNTHETIC')
    def checkpoint_bytes(self):return 4096
    def open(self,fold,checkpoint,*,seed,expected_plan):
        self.fold=fold;self.expected_plan=expected_plan;self.step=0;self.velocity=0.;self.threshold=1.2 if self.gain else .5
        self.opened.append(dict(fold=fold,from_base=checkpoint is None,seed=seed))
        if checkpoint:
            v=read_json(checkpoint);require(v['metadata']['plan_sha256']==expected_plan and v['metadata']['fold']==fold,'ADAPTIVE_RESUME_IDENTITY','Fixture state другого плана.')
            self.threshold=v['threshold'];self.step=v['metadata']['update'];self.loaded_update=self.step;self.velocity=v['optimizer']['velocity']
    def update(self,fold,sources,step,seed,lr):
        require(step==self.step,'ADAPTIVE_EXPOSURE','Повторена или пропущена fixture экспозиция.')
        # Learn the intensity decision boundary from this TRAIN group's labels.
        image,_=normalized_core(self.volumes[sources[step%len(sources)]],True);truth=self.volumes[sources[step%len(sources)]]['labels'][2:11]>0
        optimum=(float(image[truth].mean())+float(image[~truth].mean()))/2
        gradient=self.threshold-optimum;self.velocity=.9*self.velocity+.1*gradient
        self.threshold-=.08*self.velocity;self.step+=1
        if self.delay:
            import time
            time.sleep(self.delay)
        return dict(loss=float(gradient**2),lr=lr,engineering_optimizer=True,gradient_source=sources[step%len(sources)])
    def zero_grad(self):pass
    def save_checkpoint(self,path,metadata):atomic_json(path,dict(metadata=metadata,threshold=self.threshold,optimizer=dict(velocity=self.velocity),RNG=dict(sampler='HASHED_UPDATE_NO_GLOBAL_RNG')))
    def save_weights(self,path):atomic_json(path,dict(model_kind=self.model_kind,threshold=self.threshold,target=self.target))
    def validate(self,source,folder):
        from scipy.ndimage import label
        image,_=normalized_core(self.volumes[source],True);prediction=label(image>self.threshold)[0].astype(np.uint32)
        truth=self.volumes[source]['labels'][2:11];support=self.volumes[source]['support'][2:11]
        return evaluate(truth,prediction,support),prediction
    def save_mask(self,path,mask):
        from .full_route_data import save_npz
        save_npz(path,dict(labels=mask))
    def release_validation_work(self,folder,metric):pass
    def close(self):pass
