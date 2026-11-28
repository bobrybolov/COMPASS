"""Additional, server-local qualification for the explicit warm-start contract."""
import argparse
import copy
import os
import subprocess
import time
import uuid
from pathlib import Path

from ..core import atomic_json,file_hash
from ..remote_contracts import read_json,digest,require
from ..learning_protocol import RECIPE,MULTIPROJECT_RECIPE
from .qualification import code_identity

OPERATIONS=('FINETUNE_EXPERIMENT','CHECK_EXPERIMENT','APPLY_EXPERIMENT','CHECK_CHANNEL_DENSITY')


def load_initial(path,profile,expected,*,training):
    """Strict generic tensor loading, followed by the NEW declared training mode.

    The legacy training loader continues to require stock BASE. This entry is
    used only by the separately qualified experiment adapter, never old jobs.
    """
    from .qualification import load_model
    model,runtime=load_model(path,profile,training=False,expected_sha256=expected)
    if training:
        from ..full_cellpose import activation_checkpointing
        activation_checkpointing(model.net)
    return model,runtime


def require_learning_qualification(root,profile,operation):
    from .qualification import require_qualification
    base=require_qualification(root,profile,'FINETUNE_FIXED_50')
    path=Path(root)/'learning-qualifications'/(profile['id']+'.json')
    require(path.is_file(),'LEARNING_NOT_QUALIFIED','Нужен отдельный preflight накопительного обучения.')
    receipt=read_json(path)
    require(receipt.get('schema') in ('compass.learning-runtime-qualification/1','compass.learning-runtime-qualification/2') and receipt.get('state')=='QUALIFIED_FOR_DECLARED_SCOPE'
            and operation in receipt['operations'] and receipt['source_hash']==code_identity() and receipt['profile_hash']==digest(profile)
            and receipt['recipe_sha256']==digest(RECIPE) and receipt['boot_id']==Path('/proc/sys/kernel/random/boot_id').read_text().strip()
            and receipt['GPU_uuid']==profile['gpu_uuid'] and receipt['runtime_lock_sha256']==base['runtime_lock_sha256'],
            'LEARNING_QUALIFICATION_STALE','Изменились код, рецепт, GPU, boot или профиль.')
    if receipt['schema'].endswith('/2'):
        require(receipt['recipe_sha256s']==[digest(RECIPE),digest(MULTIPROJECT_RECIPE)],'LEARNING_QUALIFICATION_STALE','Изменён multi-project рецепт.')
    evidence=Path(root)/receipt['evidence_file']
    require(evidence.resolve().is_relative_to(Path(root).resolve()) and file_hash(evidence)==receipt['evidence_sha256'],
            'LEARNING_QUALIFICATION_CHANGED','Изменён preflight накопительного обучения.')
    proof=read_json(evidence)['evidence']
    if receipt['schema'].endswith('/2'):require(proof.get('recipe_sha256')==digest(MULTIPROJECT_RECIPE),'LEARNING_NOT_QUALIFIED','Нет проверки текущего sampler/recipe.')
    require(all(proof.get(k) is True for k in ('custom_weights_loaded','optimizer_reset','full_state_restored','warm_update_finite')),
            'LEARNING_NOT_QUALIFIED','Нет доказательств warm start и полного resume.')
    return receipt


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--workspace',type=Path,required=True);parser.add_argument('--profile',required=True)
    parser.add_argument('--checkpoint',type=Path,required=True);parser.add_argument('--_probe',type=Path,help=argparse.SUPPRESS);a=parser.parse_args()
    if a._probe:
        request=read_json(a._probe)
        from ..learning_neural_probe import run
        proof=run(Path(request['directory']),Path(request['checkpoint']),execution_profile=request['profile'],recipe=MULTIPROJECT_RECIPE)
        atomic_json(a._probe.parent/'proof.json',dict(evidence=proof));return
    from .store import Store
    from .qualification import require_qualification
    store=Store(a.workspace);profile=next((p for p in store.profiles() if p['id']==a.profile),None)
    require(profile is not None,'PROFILE_NOT_CONFIGURED','Не найден выбранный профиль.')
    base=require_qualification(a.workspace,profile,'FINETUNE_FIXED_50')
    require_qualification(a.workspace,profile,'APPLY_PROJECT_3D')
    # A live device lease, including foreign rc5 work, must be respected.
    from .resources import admit
    identifier=str(uuid.uuid4());folder=a.workspace/'learning-preflight'/identifier;folder.mkdir(parents=True,exist_ok=False)
    request=dict(directory=str(folder/'proof-work'),checkpoint=str(a.checkpoint.resolve()),profile=profile)
    atomic_json(folder/'request.json',request)
    lease,_=admit(a.workspace,profile,'FINETUNE_FIXED_50')
    try:
        env=dict(os.environ,CUDA_VISIBLE_DEVICES=profile['gpu_uuid'],CUBLAS_WORKSPACE_CONFIG=':4096:8',PYTHONNOUSERSITE='1',
                 PYTHONPATH=str(Path(__file__).resolve().parents[2]),OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='2')
        with (folder/'probe.log').open('w') as log:
            result=subprocess.run([profile['python'],'-B','-m','czi_route.server.learning_preflight','--workspace',str(a.workspace),
                    '--profile',a.profile,'--checkpoint',str(a.checkpoint),'--_probe',str(folder/'request.json')],env=env,
                    stdout=log,stderr=subprocess.STDOUT,pass_fds=(lease.fileno(),),timeout=900)
        require(result.returncode==0,'LEARNING_PREFLIGHT_FAILED','Не завершён preflight. Журнал: '+str(folder/'probe.log'))
    finally:lease.close()
    evidence=folder/'proof.json';proof=read_json(evidence)['evidence']
    require(all(proof.get(k) is True for k in ('custom_weights_loaded','optimizer_reset','full_state_restored','warm_update_finite')),
            'LEARNING_PREFLIGHT_FAILED','Неполное доказательство warm start.')
    receipt=dict(schema='compass.learning-runtime-qualification/2',recipe_sha256s=[digest(RECIPE),digest(MULTIPROJECT_RECIPE)],id=identifier,state='QUALIFIED_FOR_DECLARED_SCOPE',operations=list(OPERATIONS),
            source_hash=code_identity(),profile_hash=digest(profile),recipe_sha256=digest(RECIPE),
            boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),GPU_uuid=profile['gpu_uuid'],
            runtime_lock_sha256=base['runtime_lock_sha256'],evidence_file=str(evidence.relative_to(a.workspace)),evidence_sha256=file_hash(evidence),
            engineering_only=True,scientific_qualification=False)
    atomic_json(a.workspace/'learning-qualifications'/(profile['id']+'.json'),receipt)

if __name__=='__main__':main()
