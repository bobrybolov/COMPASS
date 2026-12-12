"""Bounded genuine full-CPSAM warm update/resume proof on private SYN volumes."""
import hashlib
import time
from pathlib import Path
import numpy as np
from .core import MODEL_SHA256,TARGETS,atomic_json,file_hash
from .remote_contracts import digest,require


def run(root,base,*,execution_profile=None,artifact_directory=None,recipe=None):
    import torch
    from . import experiment_manager as E,learning_data as D
    from .project import Project
    from .learning_backend import FullBackend
    from .learning_protocol import RECIPE,recipe_for
    recipe=recipe_for(recipe or RECIPE)
    from .real_training_step import tensor_hash
    root=Path(root);root.mkdir(parents=True,exist_ok=False);start=time.monotonic();target=TARGETS[0]
    artifacts=Path(artifact_directory) if artifact_directory else root
    if artifacts!=root:artifacts.mkdir(parents=True,exist_ok=False)
    def event(stage,**kw):atomic_json(root/'progress.json',dict(stage=stage,seconds=time.monotonic()-start,**kw))
    event('PREFLIGHT');require(file_hash(Path(base))==MODEL_SHA256,'LEARNING_BASE','Нужны исходные cpsam_v2.')
    E.create(root/'experiment','Private SYN neural proof',expected_n=1)
    project=Project(root/'project','SYN neural proof');pid=project.meta('id');project.close()
    E.add_project(root/'experiment',root/'project','SYN_NEURAL_N',environment='SYNTHETIC')
    D.synthetic(root/'experiment',pid,selected=[target],check=0)
    sources=[s for s in E.read(root/'experiment')['sources'].values() if s['role']=='TRAIN']
    if execution_profile:
        from .server.qualification import runtime_inventory
        runtime=runtime_inventory(execution_profile)
    else:
        from .full_cellpose import runtime_check
        runtime=runtime_check(2)
    D.prepare(root/'experiment',sources,root/'dataset','XY',progress=lambda **kw:event('FLOWS',detail=kw))
    plan_hash=digest(dict(proof='WARM_START_FULL_CPSAM_V1',recipe=recipe,source_hash=runtime.get('source_hash')))
    backend=FullBackend(base,MODEL_SHA256,root/'experiment',root/'dataset',target,'XY',runtime,execution_profile=execution_profile,recipe=recipe)
    event('ROOT_UPDATE');backend.open('ROOT_PROOF',None,42,plan_hash)
    base_tensor_hash=tensor_hash(backend.model.net.state_dict())
    first=backend.update([s['id'] for s in sources],0,42,1e-6)
    parent_tensor_hash=tensor_hash(backend.model.net.state_dict())
    parent=artifacts/'parent.pt';backend.save_weights(parent);backend.close()
    parent_sha=file_hash(parent);require(parent_sha!=MODEL_SHA256 and base_tensor_hash!=parent_tensor_hash and first['gradient_parameters']>0,
                'LEARNING_NO_UPDATE','Не изменились веса после настоящего update.')
    event('WARM_LOAD');backend=FullBackend(parent,parent_sha,root/'experiment',root/'dataset',target,'XY',runtime,execution_profile=execution_profile,recipe=recipe)
    backend.open('WARM_PROOF',None,43,plan_hash);optimizer_reset=not backend.optimizer.state
    require(tensor_hash(backend.model.net.state_dict())==parent_tensor_hash,'LEARNING_INITIAL_CHANGED','Изменились объявленные исходные веса.')
    require(optimizer_reset,'LEARNING_OPTIMIZER_RESET','Новый optimizer должен быть пустым.')
    event('WARM_UPDATE');second=backend.update([s['id'] for s in sources],0,43,1e-6)
    state=artifacts/'warm-full-state.pt';metadata=dict(schema='compass.learning-full-state/1',plan_sha256=plan_hash,fold='WARM_PROOF',update=1,
                    seed=43,runtime=runtime,initial_sha256=parent_sha,sampler=recipe.get('sampler','EQUAL_N_THEN_TRAIN_THEN_SECTION_V1'),recipe_sha256=digest(recipe))
    backend.save_checkpoint(state,metadata)
    parameter_hash=tensor_hash(backend.model.net.state_dict());rng_hash=hashlib.sha256(torch.get_rng_state().cpu().numpy().tobytes()).hexdigest()
    require(parameter_hash!=parent_tensor_hash and second['gradient_parameters']>0,'LEARNING_NO_UPDATE','Не изменились веса после настоящего update.')
    steps=sorted({int(v['step'].item()) for v in backend.optimizer.state.values() if 'step' in v})
    backend.close();event('FULL_STATE_RESTORE');backend.open('WARM_PROOF',state,43,plan_hash)
    restored=backend.loaded_update==1 and tensor_hash(backend.model.net.state_dict())==parameter_hash
    restored=restored and hashlib.sha256(torch.get_rng_state().cpu().numpy().tobytes()).hexdigest()==rng_hash
    restored=restored and sorted({int(v['step'].item()) for v in backend.optimizer.state.values() if 'step' in v})==steps
    require(restored,'LEARNING_RESUME_CHANGED','Не восстановились веса, optimizer, RNG или счётчик.')
    event('REAL_XY_INFERENCE');image,_,_=D.arrays(root/'experiment',sources[0]);labels=backend.prediction(image[:1],root/'prediction',sources[0]['id'],source_z=[sources[0]['geometry']['source_z'][0]])
    require(labels.shape==image[:1].shape and labels.dtype==np.uint32,'LEARNING_PREDICTION','Неверный настоящий XY inference.')
    backend.close()
    value=dict(runtime=runtime,recipe_sha256=digest(recipe),custom_weights_loaded=True,optimizer_reset=optimizer_reset,full_state_restored=restored,warm_update_finite=np.isfinite(second['loss']).item(),
               full_CPSAM_updates=2,predicted_acquired_XY_planes=1,full_100_epoch_cycle=False,data_environment='SYNTHETIC',scientific_qualification=False,
               parent_sha256=parent_sha,full_state_sha256=file_hash(state),full_state_bytes=state.stat().st_size,
               base_tensor_sha256=base_tensor_hash,parent_tensor_sha256=parent_tensor_hash,parameter_sha256=parameter_hash,
               optimizer_steps=steps,first_update=first,warm_update=second,artifact_directory=str(artifacts),seconds=time.monotonic()-start)
    atomic_json(root/'proof.json',value);event('COMPLETE');return value
