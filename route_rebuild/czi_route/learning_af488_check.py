"""Sealed AF488 CHECK worker with independent matching and physical P10 counts."""
from pathlib import Path
import fcntl

import numpy as np

from . import experiment_manager as E, learning_af488 as AF
from .analysis_contracts import sealed, verify_sealed
from .core import MODEL_SHA256, file_hash
from .remote_contracts import digest, read_json, require
from .xy_volume_acceptance import durable_json

WORK = 'compass.af488-check-work/1'
UNIT = 'compass.af488-check-result/1'
BASELINE = 'compass.af488-train-baseline/1'
TRAIN_WORK = 'compass.af488-train-baseline-work/1'
MEASUREMENTS = ('N_pred','N_GT','V_um3','ap50','ap75','both_empty','splits','merges',
                'volume_metrics','xy_metrics')


def _numerical_assembly(assembly):
    return {**{k:v for k,v in assembly.items() if k not in ('profiles','allowed_project_ids','calibration_sources')},
            'profiles':{AF.TARGET:assembly['profiles'][AF.TARGET]},
            'calibration_sources':[r for r in assembly['calibration_sources'] if r['target']==AF.TARGET]}


def stage_baseline(experiment, destination, project_ids, assembly, weights):
    """Stage accepted TRAIN only. The test set has no role in deriving limits."""
    from . import experiment_comparison as C, experiment_p10 as P10
    from .learning_assembly import freshness
    from .learning_common import preparation
    from .learning_data import require_volume_reference
    from .xy_protocol import PROFILE
    base=E.read(experiment)
    environments={base['projects'][pid]['environment'] for pid in project_ids}
    require(len(set(project_ids))==2 and len(environments)==1,'AF488_TRAIN_LIMITS','Выберите два проекта одной среды.')
    environment=environments.pop()
    require(set(project_ids)<=set(assembly['allowed_project_ids']),'AF488_ASSEMBLY_SCOPE','Сборка должна охватывать оба проекта.')
    freshness(experiment,assembly)
    guard=P10.active(experiment,base,C.read_registry(experiment,base),environment)
    require(guard,'COMMON_P10_UNAVAILABLE','BASE на TRAIN требует общего эталона P10.')
    train=sorted((r for r in E.latest_sources(base) if r['role']=='TRAIN' and r['target']==AF.TARGET
                  and E.canonical(base,r['project_id']) in project_ids),key=lambda r:r['id'])
    geometry=AF.freeze_geometry(experiment,base,train)
    require(len(train)==4 and len({r['native_identity'] for r in train})==4
            and all(sum(g['project_id']==pid for g in geometry.values())==2 for pid in project_ids),
            'AF488_TRAIN_LIMITS','Нужны четыре разных TRAIN, по два на проект.')
    prep=preparation(experiment,project_ids,af488=True)
    root=Path(destination)
    root.mkdir(parents=True,exist_ok=True)
    pool=root/'pool'
    ref=E.capture(pool,weights,expected_sha256=MODEL_SHA256 if environment=='REAL' else None)
    for source in train:
        require_volume_reference(source)
        f=source['data']
        E.capture(pool,E.checked(experiment,f),expected_sha256=f['sha256'])
    value=sealed(dict(schema=TRAIN_WORK,experiment_id=base['experiment_id'],environment=environment,
        preparation_policy=prep['policy'],guard=guard,assembly=_numerical_assembly(assembly),sources=train,
        geometry=geometry,weights=ref,inference=PROFILE,model_engine='FULL_CPSAM' if environment=='REAL' else 'ANALYTICAL',
        **({'window_method':prep['window_method']} if environment=='REAL' else {})))
    file=root/'TRAIN_PLAN.json'
    if file.exists():
        require(read_json(file)==value,'AF488_TRAIN_LIMITS','В папке уже закреплён другой TRAIN.')
    else:
        durable_json(file,value)
    return root


def checked_baseline(experiment, assembly, proof, project_ids, *, prepared=None):
    from . import experiment_comparison as C, experiment_p10 as P10
    from .learning_common import preparation
    from .xy_protocol import PROFILE
    proof=verify_sealed(proof,BASELINE)
    base=E.read(experiment)
    environments={base['projects'][pid]['environment'] for pid in project_ids}
    guard=P10.active(experiment,base,C.read_registry(experiment,base),proof['environment'])
    latest={r['id']:r for r in E.latest_sources(base) if r['role']=='TRAIN' and r['target']==AF.TARGET}
    require(proof['experiment_id']==base['experiment_id'] and environments=={proof['environment']}
            and {r['project_id'] for r in proof['rows']}==set(project_ids)
            and proof['assembly_id']==digest(_numerical_assembly(assembly))
            and proof['inference_id']==digest(PROFILE)
            and guard and proof['p10_reference']==guard['id']
            and (proof['environment']!='REAL' or proof['weights_sha256']==MODEL_SHA256)
            and all(r['source_id'] in latest and latest[r['source_id']]['data']['sha256']==r['data_sha256']
                    and E.canonical(base,latest[r['source_id']]['project_id'])==r['project_id'] for r in proof['rows']),
            'AF488_TRAIN_LIMITS','Отчёт BASE относится к другим TRAIN, W, профилям или P10.')
    AF.freeze_geometry(experiment,base,[latest[r['source_id']] for r in proof['rows']])
    prep=prepared if prepared is not None else preparation(experiment,project_ids,af488=True)
    require(proof['preparation_policy']==prep['policy'] and proof.get('window_method')==prep.get('window_method'),
            'AF488_TRAIN_LIMITS','После расчёта BASE изменилась политика P03 или P05.')
    limits=AF.train_limits(proof['rows'])
    require(limits==proof['limits'],'AF488_TRAIN_LIMITS','Допуски изменились после расчёта BASE.')
    return limits


def stage(experiment, destination, candidate):
    from .learning_data import require_volume_reference
    candidate = AF.read_candidate(candidate)
    operator = candidate['operator']
    base = E.read(experiment)
    guard = AF.validate_candidate_inputs(experiment, base, candidate)
    model = base['models'][operator['model_id']]
    root = Path(destination)/candidate['id']
    root.mkdir(parents=True, exist_ok=True)
    pool = root/'pool'
    weight = model['weights']
    E.capture(pool, E.checked(experiment, weight), expected_sha256=weight['sha256'])
    for source in candidate['check_sources']:
        require_volume_reference(source)
        ref=source['data']
        E.capture(pool, E.checked(experiment, ref), expected_sha256=ref['sha256'])
    value = sealed(dict(schema=WORK, candidate=candidate, guard=guard, weights=weight,
                        model_engine=model['model_engine']))
    path=root/'CHECK_PLAN.json'
    if path.exists():
        require(read_json(path) == value, 'AF488_CHECK_STALE', 'Изменился комплект CHECK.')
    else:
        durable_json(path, value)
    return root


def work_plan(root):
    from .experiment_p10 import validate_profile
    root=Path(root)
    value=verify_sealed(read_json(root/'CHECK_PLAN.json'), WORK)
    candidate=AF.read_candidate(value['candidate'])
    operator=candidate['operator']
    validate_profile(value['guard'],operator['experiment_id'],operator['environment'])
    require(value['guard']['id']==operator['p10_reference'] and value['weights']['sha256']==operator['weights']
            and value['model_engine']==('FULL_CPSAM' if operator['environment']=='REAL' else 'ANALYTICAL'),
            'AF488_CHECK_STALE', 'Входы CHECK не соответствуют закреплённому оператору.')
    return value


def numbers(truth, prediction, support, geometry, native_pitch, guard, *, target=AF.TARGET,
            coordinate_error=None, diagnostics=False):
    from .analysis_field_geometry import Channel, addressed_row, prepare, measure_prepared
    from .analysis_sources import _xy_grid
    from .learning_check_metrics import evaluate
    from .xy_volume_check import reprojection_diagnostic
    from .xy_volume_input import grid
    require(truth.shape == prediction.shape == support.shape and support.dtype == bool
            and truth.dtype == prediction.dtype == np.uint32,
            'AF488_CHECK_GEOMETRY', 'Прогноз и объёмная GT имеют разные сетки.')
    g = _xy_grid(grid(list(truth.shape), geometry['source_z'], geometry['spacing_zyx_um']))
    unit = dict(project_id='CHECK', scene_id='CHECK', target=target, unit_key='CHECK', grid=g,
                native=dict(registration='VERIFIED_SAME_SOURCE_SCENE_AXES', spacing_zyx_um=native_pitch,
                            coordinate_error_xyz_um=[0.,0.,0.] if coordinate_error is None else coordinate_error))
    binding=dict(role='CHECK',geometry='ACQUIRED_RECTILINEAR_VOXEL_INTERSECTION/1',
                 scene_id='CHECK',snapshot_id='CHECK')
    def count(labels):
        channels={target:Channel(unit,support,labels)}
        prepared=prepare(channels,guard)
        measured=measure_prepared(prepared,binding=binding,target_profile='ALL_IDS',donor_profile='ALL_IDS')
        row=addressed_row(measured,target)
        objects=prepared.records[target] if diagnostics else None
        return row,objects
    gt,gt_objects=count(truth)
    pred,pred_objects=count(prediction)
    gt_count,v=(gt['values']['INNER'][k] for k in ('N_P10','V_P10_um3'))
    pred_count,pred_v=(pred['values']['INNER'][k] for k in ('N_P10','V_P10_um3'))
    require(v == pred_v, 'AF488_CHECK_GEOMETRY', 'Опора GT и прогноза должна совпасть.')
    volumetric = evaluate(truth,prediction,support,geometry['spacing_zyx_um'],'ORTHOGONAL')
    xy = reprojection_diagnostic(truth, prediction, support, geometry['spacing_zyx_um'])
    result=dict(N_pred=pred_count, N_GT=gt_count, V_um3=v, ap50=volumetric['AP50'], ap75=volumetric['AP75'],
                both_empty=volumetric['N_GT']==volumetric['N_pred']==0,
                splits=volumetric['split_candidates'], merges=volumetric['merge_candidates'],
                volume_metrics=volumetric, xy_metrics=xy)
    if diagnostics:
        def sizes(objects):
            from collections import Counter
            sizes=Counter(tuple(o['context']['dimensions_xyz_um']) for o in objects if o['observed_complete'])
            trimmed=sum(not o['observed_complete'] for o in objects)
            rejected=Counter(o['guard']['reason'] for o in objects if o.get('guard') and not o['guard']['eligible'])
            return dict(objects=len(objects),truncated=trimmed,truncated_fraction=trimmed/len(objects) if objects else None,
                        complete_bbox_distribution=[dict(size_xyz_um=list(k),objects=n) for k,n in sorted(sizes.items())],
                        individual_guard_reasons=dict(rejected))
        result['count_support']=dict(domain=gt['observed'],role='INNER',frame=gt['guard']['frame'],
            reason=gt['values']['INNER']['reason'],reference_id=gt['guard']['reference_id'],
            GT_ids=gt['values']['INNER']['p10_ids'],predicted_ids=pred['values']['INNER']['p10_ids'],
            GT=sizes(gt_objects),prediction=sizes(pred_objects))
    return result


def read_result(root, *, verify_metrics=False, experiment=None):
    from .learning_data import arrays
    from .xy_volume_input import stack
    root=Path(root)
    plan=work_plan(root)
    candidate=plan['candidate']
    rows=[]
    for source in candidate['check_sources']:
        folder=root/'units'/source['id']
        path=folder/'result.json'
        if not path.is_file():
            continue
        row=verify_sealed(read_json(path),UNIT)
        labels_path=folder/'labels.ome.tif'
        require(row['plan_id']==plan['id'] and row['source_id']==source['id']
                and labels_path.is_file() and not labels_path.is_symlink() and file_hash(labels_path)==row['labels_sha256'],
                'AF488_CHECK_RESULT_CHANGED', 'Прогноз этой единицы CHECK повреждён или относится к другой работе.')
        if verify_metrics:
            pool=root/'pool' if experiment is None else experiment
            _,truth,support=arrays(pool,source)
            labels=stack(labels_path,list(truth.shape))
            native=candidate['check_geometry'][source['id']]
            actual=numbers(truth,labels,support.astype(bool),source['geometry'],native['native_spacing_zyx_um'],plan['guard'])
            require(actual=={k:row[k] for k in MEASUREMENTS},'AF488_CHECK_RESULT_CHANGED',
                    'Числа CHECK не воспроизводятся по полученной маске и зарегистрированной GT.')
        rows.append(row)
    require(not rows or all(r['runtime']==rows[0]['runtime'] for r in rows),
            'AF488_CHECK_RUNTIME','Полученные CHECK рассчитаны в разных средах.')
    return AF.check_report(candidate,rows)


def _backend(root,plan,inference,*,runtime,execution_profile,boundary,target=AF.TARGET,route='XY',pool=None):
    from .learning_backend import FullBackend, SyntheticBackend
    dataset=root/'dataset'
    dataset.mkdir(exist_ok=True)
    durable_json(dataset/'dataset.json',dict(targets={},sources=[]))
    if runtime is None and plan['model_engine']=='FULL_CPSAM':
        from .full_cellpose import runtime_check
        runtime=runtime_check(2)
    engine=FullBackend if plan['model_engine']=='FULL_CPSAM' else SyntheticBackend
    pool=Path(pool) if pool is not None else root/'pool'
    ref=plan['weights']
    weights=E.checked(pool,ref)
    backend=engine(weights,ref['sha256'],pool,dataset,target,route,runtime or {},
                   execution_profile=execution_profile,boundary=boundary)
    try:
        backend.open_weights(weights,ref['sha256'])
        backend.inference_profile=inference
        return backend
    except BaseException:
        backend.close()
        raise


def _predict(root,backend,source,assembly,folder,guard,native,*,useg_python,boundary):
    from .learning_assembly import assemble
    from .learning_data import arrays
    folder.mkdir(parents=True,exist_ok=True)
    pool=root/'pool'
    neutral=dict(source,reference_ready=False)
    image,_,support=arrays(pool,neutral)
    _,xy=backend.predict_source(neutral,folder/'xy')
    labels,receipt=assemble(xy,image,support.astype(bool),neutral,assembly,folder/'assembly',
                            python=useg_python,boundary=boundary)
    require(receipt['state']=='COMPLETE','AF488_CHECK_ASSEMBLY','Частичная объёмная сборка.')
    _,truth,_=arrays(pool,source)
    return labels,numbers(truth,labels,support.astype(bool),source['geometry'],native['native_spacing_zyx_um'],guard)


def execute(root, *, progress=lambda *_:None, boundary=lambda:None, runtime=None, execution_profile=None, useg_python=None):
    from .learning_application import _tiff
    root=Path(root)
    plan=work_plan(root)
    candidate=plan['candidate']
    operator=candidate['operator']
    AF.require_current_executor(operator)
    with (root/'writer.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assembly=dict(operator['assembly'], allowed_project_ids=sorted({r['project_id'] for r in candidate['check_sources']}))
        current=read_result(root)
        if len(current['rows'])==current['expected']:
            return current
        existing={r['source_id']:r for r in current['rows']}
        total=current['expected']
        backend=_backend(root,plan,operator['inference'],runtime=runtime,execution_profile=execution_profile,boundary=boundary)
        try:
            for i,source in enumerate(candidate['check_sources'],1):
                boundary()
                if source['id'] in existing:
                    require(existing[source['id']]['runtime']==backend.runtime,
                            'AF488_CHECK_RUNTIME', 'CHECK требуется продолжить в той же среде.')
                    progress(i,total)
                    continue
                # Both model and assembly see W/support only. GT enters the
                # matching stage after the committed method has run.
                folder=root/'units'/source['id']
                native=candidate['check_geometry'][source['id']]
                labels,result=_predict(root,backend,source,assembly,folder,plan['guard'],native,
                                       useg_python=useg_python,boundary=boundary)
                _tiff(folder/'labels.ome.tif',labels,source['geometry'])
                row=sealed(dict(schema=UNIT,plan_id=plan['id'],candidate_id=candidate['id'],
                    operator_id=operator['id'],source_id=source['id'],project_id=source['project_id'],
                    canonical_project_id=native['project_id'],data_sha256=source['data']['sha256'],
                    runtime=backend.runtime,labels_sha256=file_hash(folder/'labels.ome.tif'),**result))
                durable_json(folder/'result.json',row)
                durable_json(root/'CHECK_REPORT.json',read_result(root))
                progress(i,total)
        finally:
            backend.close()
        return read_result(root)


def execute_baseline(root, *, runtime=None, execution_profile=None, useg_python=None, boundary=lambda:None):
    root=Path(root)
    plan=verify_sealed(read_json(root/'TRAIN_PLAN.json'),TRAIN_WORK)
    AF.require_current_executor(plan)
    sources=plan['sources']
    require(len(sources)==4 and all(s['role']=='TRAIN' and s['target']==AF.TARGET
                and s['environment']==plan['environment'] for s in sources)
            and (plan['environment']!='REAL' or plan['weights']['sha256']==MODEL_SHA256),
            'AF488_TRAIN_LIMITS','BASE для допусков вычисляется только на четырёх TRAIN.')
    with (root/'writer.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assembly=dict(plan['assembly'],allowed_project_ids=sorted({s['project_id'] for s in sources}))
        backend=_backend(root,plan,plan['inference'],runtime=runtime,execution_profile=execution_profile,boundary=boundary)
        try:
            rows=[]
            for source in sources:
                boundary()
                native=plan['geometry'][source['id']]
                _,row=_predict(root,backend,source,assembly,root/'train'/source['id'],plan['guard'],native,
                               useg_python=useg_python,boundary=boundary)
                rows.append(dict(row,source_id=source['id'],project_id=native['project_id'],
                                 data_sha256=source['data']['sha256'],role='TRAIN',arm='BASE'))
        finally:
            backend.close()
        value=sealed(dict(schema=BASELINE,experiment_id=plan['experiment_id'],environment=plan['environment'],
            weights_sha256=plan['weights']['sha256'],preparation_policy=plan['preparation_policy'],
            assembly_id=digest(plan['assembly']),inference_id=digest(plan['inference']),p10_reference=plan['guard']['id'],
            plan_id=plan['id'],runtime=backend.runtime,rows=rows,limits=AF.train_limits(rows),
            **({'window_method':plan['window_method']} if plan.get('window_method') else {})))
        durable_json(root/'TRAIN_BASELINE.json',value)
        return value


def main():
    from argparse import ArgumentParser
    parser=ArgumentParser(description='Execute a sealed AF488 CHECK or its TRAIN calibration.')
    parser.add_argument('folder',type=Path)
    parser.add_argument('--train-baseline',action='store_true')
    parser.add_argument('--runtime',type=Path)
    parser.add_argument('--execution-profile',type=Path)
    parser.add_argument('--useg-python',type=Path)
    args=parser.parse_args()
    runtime=read_json(args.runtime) if args.runtime else None
    profile=read_json(args.execution_profile) if args.execution_profile else None
    options=dict(runtime=runtime,execution_profile=profile,useg_python=args.useg_python)
    result=(execute_baseline(args.folder,**options) if args.train_baseline else execute(args.folder,**options,
            progress=lambda done,total:print(f'{done}/{total}',flush=True)))
    print(result['id'],flush=True)


if __name__=='__main__':
    main()
