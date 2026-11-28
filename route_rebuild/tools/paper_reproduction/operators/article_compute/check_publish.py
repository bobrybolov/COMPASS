"""Postprocess accepted CHECK only: XY/3D x 50/75, micro and field means, counts/density and exposure."""
from study_inputs import study_value
import argparse
import csv
import fcntl
import subprocess
from collections import defaultdict
from pathlib import Path
from statistics import fmean
from czi_route.core import atomic_json,file_hash
from czi_route.remote_contracts import digest
from intake import PAIR,read


def mean(values):
    values=[x for x in values if x is not None];return fmean(values) if values else None


def exposure(run,model,target):
    old=[study_value('check_publish.l19c9'),study_value('check_publish.l19c20')];all_animals=[study_value('check_publish.l19c43'),study_value('check_publish.l19c52'),*old]
    row=dict(model=model,target=target,initialization='BASE',additional_updates=0,cumulative_finetune_updates=0,
        current_stage_animals=[],inherited_stage_animals=[],updates_per_animal_current={},updates_per_animal_cumulative={},
        updates_per_epoch=None,optimizer_restart=None,exposure_state='KNOWN',dose_group=None,weights_state='READY',
        pretraining_scope='CPSAM_PRETRAINING_NOT_COUNTED_IN_ARTICLE_FINETUNE_DOSE')
    if model=='BASE':return row
    if model.startswith('LOCAL_'):
        animal=model[study_value('check_publish.l26c21'):];local=next(r for r in read(run/'check/inputs.json')['local_models'] if r['animal']==animal and r['target']==target)
        return dict(row,mode=local['mode'],weights_sha256=local['sha256'],current_stage_animals=[animal],additional_updates=None,cumulative_finetune_updates=None,
            exposure_state='HISTORICAL_LOCAL_NOT_UPDATE_MATCHED',dose_group='HISTORICAL_LOCAL')
    card=read(PAIR/'run/targets'/target/'model-card.json');A=card['dose']['fixed100_updates'];assert A==study_value('check_publish.l29c104') and card['dose']['updates_per_epoch']==study_value('check_publish.l29c148')
    if model=='A':return dict(row,additional_updates=A,cumulative_finetune_updates=A,current_stage_animals=old,updates_per_animal_current={a:A/2 for a in old},
        updates_per_animal_cumulative={a:A/2 for a in old},updates_per_epoch=36,optimizer_restart=True,dose_group='ADDITIONAL_3600_FROM_BASE',
        equal_additional_updates_group='A_B3600_C_D_3600',equal_per_animal_exposure_group='A_vs_B7200_1800_PER_TRAINED_ANIMAL',evidence=str(PAIR/'run/targets'/target/'model-card.json'),evidence_sha256=file_hash(PAIR/'run/targets'/target/'model-card.json'))
    branch='B' if model.startswith('B') else model;step=study_value('check_publish.l33c56') if model=='B7200' else study_value('check_publish.l33c84')
    current=old if branch=='D' else all_animals;inherited=old if branch in ('C','D') else []
    allocation={a:step/len(current) for a in current};cumulative={a:allocation.get(a,0)+(A/2 if a in inherited else 0) for a in all_animals}
    manifest=run/'training'/branch/target/f'model-{step}.json'
    return dict(row,initialization='A' if inherited else 'BASE',additional_updates=step,cumulative_finetune_updates=step+(A if inherited else 0),
        current_stage_animals=current,inherited_stage_animals=inherited,updates_per_animal_current=allocation,updates_per_animal_cumulative=cumulative,
        updates_per_epoch=18*len(current),lr_schedule_updates_per_epoch=36,optimizer_restart=True,
        dose_group='CUMULATIVE_7200' if step+(A if inherited else 0)==study_value('check_publish.l40c70') else 'ADDITIONAL_3600_FROM_BASE',
        equal_additional_updates_group='A_B3600_C_D_3600',equal_cumulative_updates_group='B7200_C_D_7200' if step+(A if inherited else 0)==study_value('check_publish.l41c139') else None,
        equal_per_animal_exposure_group='A_vs_B7200_1800_PER_TRAINED_ANIMAL' if model=='B7200' else None,
        weights_state='READY' if manifest.exists() else 'WAIT_COMMITTED_WEIGHTS',evidence=str(manifest) if manifest.exists() else None,
        evidence_sha256=file_hash(manifest) if manifest.exists() else None)


def csvfile(folder,name,rows):
    fields=list(dict.fromkeys(k for r in rows for k in r));path=folder/name;tmp=path.with_suffix('.partial')
    with tmp.open('w',newline='') as stream:
        w=csv.DictWriter(stream,fields);w.writeheader();w.writerows(rows)
    tmp.replace(path)


def _publish(run):
    folder=run/'check';plan=read(folder/'plan.json');expected={digest(r):r for r in plan['roster']};found={};commits=[]
    for path in sorted((folder/'units').glob('*/result.json')):
        r=read(path)
        if r['intake_id']!=plan['inputs_id']:continue
        key=digest(r['logical']);assert key in expected and key not in found
        assert r['operator_sha256']==plan['operator_sha256'] and r['assembly']['recipe_sha256']==plan['assembly_recipe_sha256']
        assert file_hash(path.parent/'masks.npz')==r['masks_sha256']
        p=r['P10'];assert p['N_prediction']-p['N_GT']==p['signed_count_error'] and p['V_um3']>0
        for m in [r['metric_xy'],r['metric_3d']]:
            for name in ['AP50','AP75']:
                x=m['metrics'][name];d=x['TP']+x['FP']+x['FN'];assert x['value']==(x['TP']/d if d else None)
                assert x['TP']+x['FN']==m['positive_instances'] and x['TP']+x['FP']==m['predicted_instances']
        found[key]=r;commits.append(dict(path=str(path),sha256=file_hash(path),masks_sha256=r['masks_sha256']))
    dose={(r['model'],r['target']):exposure(run,r['model'],r['target']) for r in expected.values()}
    groups=defaultdict(list);long_groups=defaultdict(list);rows=[];metric_rows=[]
    for key,logical in expected.items():
        r=found.get(key);d=dose[logical['model'],logical['target']]
        row=dict(**logical,state='COMPLETE' if r else 'NOT_RUN_OR_WAIT_MODEL',AP50=None,AP75=None,XY_AP50=None,XY_AP75=None,
            N_GT=None,N_pred=None,V_common_P10_um3=None,count_error=None,absolute_count_error=None,density_error_mm3=None,absolute_density_error_mm3=None,
            N_split=None,N_merge=None,weights_sha256=None,CZI_SHA256=None,origin=None,unit_key=None,
            additional_updates=d['additional_updates'],cumulative_finetune_updates=d['cumulative_finetune_updates'],training_exposure_state=d['exposure_state'],
            evaluated_animal_in_current_TRAIN=logical['animal'] in d['current_stage_animals'],evaluated_animal_in_inherited_TRAIN=logical['animal'] in d['inherited_stage_animals'])
        if r:
            p=r['P10'];m=r['metric_3d'];row.update(AP50=m['AP50'],AP75=m['AP75'],XY_AP50=r['metric_xy']['AP50'],XY_AP75=r['metric_xy']['AP75'],N_GT=p['N_GT'],N_pred=p['N_prediction'],
                V_common_P10_um3=p['V_um3'],count_error=p['signed_count_error'],absolute_count_error=abs(p['signed_count_error']),density_error_mm3=p['signed_density_error'],absolute_density_error_mm3=abs(p['signed_density_error']),
                N_split=m['split_candidates'],N_merge=m['merge_candidates'],weights_sha256=r['input']['weights_sha256'],CZI_SHA256=r['input']['CZI_SHA256'],origin=r['origin']['kind'],unit_key=r['key'])
        rows.append(row);groups[logical['animal'],logical['target'],logical['model'],logical['input']].append(row)
        for space,name in [('XY','metric_xy'),('3D','metric_3d')]:
            for threshold in (50,75):
                q=dict(**logical,space=space,IoU_threshold=threshold/100,state=row['state'],metric_policy='COMPASS_OBJECT_MATCHING_V2',
                    TP=None,FP=None,FN=None,denominator=None,AP=None,AP_reason='NOT_RUN_OR_WAIT_MODEL',N_GT=None,N_pred=None,count_error=None,absolute_count_error=None,
                    density_error_core_mm3=None,absolute_density_error_core_mm3=None,density_reason='XY_PLANE_INSTANCES_NOT_3D_DENSITY' if space=='XY' else 'NOT_RUN_OR_WAIT_MODEL',
                    N_split=None,N_merge=None,core_volume_um3=None,P10_N_GT=row['N_GT'],P10_N_pred=row['N_pred'],P10_count_error=row['count_error'],P10_absolute_count_error=row['absolute_count_error'],
                    P10_volume_um3=row['V_common_P10_um3'],P10_density_error_mm3=row['density_error_mm3'],P10_absolute_density_error_mm3=row['absolute_density_error_mm3'],
                    weights_sha256=row['weights_sha256'],unit_key=row['unit_key'],additional_updates=row['additional_updates'],cumulative_finetune_updates=row['cumulative_finetune_updates'])
                if r:
                    m=r[name];x=m['metrics'][f'AP{threshold}'];err=m['predicted_instances']-m['positive_instances'];v=r['metric_3d']['core_volume_um3']
                    q.update(TP=x['TP'],FP=x['FP'],FN=x['FN'],denominator=x['denominator'],AP=x['value'],AP_reason=x.get('reason'),N_GT=m['positive_instances'],N_pred=m['predicted_instances'],
                        count_error=err,absolute_count_error=abs(err),N_split=m['split_candidates'],N_merge=m['merge_candidates'],core_volume_um3=v)
                    if space=='3D':q.update(density_error_core_mm3=1e9*err/v,absolute_density_error_core_mm3=1e9*abs(err)/v,density_reason=None)
                    row.update({f'{space}_AP{threshold}_{k}':x[k] for k in ['TP','FP','FN']})
                metric_rows.append(q);long_groups[logical['animal'],logical['target'],logical['model'],logical['input'],space,threshold].append(q)
    metric_summary=[]
    for (animal,target,model,mode,space,threshold),part in long_groups.items():
        done=[r for r in part if r['state']=='COMPLETE'];numeric=[r['AP'] for r in done if r['AP'] is not None];n=len(done);complete=n==len(part);assert len(part)==study_value('check_publish.l99c164')
        counts={k:sum(r[k] for r in done) if done else None for k in ['TP','FP','FN']};den=sum(counts.values()) if done else None
        corev=sum(r['core_volume_um3'] for r in done);p10v=sum(r['P10_volume_um3'] for r in done)
        countdelta=sum(r['count_error'] for r in done);absdelta=sum(r['absolute_count_error'] for r in done);p10delta=sum(r['P10_count_error'] for r in done);p10abs=sum(r['P10_absolute_count_error'] for r in done)
        out=dict(animal=animal,target=target,model=model,input=mode,space=space,IoU_threshold=threshold/100,fields=n,expected=study_value('check_publish.l103c126'),numeric_fields=len(numeric),state='COMPLETE' if complete else 'PARTIAL' if n else 'NOT_RUN',
            AP_micro_full=counts['TP']/den if complete and den else None,AP_micro_available=counts['TP']/den if den else None,
            AP_field_mean_full=mean(numeric) if len(numeric)==study_value('check_publish.l105c62') else None,AP_field_mean_available=mean(numeric),
            AP_full_reason=None if complete and den else 'UNDEFINED_EMPTY_MATCHING' if complete else 'INCOMPLETE_FOUR_CHECK_FIELDS',
            **{k+'_available':v for k,v in counts.items()},**{k+'_full':v if complete else None for k,v in counts.items()},
            N_GT_available=sum(r['N_GT'] for r in done) if done else None,N_pred_available=sum(r['N_pred'] for r in done) if done else None,
            count_signed_error_sum=countdelta if n else None,count_absolute_error_sum=absdelta if n else None,count_MAE_field=absdelta/n if n else None,
            density_signed_error_core_available_mm3=1e9*countdelta/corev if n and space=='3D' else None,density_absolute_error_core_available_mm3=1e9*absdelta/corev if n and space=='3D' else None,
            density_reason='XY_PLANE_INSTANCES_NOT_3D_DENSITY' if space=='XY' else None,core_volume_available_um3=corev if n else None,
            split_candidates_available=sum(r['N_split'] for r in done) if n else None,merge_candidates_available=sum(r['N_merge'] for r in done) if n else None,
            P10_N_GT_available=sum(r['P10_N_GT'] for r in done) if n else None,P10_N_pred_available=sum(r['P10_N_pred'] for r in done) if n else None,
            P10_signed_count_error_sum=p10delta if n else None,P10_absolute_count_error_sum=p10abs if n else None,P10_MAE_field=p10abs/n if n else None,
            P10_volume_available_um3=p10v if n else None,P10_signed_density_error_available_mm3=1e9*p10delta/p10v if n else None,
            P10_absolute_density_error_available_mm3=1e9*p10abs/p10v if n else None,contributors=[r['case'] for r in done],biological_n=1)
        metric_summary.append(out)
    summary=[]
    for key,part in groups.items():
        animal,target,model,mode=key;done=[r for r in part if r['state']=='COMPLETE'];base=dict(animal=animal,target=target,model=model,input=mode,fields=len(done),expected=study_value('check_publish.l120c173'))
        for q in [r for r in metric_summary if (r['animal'],r['target'],r['model'],r['input'])==key]:
            label=q['space']+'_AP'+str(round(q['IoU_threshold']*100))
            for name in ['AP_micro_full','AP_micro_available','AP_field_mean_full','AP_field_mean_available','TP_available','FP_available','FN_available','TP_full','FP_full','FN_full']:
                base[label+'_'+name]=q[name]
        q=next(r for r in metric_summary if (r['animal'],r['target'],r['model'],r['input'])==key and r['space']=='3D' and r['IoU_threshold']==.5)
        base.update(AP50_full=q['AP_field_mean_full'],AP50_available=q['AP_field_mean_available'],AP50_micro_full=q['AP_micro_full'],
            N_GT=q['P10_N_GT_available'],N_pred=q['P10_N_pred_available'],count_error=q['P10_signed_count_error_sum'],absolute_count_error_sum=q['P10_absolute_count_error_sum'],
            V_common_P10_um3=q['P10_volume_available_um3'],density_error_available_mm3=q['P10_signed_density_error_available_mm3'],absolute_density_error_available_mm3=q['P10_absolute_density_error_available_mm3'],
            N_split=q['split_candidates_available'],N_merge=q['merge_candidates_available'],contributors=q['contributors'],biological_n=1)
        summary.append(base)
    pooled=defaultdict(list)
    for r in metric_summary:pooled[r['target'],r['model'],r['input'],r['space'],r['IoU_threshold']].append(r)
    biological=[]
    for key,part in pooled.items():
        target,model,mode,space,threshold=key;complete=all(r['fields']==study_value('check_publish.l135c72') for r in part);values=[r['AP_field_mean_full'] for r in part];numeric=[x for x in values if x is not None]
        sums={k:sum(r[k+'_available'] or 0 for r in part) for k in ['TP','FP','FN']};den=sum(sums.values())
        biological.append(dict(target=target,model=model,input=mode,space=space,IoU_threshold=threshold,expected_animals=len(part),complete_animals=sum(r['fields']==study_value('check_publish.l137c165') for r in part),
            AP_equal_animal_field_mean_full=mean(numeric) if len(numeric)==len(part) else None,AP_equal_animal_field_mean_available=mean(numeric),
            AP_micro_pooled_full=sums['TP']/den if complete and den else None,AP_micro_pooled_available=sums['TP']/den if den else None,
            **sums,fields=sum(r['fields'] for r in part),expected_fields=study_value('check_publish.l140c73')*len(part),scope='DESCRIPTIVE_EQUAL_BIOLOGICAL_N_MEAN_SEPARATE_FROM_POOLED_INSTANCE_MICRO'))
    coverage=dict(expected_inference_fields=len(expected),accepted_inference_fields=len(found),expected_metric_rows=len(expected)*study_value('check_publish.l141c130'),accepted_metric_rows=len(found)*study_value('check_publish.l141c164'),
        by_space_threshold={space+'_'+str(threshold):dict(computed=sum(r['state']=='COMPLETE' and r['space']==space and r['IoU_threshold']==threshold/study_value('check_publish.l142c150') for r in metric_rows),expected=len(expected)) for space in ['XY','3D'] for threshold in [50,75]},
        no_new_prediction=True,XY_density='NA_PLANE_INSTANCES_NOT_3D_DENSITY',core_density='3D_ALL_IDS_ON_NINE_PLANES',P10_density='COMMON_THREE_CHANNEL_TRAIN_GUARD_ON_NINE_GT_PLANES')
    for name,values in [('fields.csv',rows),('summary.csv',summary),('metric_fields.csv',metric_rows),('metric_summary.csv',metric_summary),('biological_summary.csv',biological),('model_exposure.csv',list(dose.values()))]:csvfile(folder,name,values)
    atomic_json(folder/'metric-coverage.json',coverage)
    report=dict(schema='article.check-report/2',plan_id=plan['id'],state='COMPLETE' if len(found)==len(expected) else 'PARTIAL',completed=len(found),expected=len(expected),missing=len(expected)-len(found),
        rows=rows,summaries=summary,metric_summaries=metric_summary,biological_summaries=biological,model_exposure=list(dose.values()),metric_coverage=coverage,commits=commits,
        CHECK_used_for_selection=False,scientific_qualification=False,publication_operator_sha256=file_hash(Path(__file__)),
        limitations=['ARCHIVAL_MODEL_ASSISTED_REFERENCE','ONE_ANIMAL_PER_TIMEPOINT','COMMON_GUARD_FIXED_FROM_TRAIN','P10_COMPLETE_MASK_COHORT_ON_NINE_GT_PLANES_NOT_TOTAL_CELL_NUMBER',
            'XY_COUNTS_ARE_PLANE_INSTANCES_NOT_3D_OBJECTS','FIELD_MEAN_AP_SEPARATE_FROM_TP_FP_FN_MICRO','ADDITIONAL_UPDATE_MATCHING_DIFFERS_FROM_CUMULATIVE_AND_PER_ANIMAL_EXPOSURE'])
    atomic_json(folder/'report.json',report)
    files={p.name:file_hash(p) for p in [folder/'report.json',folder/'fields.csv',folder/'summary.csv',folder/'metric_fields.csv',folder/'metric_summary.csv',folder/'biological_summary.csv',folder/'model_exposure.csv',folder/'metric-coverage.json']}
    atomic_json(folder/'report-commit.json',dict(sha256=files['report.json'],fields_sha256=files['fields.csv'],summary_sha256=files['summary.csv'],files=files,completed=len(found),expected=len(expected)))
    print('CHECK_REPORT',report['state'],len(found),len(expected),'METRIC_ROWS',coverage['accepted_metric_rows'],coverage['expected_metric_rows'],flush=True);return report


def publish(run):
    with (run/'check/publish.lock').open('ab') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        report=_publish(run)
        renderer=run/'check_figures.py';plot_python=Path(study_value('check_publish.l161c57'))
        if renderer.exists():
            manifest=run/'check/figures/manifest.json'
            previous=read(manifest) if manifest.exists() else {}
            fresh=previous.get('source_report_sha256')==file_hash(run/'check/report.json') and previous.get('operator_sha256')==file_hash(renderer) and all((manifest.parent/n).exists() and file_hash(manifest.parent/n)==sha for n,sha in previous.get('files',{}).items())
            if not fresh:
                assert plot_python.exists(),'CHECK plotting runtime unavailable'
                subprocess.run([str(plot_python),'-u','-B',str(renderer),str(run)],check=True)
        return report

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);publish(p.parse_args().run)
