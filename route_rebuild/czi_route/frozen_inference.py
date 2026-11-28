"""One frozen orthogonal/dense P09 numerical route shared by TRAIN validation."""
import math
import numpy as np
from .core import RouteError
from .remote_contracts import require
from .orthogonal_fields import Fields,make_plan,calculate_fields,ADAPTIVE,DENSE

def predict_volume(model_loader,image,grid,profile,folder,binding,*,inference_tile_batch=1,device='cpu',boundary=lambda:None,progress=lambda **kw:None):
    from cellpose import core,transforms,models
    import torch
    plan=make_plan(list(image.shape),grid['spacing_zyx_um'],profile['route_id'],profile['D_reference'])
    store=Fields(folder,binding);model=None;virtual=None
    def predictor(orientation,index):
        nonlocal model,virtual
        if model is None:
            model=model_loader();model.net.eval()
        if plan['route_id']==DENSE:
            if virtual is None:
                raw=np.zeros((*image.shape,3),np.float32);raw[...,0]=image
                virtual=transforms.resize_image_3d(raw,plan['field_shape_zyx'],no_channels=False)
            plane=virtual[index] if orientation=='YX' else virtual[:,index,:] if orientation=='ZX' else virtual[:,:,index]
        else:
            scalar=image[index] if orientation=='YX' else image[:,index,:] if orientation=='ZX' else image[:,:,index]
            plane=np.zeros((*scalar.shape,3),np.float32);plane[...,0]=scalar
            if orientation!='YX':plane=transforms.resize_image(plane,Ly=plan['virtual_Z'],Lx=scalar.shape[1],no_channels=False)
        with torch.no_grad():pred,_=core.run_net(model.net,plane[None],batch_size=inference_tile_batch,augment=False,bsize=256,tile_overlap=profile['network']['tile_overlap'],rsz=None)
        field=np.asarray(pred[0],np.float32)
        if plan['route_id']==ADAPTIVE and orientation!='YX':field=transforms.resize_image(field,Ly=image.shape[0],Lx=field.shape[1],no_channels=False)
        return np.asarray(field,np.float32)
    fused,telemetry=calculate_fields(plan,store,predictor,boundary=boundary,progress=progress,
        return_to_acquired=lambda field:transforms.resize_image_3d(field,image.shape,no_channels=False))
    boundary();progress(stage='RUNNING_DYNAMICS')
    dynamics=dict(profile['dynamics'])
    if profile['size_policy']['kind']=='PHYSICAL_VOLUME':dynamics['min_size']=math.ceil(profile['size_policy']['Vmin_um3']/math.prod(grid['spacing_zyx_um']))
    if dynamics['flow3D_smooth_units']=='UM_ZYX':dynamics['flow3D_smooth']=[s/p for s,p in zip(dynamics['flow3D_smooth'],grid['spacing_zyx_um'])]
    vectors=np.moveaxis(fused[...,:3],-1,0).copy();logits=fused[...,3].copy()
    if any(dynamics['flow3D_smooth']):
        from scipy.ndimage import gaussian_filter
        vectors=gaussian_filter(vectors,[0,*dynamics['flow3D_smooth']])
    owner=type('MasksOwner',(),dict(device=torch.device(device)))()
    labels=models.CellposeModel._compute_masks(owner,(*image.shape,3),vectors,logits,do_3D=True,stitch_threshold=0.,
        **{k:dynamics[k] for k in ('flow_threshold','cellprob_threshold','min_size','max_size_fraction','niter')})
    labels=np.asarray(labels)
    require(labels.shape==image.shape and labels.dtype.kind in 'ui' and labels.min(initial=0)>=0 and labels.max(initial=0)<=np.iinfo(np.uint32).max,'PREDICTION_LABELS_INVALID','Неверные integer labels.')
    return labels.astype(np.uint32),vectors.astype(np.float32),logits,telemetry,dynamics
