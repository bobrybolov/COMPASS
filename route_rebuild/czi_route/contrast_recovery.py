"""Native C-only replay using exact contour distances inside a bounded ROI.

The reference remains suitability.native_components on the full plane. This
adapter omits B and its full-plane nearest-segment query; S/B/D are not edited.
"""
import numpy as np
from scipy.spatial import cKDTree
from skimage.measure import find_contours

from .core import RouteError


def region_exclusions(labels,object_id,regions,roi):
    """Other labels and other LoG regions; an object's own region is exempt."""
    selected=labels[roi];excluded=(selected!=0)&(selected!=object_id)
    values=np.asarray(regions,dtype=np.float64).reshape(-1,4)
    if not len(values):return excluded
    if not np.isfinite(values).all() or np.any(values[:,2:]<=0):
        raise RouteError('NOMINATION_REGIONS_INVALID','Неверные физические регионы LoG.')
    indices=np.rint(values[:,:2]).astype(int)
    inside=(indices[:,0]>=0)&(indices[:,0]<labels.shape[0])&(indices[:,1]>=0)&(indices[:,1]<labels.shape[1])
    own=np.zeros(len(values),bool);own[inside]=labels[indices[inside,0],indices[inside,1]]==object_id
    y0,x0=roi[0].start,roi[1].start;y1,x1=roi[0].stop,roi[1].stop
    overlap=(values[:,0]+values[:,2]>=y0)&(values[:,0]-values[:,2]<y1)&(values[:,1]+values[:,3]>=x0)&(values[:,1]-values[:,3]<x1)
    yy,xx=np.ogrid[y0:y1,x0:x1]
    for cy,cx,ry,rx in values[~own&overlap]:excluded|=((yy-cy)/ry)**2+((xx-cx)/rx)**2<=1
    return excluded


def contrast_from_label(image, labels, object_id, nominations, spacing_yx, box):
    regions=isinstance(nominations,dict)
    if (image.ndim!=2 or labels.shape!=image.shape or (not regions and nominations.shape!=image.shape) or
            labels.dtype.kind not in 'ui' or not np.isfinite(image).all()):
        raise RouteError('CONTRAST_RECOVERY_GRID', 'Для C нужны raw и nominations на той же нативной YX-сетке, что и baseline.')
    if box is None:
        return dict(C=None,reasons=dict(C='NO_NATIVE_OBJECT_SUPPORT'),ring_pixels=0,nominal_ring_pixels=0)
    sy,sx=spacing_yx;origin=np.asarray([s.start for s in box])
    object_patch=labels[box]==object_id;area=int(object_patch.sum())
    if not area:
        return dict(C=None,reasons=dict(C='NO_NATIVE_OBJECT_SUPPORT'),ring_pixels=0,nominal_ring_pixels=0)
    contours=find_contours(np.pad(object_patch.astype(float),1),.5)
    points=[(c-1+origin)*np.asarray([sy,sx]) for c in contours if len(c)>1]
    if not points:
        return dict(C=None,reasons=dict(C='CONTOUR_UNAVAILABLE'),ring_pixels=0,nominal_ring_pixels=0)
    diameter=2*np.sqrt(area*sx*sy/np.pi)
    margin=np.ceil(.4*diameter/np.asarray([sy,sx])).astype(int)+2
    start=np.maximum(0,origin-margin)
    stop=np.minimum(image.shape,np.asarray([s.stop for s in box])+margin)
    roi=tuple(slice(int(a),int(b)) for a,b in zip(start,stop))
    yy,xx=np.indices(tuple(stop-start));yy+=start[0];xx+=start[1]
    distances=cKDTree(np.concatenate(points)).query(np.column_stack((yy.ravel()*sy,xx.ravel()*sx)))[0].reshape(yy.shape)
    mask=labels[roi]==object_id
    nominal=~mask&(distances>=.1*diameter)&(distances<=.4*diameter)
    excluded=region_exclusions(labels,object_id,nominations['regions_yxryrx'],roi) if regions else nominations[roi]
    ring=nominal&~excluded&np.isfinite(image[roi]);count=int(ring.sum())
    reason=None;value=None
    if count<64 or count/max(int(nominal.sum()),1)<.25:reason='INSUFFICIENT_RING_COVERAGE'
    else:
        raw=image[roi];median=float(np.median(raw[ring]))
        spread=1.4826*float(np.median(np.abs(raw[ring].astype(float)-median)))
        if spread<=0:reason='ZERO_RING_MAD'
        else:
            contrast=max((float(np.median(raw[mask]))-median)/spread,0)
            value=contrast/(contrast+3)
    return dict(C=value,reasons=dict(C=reason) if reason else {},ring_pixels=count,nominal_ring_pixels=int(nominal.sum()))
