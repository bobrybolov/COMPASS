"""Runs ONLY in the separate pinned Analysis environment. Numerical JSON+NPZ."""
import importlib.metadata,sys,warnings
from pathlib import Path
import numpy as np
from scipy.stats import spearmanr
from scipy.optimize import linear_sum_assignment
from sklearn.mixture import GaussianMixture
from sklearn.decomposition import PCA
from sklearn.metrics import adjusted_rand_score
from .analysis_contracts import *
from .analysis_features import transform
from .analysis_feature_io import load_features,feature_files


def main(path):
    q=read(path);root=Path(q['output']);features=load_features(q['features_path']);profile=q['recipe'];require(all(importlib.metadata.version(n)==v for n,v in q['runtime']['versions'].items()),'CLUSTER_RUNTIME_CHANGED','Изменились библиотеки worker.')
    rows=features['rows'];defs=features['definitions'];X=transform([r['values'] for r in rows],defs);cent=np.median(X,axis=0);scale=1.4826*np.median(np.abs(X-cent),axis=0);selected=[];dropped=list(features.get('omitted_reference_features',[]))
    for j,d in enumerate(defs):
        if scale[j]<=1e-12:dropped.append(dict(feature=d['name'],reason='ZERO_REFERENCE_MAD'));continue
        correlated=False
        for k in selected:
            rho=spearmanr(X[:,j],X[:,k]).statistic
            if np.isfinite(rho) and abs(rho)>profile['correlation_max']:correlated=True;dropped.append(dict(feature=d['name'],reason='HIGH_REFERENCE_CORRELATION',with_feature=defs[k]['name'],Spearman=float(rho)));break
        if not correlated:selected.append(j)
        if len(selected)>=profile['features_max']:break
    def finish(value,names):
        value=sealed(dict(schema=SCHEMAS['cluster'],binding=q['binding'],target=features['target'],feature_mode=features['mode'],data_environments=features.get('data_environments',[]),acquisition_families=features.get('acquisition_families',[]),reference=q['reference'],runtime=q['runtime'],dropped_features=dropped,expected=features['expected'],eligible=len(rows),scientific_qualification=False,**value));atomic_json(root/'cluster-model.json',value);commit(root,['cluster-model.json',*feature_files(root),*names],binding=q['binding'],kind='CLUSTER')
    if not selected:finish(dict(state='FAILED_FIT',reason='NO_NONCONSTANT_REFERENCE_FEATURE'),[]);return
    X=(X[:,selected]-cent[selected])/scale[selected]
    def fit(K,seed,data):
        with warnings.catch_warnings(record=True) as errors:
            warnings.simplefilter('always');model=GaussianMixture(K,covariance_type='diag',n_init=profile['n_init'],max_iter=profile['max_iter'],tol=profile['tol'],reg_covar=profile['reg_covar'],random_state=seed).fit(data)
        return model,[str(w.message) for w in errors]
    candidates=[];models={}
    for K in range(1,min(profile['K_max'],len(X)//profile['objects_per_component'])+1):
        try:
            g,notes=fit(K,profile['seed'],X);score=float(g.bic(X));valid=bool(g.converged_) and np.isfinite(score) and (g.covariances_>0).all();candidates.append(dict(K=K,BIC=score if np.isfinite(score) else None,converged=bool(g.converged_),admissible=bool(valid),iterations=int(g.n_iter_),features=X.shape[1],fit_objects=len(X),features_per_object=X.shape[1]/len(X),parameters=K*(2*X.shape[1]+1)-1,warnings=notes,reason=None if valid else 'NO_CONVERGENCE_OR_COVARIANCE'))
            if valid:models[K]=g
        except (ValueError,FloatingPointError) as error:candidates.append(dict(K=K,BIC=None,converged=False,admissible=False,reason=str(error)))
    if not models:finish(dict(state='FAILED_FIT',reason='NO_ADMISSIBLE_CONVERGED_CANDIDATE',candidates=candidates),[]);return
    winner=min(models,key=lambda k:next(r['BIC'] for r in candidates if r['K']==k));best=next(r['BIC'] for r in candidates if r['K']==winner)
    winner=min(k for k in models if abs(next(r['BIC'] for r in candidates if r['K']==k)-best)<=profile['tie_rtol']*max(1,abs(best)));g=models[winner];baseline=g.predict(X);stability=[]
    def assess(kind,group,train,seed):
        if len(train)<max(2,winner):stability.append(dict(kind=kind,group=str(group),state='INSUFFICIENT_SUPPORT'));return
        try:
            m,notes=fit(winner,seed,X[train]);cost=((g.means_[:,None,:]-m.means_[None,:,:])**2).sum(2);a,b=linear_sum_assignment(cost);mapping=dict(zip(b,a));other=np.array([mapping[int(v)] for v in m.predict(X)])
            stability.append(dict(kind=kind,group=str(group),state='OBSERVED' if m.converged_ else 'FAILED_FIT',agreement=float(np.mean(other==baseline)),ARI=float(adjusted_rand_score(baseline,other)),mean_profile_shift=float(np.mean(np.sqrt(cost[a,b]))),evaluated=len(X),fit_objects=len(train),converged=bool(m.converged_),warnings=notes))
        except ValueError as e:stability.append(dict(kind=kind,group=str(group),state='FAILED_FIT',reason=str(e)))
    for seed in profile['seeds']:assess('SEED',seed,np.arange(len(X)),seed)
    files={r['source_file_id'] for r in rows};kind='LEAVE_ONE_CZI_OUT' if len(files)>1 else 'LEAVE_ONE_SCENE_OUT_TECHNICAL';groups=[r['source_file_id'] if len(files)>1 else r['scene_id'] for r in rows]
    for group in sorted(set(groups)):assess(kind,group,np.array([i for i,s in enumerate(groups) if s!=group]),profile['seed'])
    p=PCA(n_components=min(2,X.shape[1],len(X)),svd_solver='full').fit(X)
    np.savez(root/'model-arrays.npz',means=g.means_.astype(float),covariances=g.covariances_.astype(float),weights=g.weights_.astype(float),scale_center=cent[selected].astype(float),scale_MAD=scale[selected].astype(float),PCA_components=p.components_.astype(float),PCA_center=p.mean_.astype(float),PCA_variance=p.explained_variance_ratio_.astype(float))
    assignments=g.predict(X);profiles=[]
    for k in range(winner):
        use=assignments==k;indices=np.flatnonzero(use);physical={d['name']:[r['values'][d['name']] for r,u in zip(rows,use) if u] for d in defs};posterior=g.predict_proba(X[indices]) if len(indices) else None
        typical=int(indices[np.argmin((((X[indices]-g.means_[k])**2)/g.covariances_[k]).sum(1))]) if len(indices) else None
        margin=posterior[:,k]-np.max(np.delete(posterior,k,axis=1),axis=1) if len(indices) and winner>1 else np.ones(len(indices))
        boundary=int(indices[np.argmin(margin)]) if len(indices) else None
        profiles.append(dict(component=k,count=int(use.sum()),fraction=float(use.mean()),scaled_center=g.means_[k].tolist(),median={n:float(np.median(v)) for n,v in physical.items()} if use.any() else {},IQR={n:np.percentile(v,[25,75]).tolist() for n,v in physical.items()} if use.any() else {},typical_object=rows[typical]['object_key'] if typical is not None else None,boundary_object=rows[boundary]['object_key'] if boundary is not None else None,example_selection='ASSIGNED_COMPONENT_ONLY_MAHALANOBIS_TYPICAL_MIN_POSTERIOR_MARGIN_BOUNDARY'))
    finish(dict(state='FITTED',reason=None,K=winner,selected_features=[defs[j] for j in selected],arrays=dict(file='model-arrays.npz',sha256=file_hash(root/'model-arrays.npz')),candidates=candidates,stability=stability,profiles=profiles,PCA_explained_variance=p.explained_variance_ratio_.tolist(),selection='MIN_BIC_CONVERGED_TIE_SMALLER_K'),['model-arrays.npz'])

if __name__=='__main__':main(sys.argv[1])
