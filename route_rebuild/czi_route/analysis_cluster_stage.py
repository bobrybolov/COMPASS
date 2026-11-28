"""One declared reference, shared frozen transforms and per-domain cluster totals."""
from pathlib import Path
from .analysis_contracts import *
from .analysis_features import feature_rows
from .analysis_feature_io import save_assignments
from .analysis_clusters import fit_clusters,apply_clusters,read_model,DEFAULT_PYTHON


def execute(root,p,results,cohort,boundary,progress):
    root=Path(root);selected=set(cohort['included_scenes']);groups=sorted({u['analysis_group'] for u in p['units']});reference_group=p['profiles'].get('cluster_reference_group') or (groups[0] if len(groups)==1 else None);out=[]
    predecessor=cohort.get('supersedes');frozen_rows=[]
    if cohort.get('cluster_policy')=='REUSE_FROZEN_REFERENCE_ONLY':
        for path in [root/'clusters.json',root/'clusters'/str(predecessor)/'snapshot.json']:
            if path.is_file():
                snapshot=read(path)
                if snapshot.get('cohort_id')==predecessor:frozen_rows=snapshot['rows'];break
    def objects(group=None):
        for u in p['units']:
            if u['key'] in results and u['scene_id'] in selected and (group is None or u['analysis_group']==group):yield from iter_rows(root/'units'/u['key'],results[u['key']]['objects'])
    for target in sorted({u['target'] for u in p['units']}):
        for joint in (False,True):
            boundary();mode='MORPHOLOGY_FLUORESCENCE' if joint else 'MORPHOLOGY';progress(stage='CLUSTERS',target=target,mode=mode);dest=root/'clusters'/cohort['id']/target/('joint' if joint else 'morphology');dest.mkdir(parents=True,exist_ok=True);ref=p['profiles'].get('cluster_models',{}).get(target+':'+mode)
            if not ref and p['profiles'].get('cluster_fit_policy')=='FROZEN_ONLY':
                out.append(dict(target=target,mode=mode,state='NOT_RUN',reason='FROZEN_CLUSTER_MODEL_UNAVAILABLE; QC_DOES_NOT_REFIT'));continue
            inherited=False
            if not ref and cohort.get('cluster_policy')=='REUSE_FROZEN_REFERENCE_ONLY':
                previous=next((r for r in frozen_rows if r.get('target')==target and r.get('mode')==mode and r.get('model')),None)
                model_path=Path(previous['model']) if previous else root/'clusters'/str(predecessor)/target/('joint' if joint else 'morphology')/'cluster-model.json'
                if not model_path.is_file():
                    out.append(dict(target=target,mode=mode,state='NOT_RUN',reason='FROZEN_PREDECESSOR_CLUSTER_MODEL_UNAVAILABLE; QC_DOES_NOT_REFIT'));continue
                ref=file_binding(model_path);inherited=True
            if ref:
                path=check_binding(ref);model=read_model(path);require(model.get('target')==target and model.get('feature_mode')==mode,'CLUSTER_MODEL_TARGET','Замороженная модель другого канала/признаков.');model_path=path
            elif reference_group:
                f=feature_rows(objects(reference_group),target,joint=joint,reference=True)
                try:model=fit_clusters(f,dict(cohort_id=cohort['id'],analysis_group=reference_group,role='PROJECT_DESCRIPTIVE_NOT_INDEPENDENT_CHECK'),destination=dest,python=p['profiles'].get('cluster_python',str(DEFAULT_PYTHON)),boundary=boundary,maximum_seconds=max(1,read(root/'budget.json')['deadline_utc']-__import__('time').time()),resource_budget=p['resources']);model_path=dest/'cluster-model.json'
                except RouteError as error:
                    if error.code in ('ANALYSIS_CLUSTER_RAM','ANALYSIS_CLUSTER_SWAP','ANALYSIS_CLUSTER_LIMIT'):
                        from .analysis import Held
                        raise Held('PAUSED',error.code) from error
                    out.append(dict(target=target,mode=mode,state='UNSUPPORTED',reason=error.code));continue
            else:out.append(dict(target=target,mode=mode,state='UNSUPPORTED',reason='SELECT_ONE_DECLARED_REFERENCE_VARIANT_OR_FROZEN_MODEL'));continue
            apply_features=feature_rows(objects(),target,joint=joint,definitions=model.get('selected_features'))
            try:application=apply_clusters(apply_features,model_path)
            except RouteError as error:out.append(dict(target=target,mode=mode,state='UNSUPPORTED',reason=error.code,model_id=model['id']));continue
            save_assignments(dest,application);assignment_by_key={r['object_key']:r for r in application['rows']};summaries=[]
            for group in groups:
                eligible=assigned=0;volume=0.;counts={k:0 for k in range(model.get('K',0))};numeric_scenes=[]
                for u in p['units']:
                    if u['key'] not in results or u['target']!=target or u['analysis_group']!=group or u['scene_id'] not in selected:continue
                    r=results[u['key']];domain=r['domains'].get('T_COMMON') or r['domains'].get('COMMON_ROI') or r['domains'].get('GUARD')
                    if not domain:continue
                    eligible+=len(domain['summary']['object_ids']);volume+=domain['summary']['volume_um3'];numeric_scenes.append(u['scene_id']);ids=set(domain['summary']['object_ids'])
                    for o in iter_rows(root/'units'/u['key'],r['objects']):
                        a=assignment_by_key.get(o['object_key'])
                        if o['id'] in ids and a:counts[a['component']]+=1;assigned+=1
                summaries.append(dict(analysis_group=group,eligible=eligible,assigned=assigned,assignment_coverage=assigned/eligible if eligible else None,counting_volume_um3=volume,scenes=numeric_scenes,clusters=[dict(component=k,count=n,fraction_among_assigned=n/assigned if assigned else None,density_per_mm3=1e9*n/volume if volume else None) for k,n in counts.items()],density_scope='ASSIGNED_SUBSET_ON_SAME_NAMED_COUNTING_SUPPORT',biological_n=1))
            atomic_json(dest/'population-summary.json',sealed(dict(rows=summaries,model_id=model['id'])))
            out.append(dict(target=target,mode=mode,state=model['state'],reason=model.get('reason'),model=str(model_path.resolve()),model_id=model['id'],reference_group='FROZEN_COHORT_PREDECESSOR' if inherited else reference_group if not ref else 'FROZEN_EXTERNAL_MODEL',assignments=str((dest/'assignments.json').relative_to(root)),population_summary=str((dest/'population-summary.json').relative_to(root)),assigned=application.get('assigned',0),expected=application.get('expected',0),K=model.get('K'),profile=model.get('profiles',[]),PCA_explained_variance=model.get('PCA_explained_variance',[])))
    snapshot=sealed(dict(cohort_id=cohort['id'],rows=out));atomic_json(root/'clusters'/cohort['id']/'snapshot.json',snapshot);return snapshot
