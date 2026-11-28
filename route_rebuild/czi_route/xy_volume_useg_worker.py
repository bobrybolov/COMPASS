"""Runs inside isolated uSegment3D Python only; no models, GT, or app imports."""
import argparse,hashlib,importlib.metadata,json,os,time
from pathlib import Path
def main():
    p=argparse.ArgumentParser();p.add_argument('request',nargs='?',type=Path);p.add_argument('--verify-environment',action='store_true');a=p.parse_args()
    os.environ.update(OMP_NUM_THREADS='2',OPENBLAS_NUM_THREADS='1',NUMBA_NUM_THREADS='2')
    import numpy as np
    from segment3D import usegment3d
    import segment3D,sys
    pin=json.loads((Path(sys.prefix)/'source-pin.json').read_text())
    assert pin['commit']=='7fbaf96bd4bc2cd68b53ee376370b316a9805f49'
    versions={d.metadata['Name'].lower().replace('_','-'):d.version for d in importlib.metadata.distributions() if d.metadata.get('Name')}
    assert pin.get('versions')==versions and pin.get('offline_lock_sha256'),'Sidecar transitive lock changed or absent'
    package=Path(segment3D.__file__).parent
    for name,h in pin['files'].items():
        if name.startswith('segment3D/'):
            assert hashlib.sha256((package/Path(name).relative_to('segment3D')).read_bytes()).hexdigest()==h,'Upstream source changed'
    if a.verify_environment:
        import inspect
        arguments=inspect.signature(usegment3d.aggregate_2D_to_3D_segmentation_indirect_method).parameters
        assert {'segmentations','params','img_xy_shape','precomputed_binary','savefolder','basename'}<=set(arguments),'Indirect API changed'
        print(json.dumps(dict(state='ENVIRONMENT_VERIFIED',source_commit=pin['commit'],distributions=len(versions),model_constructors_called=False)));return
    assert a.request is not None,'A committed request is required'
    r=json.loads(a.request.read_text());root=a.request.parent
    from cellpose import models
    def forbidden(*args,**kw):raise RuntimeError('Neural model construction is forbidden in U0')
    for name in ('Cellpose','CellposeModel'):
        if hasattr(models,name):setattr(models,name,forbidden)
    labels=np.load(root/'input.npy',allow_pickle=False);output=np.zeros(labels.shape,np.uint32);calls=0;next_id=1;z=0
    while z<len(labels):
        if not np.any(labels[z]):z+=1;continue
        end=z+1
        while end<len(labels) and np.any(labels[end]):end+=1
        block=labels[z:end]
        if len(block)==1:
            raw=block.copy()
        else:
            try:
                raw,derived=usegment3d.aggregate_2D_to_3D_segmentation_indirect_method(segmentations=[block,[],[]],params=r['parameters'],img_xy_shape=block.shape,precomputed_binary=block>0,savefolder=None,basename=None);calls+=1
            except ValueError as error:
                if str(error)!='attempt to get argmin of an empty sequence':raise
                (root/'worker-result.json').write_text(json.dumps(dict(state='UNSUPPORTED',reason='NO_VALID_CENTROID_SEED',library_calls=calls+1,block_z=[z,end],model_constructors_called=False)))
                return
            assert derived[0].shape==block.shape and np.isnan(derived[0]).all(),'External-FG probability contract changed'
        assert raw.shape==block.shape and raw.dtype.kind in 'ui' and raw.min(initial=0)>=0
        assert not np.any((raw>0)&(block==0)),'uSegment3D foreground leaked outside input binary'
        ids=[int(i) for i in np.unique(raw) if i]
        ids.sort(key=lambda i:int(np.flatnonzero(raw==i)[0]))
        for value in ids:
            assert next_id<2**32;view=output[z:end];view[raw==value]=next_id;next_id+=1
        z=end
    np.save(root/'labels.npy',output,allow_pickle=False)
    facts=dict(state='COMPLETE',library_calls=calls,versions={n:importlib.metadata.version(n) for n in ('u-Segment3D','numpy','scipy','cellpose','torch')},
        probability=None,probability_reason='NOT_AVAILABLE_EXTERNAL_FG',derived_fields='DISTANCE_FROM_LABELS_NOT_CELLPOSE_LOGITS',model_constructors_called=False)
    (root/'worker-result.json').write_text(json.dumps(facts,allow_nan=False,indent=2))
if __name__=='__main__':main()
