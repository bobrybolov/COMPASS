"""L07 release oracles. Only generated arrays and isolated experiments."""
from collections import Counter
from copy import deepcopy
from unittest.mock import patch

import numpy as np
import pytest

from czi_route import experiment_manager as E, learning_models as M
from czi_route import learning_protocol as P, learning_route_execution as X
from czi_route import learning_check_metrics as metrics, xy_volume_useg as U
from czi_route.analysis_contracts import sealed
from czi_route.core import TARGETS, atomic_json, file_hash
from czi_route.learning_route_calibration import acquired_normalization
from czi_route.remote_contracts import RemoteError, digest, read_json
from czi_route.transfer_metrics import matching
from learning_z_fixture import member
from test_learning_route_execution import freeze, run

T = TARGETS[0]


def test_equal_n_quota_remainders_and_full_search():
    recipe = P.MULTIPROJECT_RECIPE
    def sources(sizes):
        return [dict(id=f'{n}.{k}', biological_unit_id=str(n), native_identity=f'field-{n}-{k}', role='TRAIN')
                for n, size in enumerate(sizes) for k in range(size)]
    for n, xy, orth in [(1, 1800, 5000), (2, 3600, 10000), (4, 7200, 20000), (5, 9000, 25000)]:
        fields = sources([2]*n)
        assert P.dose(fields, 'XY', recipe=recipe)['fixed100_updates'] == xy
        assert P.dose(fields, 'ORTHOGONAL', recipe=recipe)['fixed100_updates'] == orth
    assert P.dose(sources([1, 2]), 'XY', recipe=recipe)['source_shares'] == {
        '0.0': .5, '1.0': .25, '1.1': .25}
    rows = [dict(s, source=s['id']) for s in sources([5, 1])]
    ids = [r['id'] for r in rows]
    visits = Counter()
    for u in range(36*11):
        row, _ = P.sample(rows, ids, 'XY', 42, u, recipe=recipe)
        visits[row['source']] += 1
        if (u+1) % 36 == 0:
            assert visits['1.0'] == (u+1)//2
            sizes = [visits[f'0.{i}'] for i in range(5)]
            assert max(sizes)-min(sizes) <= 1
    fields = sources([2]*4)
    folds = P.folds(fields, dict(history_known=True, source_identities=[], biological_units=[]))
    assert len(folds) == 2
    search = sum(P.dose([s for s in fields if s['id'] in f['fit']], 'XY',
                        recipe=recipe)['fixed100_updates'] for f in folds)
    assert search == 7200
    assert search + P.dose(fields, 'XY', recipe=recipe)['fixed100_updates'] == 14400


def test_normalization_and_matching_oracles():
    # 1,001 equally spaced observations put the two quantiles at 10 and 998.
    w = np.arange(1001, dtype=np.float32).reshape(1, 7, 143)
    clipped, _ = acquired_normalization(w, [7], [7])
    np.testing.assert_array_equal(clipped.ravel()[[10, 998, 504, 1, 999]], [0, 1, .5, 0, 1])
    assert set(matching([[.9, .51], [.55, .4]], .5)) == {(0, 1), (1, 0)}
    truth = np.array([[[1, 5, 0, 13, 0]]], dtype=np.uint32)
    pred = np.array([[[2, 8, 0, 0, 11]]], dtype=np.uint32)
    zero = np.zeros_like(truth)
    for route in ('XY', 'ORTHOGONAL'):
        def score(gt, y):
            return metrics.evaluate(gt, y, np.ones_like(gt), (2., .5, .5), route)
        result = score(truth, pred)
        assert result['AP50'] == result['AP75'] == .5
        a = result['metrics']['AP50']
        assert (a['TP'], a['FP'], a['FN'], a['denominator']) == (2, 1, 1, 4)
        assert score(zero, zero)['AP50'] is None
        assert score(zero, pred)['AP50'] == 0


def test_pairing_is_bound_to_the_actual_animal_and_all_declared_positions():
    slots = [dict(project_id=n, scene_id=str(j), target=T, source_id=n+str(j), biological_unit_id=n)
             for n, count in [('A', 4), ('B', 1)] for j in range(count)]
    ev = dict(targets=[T], route='XY', assembly_mode='XY_ONLY', slots=slots, unknown_rosters=[],
              arms={T:[dict(variant=v) for v in ('BASE', 'CHILD')]}, previous_n={T:['A']}, current_n={T:['B']})
    rows = [dict(s, seat=digest(s), level='XY', variant=v, state='MEASURED',
                 conditions={'support':s['source_id']}, endpoints={},
                 metrics=dict(AP50=int(s['project_id']=='B' and v=='CHILD'), AP75=0))
            for s in slots for v in ('BASE','CHILD')]
    def primary(items):
        return metrics.paired_summary(items, ev)['pairs'][0]['macro']['ALL']['metrics']['AP50']
    assert primary(rows)['full_mean'] == .5
    with pytest.raises(RemoteError):
        primary(rows[:-2])
    with pytest.raises(RemoteError):
        primary(rows[:-1] + [dict(rows[-1], biological_unit_id='A')])
    rows[-1]['state'] = 'HELD'
    assert primary(rows)['full_mean'] is None


def test_synthetic_u0_cache_is_local_exact_and_interruptible(tmp_path):
    py = tmp_path/'bin/python'
    (tmp_path/'source-pin.json').write_text('syn')
    profile = {'environment_kind':'SYNTHETIC', 'method':'U0'}
    data = np.ones((3, 5, 5), np.uint32)
    def call(x=data, p=profile, **kw):
        return U.execute(x, p, tmp_path, py, **kw)
    def stop():
        raise InterruptedError()
    def invoke(x, *_):
        return x.copy(), {'state':'COMPLETE', 'library_calls':1}
    with patch.object(U, '_invoke', side_effect=invoke) as child:
        with U.synthetic_generation():
            y, facts = call()
            y.fill(9)
            with pytest.raises(InterruptedError):
                call(boundary=stop)
            z, reused = call()
            assert np.array_equal(data, z)
            assert reused['synthetic_reuse'] == facts['synthetic_input']
            assert reused['library_calls'] == 0 and child.call_count == 1
            call(data+1)
            call(p=dict(profile, threshold=1))
            for _ in range(2):
                call(p=dict(profile, environment_kind='REAL'))
            assert child.call_count == 5
        call()
        with U.synthetic_generation():
            call()
        assert child.call_count == 7


def test_resealed_receipt_does_not_replace_engine_or_calibration(tmp_path):
    exp = tmp_path/'exp'
    E.create(exp, 'SYN release', managed=True)
    pid = member(exp, 1, targets=[T], size=12)
    root, op, intent, plan = freeze(exp, 'ALL_BASE_FIXED100', [pid], [T])
    done = run(exp, op)
    receipt = root/'route-terminal.json'
    target = done['targets'][T]
    report = read_json(root/target['report']['file'])
    signed = X.verify_for_monitor(exp, op)
    assert X.verify_receipt(exp, op) == done
    for changes in (dict(models=0), dict(fixture=False), dict(CHECK_arrays_read=1),
                    dict(state='CANCELLED'), dict(calibration_ids={}),
                    dict(state='PARTIAL', models=0, targets={T:dict(state='NOT_RETURNED')}),
                    dict(targets={T:dict(target, epochs=20)}),
                    dict(targets={T:dict(target, parent='another')}),
                    dict(targets={T:dict(target, weights=dict(target['weights'], file='../weights'))})):
        atomic_json(receipt, sealed(dict(done, **changes)))
        with pytest.raises(RemoteError):
            X.verify_receipt(exp, op)
    atomic_json(receipt, done)
    assert X.verify_receipt(exp, op) == done
    assert signed != X.verify_for_monitor(exp, op)
    for key, value in [('lr_min', 1e-8), ('lr_last', report['epoch_history'][1]['lr_min'])]:
        damaged = deepcopy(report)
        damaged['epoch_history'][1][key] = value
        with pytest.raises(RemoteError):
            M.validate_route_dose(plan, T, damaged)
    for key, value in [('file','states/other/data'),('sha256','g'*64),('update',0)]:
        damaged = deepcopy(report)
        damaged['checkpoint_history'][0][key] = value
        with pytest.raises(RemoteError):
            M.validate_route_dose(plan, T, damaged)
    # Loss of a separate registered copy cannot be repaired by reopening.
    proof = E.read(exp)['models'][target['model_id']]['weights']
    copy = E.checked(exp, proof)
    saved = copy.with_suffix('.offline')
    before = X.verify_for_monitor(exp, op)
    copy.rename(saved)
    with pytest.raises(RemoteError):
        X.verify_receipt(exp, op)
    assert not copy.exists() and file_hash(saved) == proof['sha256']
    assert X.receipt_stamp(root, intent, done) != before
    saved.rename(copy)
    assert X.verify_receipt(exp, op) == done


def test_monitor_projects_only_identifiers_and_preserves_every_detail():
    from czi_route.learning_monitor_reader import _check_index
    from czi_route.learning_report_views import _details
    from czi_route.ui_text import render, ui
    source = dict(id='s', biological_unit_id='one', target=T, scene_id='field', project_id='p')
    selection = dict(schema='test/2', sources=[dict(source, data={'file':'blob'})], assembly={'bundle':'large'})
    assert _check_index(selection) == dict(schema='test/2', sources=[source])
    assert selection['sources'][0]['data']['file'] == 'blob'
    rows = [[f'n<{k}>', f'MODEL:{k:064x}', None if k == 1 else k] for k in range(72)]
    header = ['n', ui('Вариант'), 'AP50']
    view = render(_details(header, rows, full=False), lambda s: 'Variant' if s=='Вариант' else s)
    assert 'Variant' in view and '<table' not in view and view.count('<br>') == 71
    assert '—' in view and ' ·  0' in view
    assert all(f'n&lt;{k}&gt;' in view and row[1] in view for k,row in enumerate(rows))
    assert _details(header, rows, full=True).count('<td>') == 216
    from czi_route.learning_report_views import check_html
    result = dict(completed_rows=1, expected_rows=1, numeric_complete=True, rows=[
        dict(biological_unit_id='one', target=T, scene_id='field', variant='CHILD',
             metrics=dict(AP50=.5, AP75=0), state='COMPLETE')])
    assert '<td>field</td>' in check_html(result)
