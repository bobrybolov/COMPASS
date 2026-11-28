"""Independent arithmetic readback of the committed technical CSV report; no prediction."""
from study_inputs import study_value
from pathlib import Path
from collections import defaultdict
import csv,json,hashlib,math,time,argparse


def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def close(x,y):assert math.isclose(float(x),float(y),rel_tol=2e-12,abs_tol=2e-10),(x,y)
def read(p):
    with p.open() as f:return list(csv.DictReader(f))


def main(folder):
    commit=json.loads((folder/'report-commit.json').read_text());assert commit['completed']==commit['expected']==study_value('check_verify_report.l14c113')
    assert all(sha(folder/n)==s for n,s in commit['files'].items())
    fields=read(folder/'metric_fields.csv');summary=read(folder/'metric_summary.csv');biology=read(folder/'biological_summary.csv')
    assert len(fields)==study_value('check_verify_report.l17c24') and len(summary)==study_value('check_verify_report.l17c47') and len(biology)==study_value('check_verify_report.l17c69')
    keys=['animal','target','model','input','space','IoU_threshold'];groups=defaultdict(list)
    for r in fields:
        assert r['state']=='COMPLETE';groups[tuple(r[k] for k in keys)].append(r)
        tp,fp,fn=[int(r[k]) for k in ['TP','FP','FN']];assert int(r['denominator'])==tp+fp+fn
        if tp+fp+fn:close(r['AP'],tp/(tp+fp+fn))
        assert int(r['N_GT'])==tp+fn and int(r['N_pred'])==tp+fp
        d=int(r['N_pred'])-int(r['N_GT']);assert int(r['count_error'])==d and int(r['absolute_count_error'])==abs(d)
        pd=int(r['P10_N_pred'])-int(r['P10_N_GT']);assert int(r['P10_count_error'])==pd and int(r['P10_absolute_count_error'])==abs(pd)
        close(r['P10_density_error_mm3'],1e9*pd/float(r['P10_volume_um3']));close(r['P10_absolute_density_error_mm3'],1e9*abs(pd)/float(r['P10_volume_um3']))
        if r['space']=='XY':assert r['density_error_core_mm3']=='' and r['density_reason']=='XY_PLANE_INSTANCES_NOT_3D_DENSITY'
        else:close(r['density_error_core_mm3'],1e9*d/float(r['core_volume_um3']))
    for r in summary:
        g=groups[tuple(r[k] for k in keys)];assert len(g)==int(r['fields'])==int(r['expected'])==study_value('check_verify_report.l30c97') and r['state']=='COMPLETE'
        sums={k:sum(int(q[k]) for q in g) for k in ['TP','FP','FN','count_error','absolute_count_error','N_split','N_merge','P10_count_error','P10_absolute_count_error']}
        for k in ['TP','FP','FN']:assert int(r[k+'_full'])==sums[k]
        close(r['AP_micro_full'],sums['TP']/sum(sums[k] for k in ['TP','FP','FN']));close(r['AP_field_mean_full'],sum(float(q['AP']) for q in g)/4)
        assert int(r['count_signed_error_sum'])==sums['count_error'] and int(r['count_absolute_error_sum'])==sums['absolute_count_error']
        close(r['count_MAE_field'],sums['absolute_count_error']/4)
        assert int(r['split_candidates_available'])==sums['N_split'] and int(r['merge_candidates_available'])==sums['N_merge']
        volume=sum(float(q['P10_volume_um3']) for q in g);close(r['P10_volume_available_um3'],volume)
        close(r['P10_signed_density_error_available_mm3'],1e9*sums['P10_count_error']/volume)
        close(r['P10_absolute_density_error_available_mm3'],1e9*sums['P10_absolute_count_error']/volume)
    bk=keys[1:];bg=defaultdict(list)
    for r in summary:bg[tuple(r[k] for k in bk)].append(r)
    for r in biology:
        g=bg[tuple(r[k] for k in bk)];assert len(g)==int(r['complete_animals'])==int(r['expected_animals'])
        close(r['AP_equal_animal_field_mean_full'],sum(float(q['AP_field_mean_full']) for q in g)/len(g))
        counts={k:sum(int(q[k+'_full']) for q in g) for k in ['TP','FP','FN']}
        for k,v in counts.items():assert int(r[k])==v
        close(r['AP_micro_pooled_full'],counts['TP']/sum(counts.values()))
    out=dict(state='FULL_CSV_INDEPENDENT_ARITHMETIC_READBACK_PASS',fields=study_value('check_verify_report.l48c74'),metric_fields=study_value('check_verify_report.l48c92'),metric_summary_groups=study_value('check_verify_report.l48c119'),biological_summary_groups=180,
        verified='TP_FP_FN_AP_MICRO_FIELD_MEAN_SIGNED_ABSOLUTE_COUNT_CORE_DENSITY_P10_SPLIT_MERGE_EQUAL_ANIMAL_VS_POOLED',
        report_commit_sha256=sha(folder/'report-commit.json'),operator_sha256=sha(Path(__file__)),source_files=commit['files'],utc=time.time(),no_new_inference=True)
    (folder/'final-arithmetic-verification.json').write_text(json.dumps(out,indent=2));print(out['state'])

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('folder',type=Path);main(p.parse_args().folder)
