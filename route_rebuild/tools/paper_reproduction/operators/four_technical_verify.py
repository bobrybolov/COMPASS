"""Independent readback of delivered CSV formulae, missingness, and output hashes."""
from study_inputs import study_value
import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
DATA=ROOT/'07_tables/data'


def read(name):
    with (DATA/('four_technical_'+name+'.csv')).open(encoding='utf-8',newline='') as f:
        return list(csv.DictReader(f))


def close(a,b):
    assert math.isclose(float(a),float(b),rel_tol=1e-10,abs_tol=1e-12),(a,b)


def main():
    receipt=json.loads((DATA/'four_technical_verification.json').read_text())
    for path,expected in receipt['outputs'].items():
        content=(ROOT/path).read_bytes()
        assert len(content)==expected['bytes']
        assert hashlib.sha256(content).hexdigest()==expected['sha256'],path
    fields=read('check_native_fields')
    assert len(fields)==study_value('four_technical_verify.l29c24')
    assert len({(r['animal'],r['scene_id'],r['target'],r['arm'],r['metric']) for r in fields})==study_value('four_technical_verify.l30c96')
    groups=defaultdict(list)
    for r in fields:
        tp,fp,fn=[int(r[k]) for k in ('TP','FP','FN')]
        close(r['denominator'],tp+fp+fn)
        close(r['value'],tp/(tp+fp+fn))
        close(r['N_GT'],tp+fn);close(r['N_pred'],tp+fp)
        close(r['count_error'],fp-fn)
        close(r['density_error_core_mm3'],1e9*(fp-fn)/float(r['V_core_um3']))
        groups[r['animal'],r['target'],r['arm'],r['metric']].append(r)
    for r in read('check_native_summary'):
        rows=groups[r['animal'],r['target'],r['arm'],r['metric']]
        assert len(rows)==study_value('four_technical_verify.l42c26')
        close(r['AP_macro'],sum(float(x['value']) for x in rows)/4)
        tp,fp,fn=[sum(int(x[k]) for x in rows) for k in ('TP','FP','FN')]
        close(r['AP_micro'],tp/(tp+fp+fn))
    windows=read('windows')
    assert len(windows)==study_value('four_technical_verify.l47c25')
    assert Counter(r['animal'] for r in windows)==dict(zip([study_value('four_technical_verify.l48c60'),study_value('four_technical_verify.l48c69'),study_value('four_technical_verify.l48c78'),study_value('four_technical_verify.l48c89')],[study_value('four_technical_verify.l48c100'),study_value('four_technical_verify.l48c104'),study_value('four_technical_verify.l48c108'),study_value('four_technical_verify.l48c112')]))
    assert len({(r['animal'],r['scene_id']) for r in windows})==study_value('four_technical_verify.l49c64')
    for r in windows:
        planes=json.loads(r['core_source_z'])
        assert len(planes)==study_value('four_technical_verify.l52c28')
        close(r['core_start_1based'],min(planes)+1)
    matrix=read('transfer_matrix_coverage')
    assert len(matrix)==study_value('four_technical_verify.l55c24')
    assert sum(bool(r['AP50_macro']) for r in matrix)==study_value('four_technical_verify.l56c55')
    assert all(r['AP50_macro']=='' and r['fields']=='0' for r in matrix if r['state']=='NOT_RUN_LOCAL')
    train=read('training_summary')
    assert len(train)==study_value('four_technical_verify.l59c23')
    assert all(r['CHECK_used']=='False' for r in train)
    failed=[r for r in train if r['state']=='NO_INNER_GAIN']
    assert len(failed)==1 and failed[0]['animal']==study_value('four_technical_verify.l62c51') and failed[0]['target']=='647_soma' and failed[0]['selected_epochs']==''
    curves=read('training_events')
    assert len(curves)==study_value('four_technical_verify.l64c24')
    assert {(r['animal'],r['target']) for r in curves}=={(a,t) for a in [study_value('four_technical_verify.l65c73'),study_value('four_technical_verify.l65c82'),study_value('four_technical_verify.l65c91'),study_value('four_technical_verify.l65c102')] for t in ['488_soma','647_soma','DAPI_nucleus']}
    for name,pred,gt,volume,error in [('pair_factorial_transfer_fields','N_pred_P10','N_GT_P10','V_um3','signed_error_mm3'),
                                    ('pooled_pair_fields','N_pred_P10','N_GT_P10','V_P10_um3','density_error_P10_mm3')]:
        for r in read(name):close(r[error],1e9*(int(r[pred])-int(r[gt]))/float(r[volume]))
    assert Counter((r['scope'],r['state']) for r in read('p18_window_status'))=={('P18_CURRENT','MISSING'):study_value('four_technical_verify.l69c107'),('HISTORICAL_CONTEXT','HISTORICAL_CONTEXT'):study_value('four_technical_verify.l69c156')}
    print(json.dumps(dict(state='DELIVERED_TABLES_AND_HASHES_VERIFIED',output_hashes=len(receipt['outputs']),
                          check_AP_rows=study_value('four_technical_verify.l71c40'),fields=study_value('four_technical_verify.l71c51'),training_fold_points=study_value('four_technical_verify.l71c76'),
                          transfer_cells=48,filled_archival_cells=18,missing_cells=study_value('four_technical_verify.l72c83'),
                          scientific_validation='NOT_ESTABLISHED_BY_THIS_READBACK'),ensure_ascii=False,indent=2))


if __name__=='__main__':main()
