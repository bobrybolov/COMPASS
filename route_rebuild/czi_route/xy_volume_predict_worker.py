"""Isolated full CPSAM XY prediction, with committed-plane restart boundaries."""
import json,sys,time
from pathlib import Path
def main():
    from czi_route.remote_contracts import read_json,require
    from czi_route.core import atomic_json,file_hash
    from czi_route.xy_volume_project import read_image
    from czi_route.full_cellpose import load_full_model,runtime_check
    from czi_route.xy_backend import FullBackend
    import numpy as np
    request=Path(sys.argv[1]);r=read_json(request);folder=request.parent;start=time.monotonic();replay=r.get('operation')=='QC_REPLAY'
    if replay:
        from czi_route.xy_volume_input import read as read_input
        import os,signal,ctypes
        require(os.getppid()==r['parent_pid'],'QC_REPLAY_OWNER','Изменился владелец inference.')
        if sys.platform.startswith('linux'):require(ctypes.CDLL(None).prctl(1,signal.SIGTERM)==0,'QC_REPLAY_OWNER','Не закреплён процесс владельца.')
        require(os.getppid()==r['parent_pid'],'QC_REPLAY_OWNER','Владелец завершился.')
        require(runtime_check()==r['expected_runtime'],'QC_REPLAY_RUNTIME_MISMATCH','Исходный CPU runtime не воспроизводится.')
        v,a=read_input(r['neutral']);image=a['image']
    else:v,image=read_image(r['image'])
    if r.get('execution_profile') and r['execution_profile']['device']=='cuda':
        from czi_route.server.qualification import load_model
        model,actual_runtime=load_model(r['weights'],r['execution_profile'],expected_sha256=r['expected'],training=False)
    else:model=load_full_model(r['weights'],expected_sha256=r['expected'],checkpointed=False);actual_runtime=runtime_check()
    class Backend:
        weight_hash=r['expected'];runtime=actual_runtime;target=v['target']
        def boundary(self):require(time.monotonic()-start<r['maximum_seconds'],'XV_PREDICTION_LIMIT','Prediction budget exhausted')
        def progress(self,**kw):atomic_json(folder/'progress.json',kw)
    if replay:require(actual_runtime==r['expected_runtime'],'QC_REPLAY_RUNTIME_MISMATCH','Исходный runtime не воспроизводится.')
    backend=Backend();backend.model=model
    if r.get('reuse_input'):
        from czi_route.xy_volume_project import seed_planes
        reused=seed_planes(v,image,r['expected'],r['reuse_input'],folder/'planes',backend.runtime);atomic_json(folder/'reuse.json',dict(source_z=reused,neural_planes_reused=len(reused)))
    labels=FullBackend.prediction(backend,image,folder/'planes',v['scene_id'],source_z=v['grid']['source_z']);np.save(folder/'labels.npy',labels,allow_pickle=False);atomic_json(folder/'prediction-complete.json',dict(sha256=file_hash(folder/'labels.npy'),runtime=backend.runtime))
if __name__=='__main__':main()
