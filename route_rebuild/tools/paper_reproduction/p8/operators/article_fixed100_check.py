#!/usr/bin/env python3
"""Pair fixed-100 and published local YX predictions with the same frozen G0."""
import csv
import io
import json
import math
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

import article_fixed100_train as fixed
from czi_route import article_yx_check as check
from czi_route import article_yx_server as server
from czi_route import xy_experiment_roster as roster
from czi_route import xy_experiment_selection as selection
from czi_route.article_yx_gpu import require_gpu
from czi_route.core import MODEL_SHA256, TARGETS, atomic_bytes, atomic_json, file_hash
from czi_route.learning_assembly import SCHEMA, assemble
from czi_route.learning_channel_worker import writer
from czi_route.learning_check_metrics import evaluate
from czi_route.learning_models import accept
from czi_route.remote_contracts import digest, read_json, require
from czi_route.server.resources import admit
from czi_route.server.xy_volume_preflight import require_cpu_qualification


LOCAL_REPORT_SHA256 = 'd29bc00f04f90fd3fd8c4f90bcdde425532b1d31bb330025f5e8842df568892b'
CHECK_INTAKE = 'b4a51e110d9b1db2a02299667cd4e1e37bfb5b82ff94621461b6b787033b8a78'
MARKERS = {'488_soma': 'TH', '647_soma': 'NeuN', 'DAPI_nucleus': 'DAPI'}
SCORES = ('XY_AP50', 'XY_AP75', 'AP50', 'AP75', 'count_error', 'field_MAE', 'P10_field_MAE',
          'density_error_mm3', 'P10_error_mm3', 'split', 'merge')


def published_local(args):
    p = args.prior / 'results' / 'report.json'
    require(file_hash(p) == LOCAL_REPORT_SHA256, 'FIXED100_LOCAL', 'Не совпал архивный отчёт локальных моделей.')
    old = roster.verified(read_json(p))
    rows = {(r['target'], r['case']): roster.verified(r) for r in old['fields'] if r['variant'] == 'LOCAL_Z8'}
    require(len(rows) == 48 and all(r['state'] == 'COMPLETE' for r in rows.values()),
            'FIXED100_LOCAL', 'Нужны 48 полевых результатов локальных моделей с общей сшивкой.')
    return rows


def accepted(args, target):
    terminal = roster.verified(read_json(args.out / 'TRAIN_COMPLETE.json'))
    plan = fixed.fixed_plan(args, target)
    folder = args.out / 'models' / target
    card = accept(folder, plan)
    training = read_json(folder / 'training-report.json')
    report = fixed.bind_g0(args, target)
    require(terminal['weights'][target] == card['sha256'] and card['epochs'] == 100
            and card['updates'] == 7200 and training['mode'] == plan['mode'] == 'FIXED_100',
            'FIXED100_CHECK', 'Вес, режим или доза не совпали с завершённым обучением.')
    return card, report


def field_scores(args, target, card, report, profile, boundary, progress):
    intake, guard = check.cases(args.root)
    require(intake['sha256'] == CHECK_INTAKE, 'FIXED100_INTAKE', 'Другая редакция CHECK.')
    locals_ = published_local(args)
    train = report['binding']['roster']
    authority = dict(schema=SCHEMA, experiment_id=train['experiment_id'], allowed_project_ids=sorted(train['members']),
                     profiles={target: selection.materialize(report)},
                     calibration_sources=[dict(id=f['source_id'], native_identity=f['native_identity'], target=target)
                                          for f in train['fields']], base_root_sha256=MODEL_SHA256,
                     selection_sha256=report['sha256'], CHECK_selection=False, scientific_qualification=False)
    for r in (v for v in intake['frames'] if v['target'] == target):
        boundary()
        local = locals_[target, r['check_field']]
        source_key = local['binding']
        require(source_key['field'] == r['field_key'] and source_key['intake'] == CHECK_INTAKE
                and source_key['z_selection'] == report['sha256'] and local['project'] == r['project']
                and local['local_mode'] == r['local_mode'] and local['week'] == int(r['week']),
                'FIXED100_PAIR', 'Локальная оценка не соответствует полю, режиму или G0.')
        binding = dict(case=r['check_field'], field=r['field_key'], target=target, intake=CHECK_INTAKE,
                       G0=report['sha256'], fixed_weights=card['sha256'], local_weights=r['local_model_sha256'],
                       local_score=local['sha256'], gt_and_W=r['hashes']['case'], context=r['context_Z_0based'],
                       fixed_plan=card['plan_sha256'], program=file_hash(Path(__file__)))
        dest = args.out / 'comparison' / target / (r['check_field'] + '.json')
        if dest.exists():
            saved = roster.verified(read_json(dest))
            require(saved['binding'] == binding, 'FIXED100_STALE', 'Сохранённое сравнение относится к другому входу.')
            continue
        z = json.loads(r['context_Z_0based'])
        core = json.loads(r['core_Z_0based'])
        require(len(z) == 13 and z[2:-2] == core, 'FIXED100_Z', 'Нужны те же 13 контекстных и 9 размеченных Z.')
        ix = [z.index(k) for k in core]
        sp = json.loads(r['spacing_zyx_um'])
        with np.load(check.file(args.root, r, 'case'), allow_pickle=False) as arrays:
            image, gt, support = (arrays[x + target] for x in ('W_', 'GT_', 'SUPPORT_'))
        xy = check.load_volume(check.pred_path(args.out, r), check.pred_binding(r, card))
        require(xy.shape == image.shape and xy.dtype == np.uint32, 'FIXED100_XY', 'Другая геометрия YX-прогноза.')
        source = dict(id=digest(binding), project_id=r['project_id'], scene_id=r['scene_id'], target=target,
                      environment='REAL', geometry=dict(source_z=z, spacing_zyx_um=sp))
        with TemporaryDirectory(dir=args.out, prefix='g0-') as scratch:
            full, diag = assemble(xy, image, np.ones(image.shape, np.uint8), source, authority, Path(scratch),
                                  python=profile['useg_python'], boundary=boundary, progress=progress, core_indices=ix)
            require(diag['state'] == 'COMPLETE', 'FIXED100_G0', 'Неполная сборка G0.')
            volume = full[ix]
        v = evaluate(gt, volume, support, sp, 'ORTHOGONAL')
        vx = check.counts(evaluate(gt, xy[ix], support, sp, 'XY'))
        gt_p10, frame = check.p10(gt, r, support, guard)
        pred_p10, pred_frame = check.p10(volume, r, support, guard)
        domain = float(support.sum() * np.prod(sp))
        require(v['N_GT'] == local['N_GT'] and gt_p10 == local['P10_N_GT']
                and frame == pred_frame and math.isclose(frame, local['P10_volume_um3'], rel_tol=1e-10)
                and math.isclose(domain, local['volume_um3'], rel_tol=1e-10),
                'FIXED100_DOMAIN', 'Число GT или физические знаменатели двух моделей различаются.')
        new = dict(volume=check.counts(v), xy=vx, N_GT=v['N_GT'], N_pred=v['N_pred'], error=v['count_error'],
                   MAE=abs(v['count_error']), split=v['split_candidates'], merge=v['merge_candidates'], volume_um3=domain,
                   density_error_mm3=1e9*v['count_error']/domain, P10_volume_um3=frame, P10_N_GT=gt_p10,
                   P10_N_pred=pred_p10, P10_error_mm3=1e9*(pred_p10-gt_p10)/frame)
        reference = {key: local[key] for key in new}
        atomic_json(dest, roster.seal(dict(binding=binding, state='COMPLETE', week=int(r['week']), project=r['project'],
                    marker=MARKERS[target], local_mode=r['local_mode'], fixed_mode='FIXED_100',
                    fixed=new, local=reference)))


def worker(args):
    profile, = [p for p in read_json(args.workspace / 'profiles.json') if p['id'] == args.profile]
    target = args.target
    _, boundary, progress = fixed.hooks(args, target, args.stage)
    boundary()
    card, report = accepted(args, target)
    if args.stage == 'predict':
        op = 'CHECK_EXPERIMENT'
        require_gpu(args.workspace, profile, op)
    else:
        require(args.stage == 'score', 'FIXED100_STAGE', 'Неизвестный этап CHECK.')
        op = 'ASSEMBLE_XY_3D'
        require_cpu_qualification(args.workspace, profile, op)
    lease, _ = admit(args.workspace, profile, op)
    try:
        if args.stage == 'predict':
            check.predict(args.root, args.out, target, profile, boundary=boundary, progress=progress,
                          bundle={target: (card, report)})
        else:
            field_scores(args, target, card, report, profile, boundary, progress)
    finally:
        lease.close()


def aggregate(rows):
    result = {}
    for scope, prefix in [('volume', ''), ('xy', 'XY_')]:
        for ap in ('AP50', 'AP75'):
            tp, fp, fn = [sum(r[scope][ap + '_' + k] for r in rows) for k in ('TP', 'FP', 'FN')]
            result.update({prefix + ap + '_' + k: v for k, v in zip(('TP', 'FP', 'FN'), (tp, fp, fn))})
            result[prefix + ap] = tp / (tp + fp + fn) if tp + fp + fn else None
    for key in ('N_GT', 'N_pred', 'volume_um3', 'P10_N_GT', 'P10_N_pred', 'P10_volume_um3', 'split', 'merge'):
        result[key] = sum(r[key] for r in rows)
    n = len(rows)
    result['count_error'] = sum(r['error'] for r in rows)
    result['field_MAE'] = sum(r['MAE'] for r in rows) / n
    result['P10_field_MAE'] = sum(abs(r['P10_N_pred']-r['P10_N_GT']) for r in rows) / n
    result['density_error_mm3'] = 1e9 * result['count_error'] / result['volume_um3']
    result['P10_error_mm3'] = 1e9 * (result['P10_N_pred']-result['P10_N_GT']) / result['P10_volume_um3']
    return result


def paired(meta, records):
    row = dict(meta)
    f, l = [aggregate([x[k] for x in records]) for k in ('fixed', 'local')]
    row.update({'fixed_' + k: v for k, v in f.items()})
    row.update({'local_' + k: v for k, v in l.items()})
    for k in SCORES:
        row['delta_' + k] = f[k]-l[k] if f[k] is not None and l[k] is not None else None
    return row


def table(dest, rows):
    text = io.StringIO()
    w = csv.DictWriter(text, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
    atomic_bytes(dest, text.getvalue().encode('utf-8-sig'))


def publish(args, cards):
    intake, _ = check.cases(args.root)
    fields, mice, summary = [], [], []
    directory = args.out / 'results'
    for target in TARGETS:
        rows = []
        for field in [r for r in intake['frames'] if r['target'] == target]:
            rec = roster.verified(read_json(args.out / 'comparison' / target / (field['check_field'] + '.json')))
            b = rec['binding']
            require(rec['state'] == 'COMPLETE' and b['target'] == target and b['case'] == field['check_field']
                    and b['G0'] == fixed.G0_REPORTS[target] and b['fixed_weights'] == cards[target]['sha256']
                    and b['local_weights'] == field['local_model_sha256'], 'FIXED100_COVERAGE', 'Пропуск или другая версия пары.')
            rows.append(rec)
            fields.append(paired(dict(marker=MARKERS[target], project=rec['project'], week=rec['week'],
                         field=b['case'], local_mode=rec['local_mode'], G0_sha256=b['G0'], fixed_sha256=b['fixed_weights'],
                         local_sha256=b['local_weights'], GT_and_W_sha256=b['gt_and_W']), [rec]))
        for week in (1, 4, 6, 8):
            part = [r for r in rows if r['week'] == week]
            require(len(part) == 4 and len({r['local_mode'] for r in part}) == 1, 'FIXED100_COVERAGE', 'Нужны 4 CHECK на мышь.')
            mice.append(paired(dict(marker=MARKERS[target], week=week, fields=len(part), local_mode=part[0]['local_mode']), part))
        by_mouse = [r for r in mice if r['marker'] == MARKERS[target]]
        for k in SCORES:
            supported = [m for m in by_mouse if m['delta_' + k] is not None]
            values = {method: (sum(m[method + '_' + k] for m in supported) / len(supported) if supported else None)
                      for method in ('fixed', 'local', 'delta')}
            summary.append(dict(marker=MARKERS[target], metric=k, mice=len(supported), expected_mice=4, **values))
    require(len(fields) == 48 and len({f['field'] for f in fields}) == 16 and len(mice) == 12,
            'FIXED100_COVERAGE', 'Состав CHECK неполон.')
    for name, data in [('fields', fields), ('per_mouse', mice), ('equal_mouse', summary)]:
        table(directory / (name + '.csv'), data)
    result = roster.seal(dict(schema='compass.fixed100-pooled-yx-comparison/1', state='COMPLETE', train=8, check=16,
                          field_channel_pairs=48, local_models=12, computations='fixed pooled minus as-deployed local, same W/G0/GT',
                          acquisition_window='13 observed input planes, central 9 annotated', method_reports=fixed.G0_REPORTS,
                          init_sha256=MODEL_SHA256, weights={t: c['sha256'] for t, c in cards.items()},
                          local_report_file_sha256=LOCAL_REPORT_SHA256, check_intake_sha256=CHECK_INTAKE,
                          tables={name: file_hash(directory / name) for name in ('fields.csv', 'per_mouse.csv', 'equal_mouse.csv')},
                          scientific_qualification=False))
    fixed.store_once(directory / 'report.json', result)
    print(result['state'], result['field_channel_pairs'], flush=True)


def main():
    args = fixed.arguments()
    if args.action == 'worker':
        worker(args)
        return
    require(time.time() < args.deadline and not (args.out / 'PAUSE').exists(), 'FIXED100_LIMIT', 'Истёк срок или запрошена пауза.')
    with writer(args.out):
        cards = {t: accepted(args, t)[0] for t in TARGETS}
        inventory = server.inventory(args.root)
        require(inventory['train_fields'] == 8 and inventory['check_fields'] == 16, 'FIXED100_ROSTER', 'Неполный состав исследования.')
        published_local(args)
        gpus, cpu = fixed.devices(args)
        script = Path(__file__).resolve()
        fixed.dispatch(args, 'predict', gpus, script)
        fixed.dispatch(args, 'score', [cpu], script)
        publish(args, cards)


if __name__ == '__main__':
    main()
