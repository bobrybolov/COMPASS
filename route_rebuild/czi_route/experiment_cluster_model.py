"""Portable common PCA/GMM in one declared feature space."""
import math

import numpy as np
from scipy.special import logsumexp

from .analysis_contracts import require
from .analysis_features import FEATURES, transform

MORPH = 'MORPHOLOGY'
JOINT = 'MORPHOLOGY_FLUORESCENCE'
MODES = (MORPH, JOINT)  # Historical experiment reference contract.
RELATIVE = 'MORPHOLOGY_PLUS_RELATIVE_PERCENTILE'
DEFINITIONS = tuple(FEATURES[:5])
SIGNAL = ('q_raw_common', 'ADU', 'arcsinh', 100.)
DEFAULT_POLICY = dict(components_max=6, objects_min=50, fields_min=3, per_component=10,
                      dimension_max=3, posterior_min=.60, covariance_floor=1e-6,
                      range_tolerance=1e-9, seed=42)
POLICY_ID = 'COMPASS_M06C_STANDARDIZED_PCA_DIAGONAL_GMM/1'


def definitions(mode):
    require(mode in (*MODES, RELATIVE),'CLUSTER_MODE','Выберите морфологию или морфологию с флуоресценцией.')
    return [dict(name=n,unit=u,transform=t,reference_scale=s)
            for n,u,t,s in DEFINITIONS + {JOINT: (SIGNAL,), RELATIVE: (
                ('relative_q_net_percentile', 'percentile_0_100', 'identity', 1.),
            )}.get(mode, ())]


def numeric(value):
    return type(value) in (int,float) and math.isfinite(value)


def features(row):
    context=row.get('context') or {}
    return {**{n:context.get(n) for n,_,_,_ in DEFINITIONS[:-1]},
            'acquired_Z':len(context['occupied_source_z']) if context.get('occupied_source_z') else None}


def ready(values,defs):
    return all(numeric(values.get(d['name'])) and (d['transform']!='log' or values[d['name']]>0) for d in defs)


def validate_model(value):
    """Dimensions and domains verified when opening any immutable reference."""
    p=len(value['definitions'])
    k,q=value['components'],value['dimension']
    require(type(k) is int and 1<=k<=DEFAULT_POLICY['components_max']
            and type(q) is int and 1<=q<=min(p,DEFAULT_POLICY['dimension_max']),
            'CLUSTER_REFERENCE_GEOMETRY','Недопустимые размеры PCA/GMM.')
    shapes=dict(center=(p,),scale=(p,),basis=(q,p),means=(k,q),variances=(k,q),
                weights=(k,),lower=(p,),upper=(p,),explained=(q,))
    inputs={name:np.asarray(value[name]) for name in shapes}
    for name,shape in shapes.items():
        a=inputs[name]
        require(a.shape==shape and a.dtype.kind in 'fiu' and np.isfinite(a).all(),
                'CLUSTER_REFERENCE_GEOMETRY','Повреждены параметры '+name+'.')
    a=inputs
    require((a['scale']>0).all() and (a['variances']>=DEFAULT_POLICY['covariance_floor']).all()
            and (a['weights']>0).all() and abs(a['weights'].sum()-1.)<1e-10
            and (a['upper']>=a['lower']).all() and (a['explained']>0).all()
            and a['explained'].sum()<=1+1e-10
            and np.allclose(a['basis']@a['basis'].T,np.eye(q),atol=1e-9,rtol=0),
            'CLUSTER_REFERENCE_GEOMETRY','Неверный масштаб, диапазон или смесь.')
    return a


def posterior(points, arrays):
    means,variance=arrays['means'],arrays['variances']
    terms=np.log(arrays['weights'])-.5*(np.log(2*np.pi*variance).sum(axis=1)
        +(np.square(points[:,None,:]-means)/variance).sum(axis=2))
    return np.exp(terms-logsumexp(terms,axis=1,keepdims=True))


def assign(model, rows):
    a=validate_model(model)
    if not rows:
        return []
    x=transform([row['values'] for row in rows],model['definitions'])
    tol=DEFAULT_POLICY['range_tolerance']*np.maximum(1.,np.maximum(abs(a['lower']),abs(a['upper'])))
    inside=np.all((x>=a['lower']-tol)&(x<=a['upper']+tol),axis=1)
    points=((x[inside]-a['center'])/a['scale'])@a['basis'].T
    probabilities=iter(zip(points,posterior(points,a)))
    out=[]
    for row,valid in zip(rows,inside,strict=True):
        label=dict(eligible=True,component=None,confidence=None,posterior=None,PCA=None)
        if not valid:
            label['reason']='OUTSIDE_TRAIN_RANGE'
        else:
            z,p=next(probabilities)
            k=int(p.argmax())
            confidence=float(p[k])
            label.update(confidence=confidence,posterior=p.tolist(),PCA=z.tolist(),
                         component=k if confidence>=DEFAULT_POLICY['posterior_min'] else None,
                         reason=None if confidence>=DEFAULT_POLICY['posterior_min'] else 'POSTERIOR_BELOW_FROZEN_THRESHOLD')
        out.append(dict(row,**label))
    return out


def fit(rows, mode):
    """Called in the pinned analysis worker. Component numbering is canonical."""
    import warnings
    from importlib.metadata import version
    from sklearn.mixture import GaussianMixture
    from threadpoolctl import threadpool_limits

    policy=DEFAULT_POLICY
    if len(rows)<policy['objects_min'] or len({r['field_key'] for r in rows})<policy['fields_min']:
        return dict(state='INSUFFICIENT_SUPPORT',reason='NEED_50_COMPLETE_OBJECTS_AND_3_FIELDS',model=None)
    defs=definitions(mode)
    x=transform([row['values'] for row in rows],defs)
    center=x.mean(axis=0)
    scale=x.std(axis=0)
    keep=scale>1e-12
    dropped=[d['name'] for i,d in enumerate(defs) if not keep[i]]
    if not keep.any() or mode in (JOINT, RELATIVE) and not keep[-1]:
        return dict(state='INSUFFICIENT_SUPPORT',reason='ZERO_REFERENCE_SCALE',model=None,dropped=dropped)
    x,center,scale=x[:,keep],center[keep],scale[keep]
    defs=[d for i,d in enumerate(defs) if keep[i]]
    standardized=(x-center)/scale
    with threadpool_limits(limits=1):
        _,s,vt=np.linalg.svd(standardized,full_matrices=False)
        rank=np.count_nonzero(s>s[0]*max(standardized.shape)*np.finfo(float).eps)
        q=min(policy['dimension_max'],int(rank))
        basis=vt[:q].copy()
        for b in basis:
            if b[np.argmax(np.abs(b))]<0:
                b*=-1
        z=standardized@basis.T
        candidates=[]
        models={}
        for k in range(1,min(policy['components_max'],len(z)//policy['per_component'])+1):
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter('ignore')
                    model=GaussianMixture(k,covariance_type='diag',random_state=policy['seed'],n_init=5,
                                          max_iter=300,reg_covar=policy['covariance_floor']).fit(z)
                    counts=np.bincount(model.predict(z), minlength=k).tolist()
                    score=float(model.bic(z))
                    why=('NO_CONVERGENCE' if not model.converged_ or not numeric(score) else
                         'COMPONENT_SUPPORT_BELOW_MINIMUM' if min(counts)<policy['per_component'] else None)
                    candidates.append(dict(components=k,bic=score if numeric(score) else None,
                                           counts=counts,reason=why))
                    if why is None:
                        models[k]=model
            except (ValueError,FloatingPointError,np.linalg.LinAlgError):
                candidates.append(dict(components=k,bic=None,counts=None,reason='NUMERICAL_FIT_FAILED'))
    if not models:
        return dict(state='INSUFFICIENT_SUPPORT',reason='NO_ADMISSIBLE_GMM',model=None,candidates=candidates,dropped=dropped)
    choice=min((c for c in candidates if c['components'] in models),key=lambda c:(c['bic'],c['components']))
    model=models[choice['components']]
    order=sorted(range(model.n_components),key=lambda i:(
        tuple(model.means_[i]),tuple(model.covariances_[i]),model.weights_[i],i))
    value=dict(definitions=defs,components=model.n_components,dimension=q,center=center.tolist(),
               scale=scale.tolist(),basis=basis.tolist(),means=model.means_[order].tolist(),
               variances=np.maximum(model.covariances_[order],policy['covariance_floor']).tolist(),
               weights=model.weights_[order].tolist(),lower=x.min(axis=0).tolist(),upper=x.max(axis=0).tolist(),
               explained=(np.square(s[:q])/np.square(s).sum()).tolist())
    validate_model(value)
    return dict(state='FITTED',reason=None,model=value,candidates=candidates,dropped=dropped,
                fitted_with={name:version(name) for name in ('numpy','scipy','scikit-learn')})


if __name__=='__main__':
    from importlib.metadata import version
    from pathlib import Path
    import sys
    from .analysis_contracts import atomic_json, read

    inputs=read(sys.argv[1])
    require(all(version(name)==pin for name,pin in inputs['versions'].items()),
            'CLUSTER_RUNTIME_CHANGED','Изменились библиотеки закреплённого worker Анализа.')
    atomic_json(Path(sys.argv[2]),fit(inputs['samples'],inputs['mode']))
