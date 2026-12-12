"""Resumeable BASE/TRAIN and CHECK over identical, sealed physical count supports."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
import fcntl
import os
import shutil

from . import experiment_manager as E, learning_channel_validation as V
from . import learning_density_check as D
from .analysis_contracts import sealed, verify_sealed
from .core import file_hash
from .learning_af488_check import _backend, numbers
from .learning_check_metrics import POLICY
from .remote_contracts import RemoteError, digest, read_json, require
from .xy_volume_acceptance import durable_json

UNIT='compass.channel-density-unit/1'
PREDICTION='compass.channel-density-prediction/1'
MEASUREMENT='compass.channel-density-measurement/1'
EXECUTOR='ACQUIRED_XY_FROZEN_ASSEMBLY/1'


@contextmanager
def writer(folder):
    with (Path(folder)/'writer.lock').open('a+b') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RemoteError('CHANNEL_WORK_BUSY','Эта папка уже вычисляется или принимает результат.') from error
        yield


def _atomic_tiff(path,labels,geometry):
    from .learning_application import _tiff
    temp=path.with_name('.'+str(uuid4())+'.tif')
    try:
        _tiff(temp,labels,geometry)
        with temp.open('rb') as stream:
            os.fsync(stream.fileno())
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def _copy_mask(source,dest,expected):
    temp=dest.with_name('.'+str(uuid4())+'.tif')
    try:
        shutil.copyfile(source,temp)
        require(file_hash(temp)==expected,'CHANNEL_WORK_RETURN','Маска изменилась при копировании.')
        with temp.open('rb') as stream:
            os.fsync(stream.fileno())
        os.replace(temp,dest)
    finally:
        temp.unlink(missing_ok=True)


def _images(pool,item,*,reference):
    from .learning_data import arrays
    from .xy_volume_input import image_hash
    image,gt,mask=arrays(pool,item['source'],reference=reference)
    shape=item['geometry']
    require(image_hash(image)==shape['W_sha256'] and image_hash(mask.astype('uint8'))==shape['support_sha256'],
            'CHANNEL_WORK_INPUT','Вход W или наблюдаемая опора не соответствует плану.')
    if reference:
        require(gt is not None,'WAIT_GT','Не хватает объёмной GT.')
    return image,gt,mask.astype(bool)


def prediction_key(plan,row,runtime):
    release=plan['release']
    g=row['geometry']
    assembly=release['assembly'];extra={}
    executor=EXECUTOR
    if g.get('observed_extent'):
        executor='ACQUIRED_OBSERVED_XY_FROZEN_ASSEMBLY/2'
        extra={k:g[k] for k in ('observed_extent','observed_grid','observed_W_sha256','observed_support_sha256')}
    elif release['route']=='ORTHOGONAL':
        executor='ACQUIRED_NATIVE_ORTHOGONAL/1';extra={'context':g['orthogonal_context_sha256']}
    return digest(dict(executor=executor,target=release['target'],environment=release['environment'],
        native_identity=row['source']['native_identity'],weights=plan['weights']['sha256'],engine=release['model_engine'],
        inference=release['inference'],assembly=assembly['profiles'][release['target']] if assembly else None,
        W=g['W_sha256'],support=g['support_sha256'],grid=g['grid'],runtime=runtime,**extra))


def _prediction(root,plan,row,backend,cache,*,useg_python,boundary):
    from .learning_assembly import assemble
    from .xy_volume_input import stack
    key=prediction_key(plan,row,backend.runtime)
    folder=Path(cache)/key
    folder.mkdir(parents=True,exist_ok=True)
    path=folder/'labels.ome.tif'
    meta=folder/'commit.json'
    shape=row['geometry']['grid']['shape_zyx']
    with writer(folder):
        if meta.exists():
            proof=verify_sealed(read_json(meta),PREDICTION)
            require(proof['key']==key and file_hash(path)==proof['sha256'],'CHANNEL_WORK_CHANGED',
                    'Изменился прогноз в кэше.')
            return stack(path,shape),key
        image,_,support=_images(root/'pool',row,reference=False)
        source=dict(row['source'],reference_ready=False);release=plan['release']
        if release['route']=='ORTHOGONAL':
            import numpy as np
            from .xy_volume_input import image_hash
            with np.load(E.checked(root/'pool',source['data']),allow_pickle=False) as data:
                context=data['context_image'] if 'context_image' in data.files else image
            require(image_hash(context)==row['geometry']['orthogonal_context_sha256'],
                    'CHANNEL_WORK_INPUT','Изменилась наблюдаемая W.')
            _,labels=backend.predict_source(source,folder/'native')
        else:
            from .learning_assembly import COMMON_SCHEMA,restrict
            authority=release['assembly']
            assembly=restrict(authority,[source['project_id']],[source['target']]) if authority['schema']==COMMON_SCHEMA else dict(authority,allowed_project_ids=[source['project_id']])
            if row['geometry'].get('observed_extent'):
                from . import learning_observed as O
                from .xy_volume_input import image_hash
                g=row['geometry'];extent=g['observed_extent']
                image,support,grid=O.neutral(root/'pool',source,extent)
                require(grid==g['observed_grid'] and image_hash(image)==g['observed_W_sha256']
                        and image_hash(support)==g['observed_support_sha256'],
                        'CHANNEL_WORK_INPUT','Изменилась наблюдаемая W.')
                result=O.prediction(cache/'xy-observed',root/'pool',source,extent,plan['weights']['sha256'],
                    release['inference'],backend.runtime,backend=backend,weight_path=E.checked(root/'pool',plan['weights']),
                    fields=True,boundary=boundary)
                labels=result['labels']
            else:_,labels=backend.predict_source(source,folder/'xy')
            labels,receipt=assemble(labels,image,support,source,assembly,folder/'assembly',
                                    python=useg_python,boundary=boundary)
            require(receipt['state']=='COMPLETE','CHANNEL_WORK_ASSEMBLY','Не завершена объёмная сборка CHECK.')
        boundary()
        _atomic_tiff(path,labels,source['geometry'])
        durable_json(meta,sealed(dict(schema=PREDICTION,key=key,sha256=file_hash(path))))
        return labels,key


def _measure(pool,plan,item,labels):
    _,gt,support=_images(pool,item,reference=True)
    g=item['geometry']
    return numbers(gt,labels,support,g['grid'],g['native_spacing_zyx_um'],plan['guard'],
                   target=plan['release']['target'],coordinate_error=g['coordinate_error_xyz_um'],diagnostics=True)


def _cached_measure(cache,pool,plan,item,labels,prediction):
    """A replacement GT only recomputes its numerical row."""
    key=digest(dict(prediction=prediction,source=item['source']['data']['sha256'],
                    geometry=item['geometry'],guard=plan['guard']['id'],policy=POLICY))
    folder=Path(cache)/'measurements'/key
    folder.mkdir(parents=True,exist_ok=True)
    path=folder/'commit.json'
    with writer(folder):
        if path.is_file():
            proof=verify_sealed(read_json(path),MEASUREMENT)
            require(proof['key']==key,'CHANNEL_WORK_CHANGED','Чужая строка CHECK в кэше.')
            return proof['numbers']
        numbers=_measure(pool,plan,item,labels)
        durable_json(path,sealed(dict(schema=MEASUREMENT,key=key,numbers=numbers)))
        return numbers


def _binding(plan,item):
    return dict(work_id=plan['id'],slot=item['slot'],source_id=item['source_id'],data_sha256=item['source']['data']['sha256'],
                project_id=item['project_id'],target=plan['release']['target'],role=plan['phase'],
                geometry_id=digest(item['geometry']),matching_policy=POLICY)


def _write_unit(root,plan,item,labels,prediction,runtime,numerical,*,origin=None):
    dest=Path(root)/'units'/item['slot']
    dest.mkdir(parents=True,exist_ok=True)
    path=dest/'labels.ome.tif'
    _atomic_tiff(path,labels,item['geometry']['grid'])
    evidence={'origin':origin} if origin is not None else {}
    row=sealed(dict(schema=UNIT,binding=_binding(plan,item),numbers=numerical,prediction_key=prediction,
        at=datetime.now(timezone.utc).isoformat(),runtime=runtime,labels_sha256=file_hash(path),**evidence))
    durable_json(dest/'unit.json',row)


def read_unit(folder,plan,item,*,pool=None,verify_metrics=False):
    from .xy_volume_input import stack
    here=Path(folder)/'units'/item['slot']
    meta=here/'unit.json'
    if not meta.is_file():
        return None
    labels=here/'labels.ome.tif'
    require(item['source'] and not meta.is_symlink() and not labels.is_symlink()
            and here.resolve().is_relative_to(Path(folder).resolve()),
            'CHANNEL_WORK_RETURN','Результат вне готовой позиции плана.')
    row=verify_sealed(read_json(meta),UNIT)
    require(row['binding']==_binding(plan,item) and file_hash(labels)==row['labels_sha256']
            and row['prediction_key']==prediction_key(plan,item,row['runtime']),
            'CHANNEL_WORK_RETURN','Возвращён другой результат или повреждены маски.')
    if verify_metrics:
        actual=_measure(pool,plan,item,stack(labels,item['geometry']['grid']['shape_zyx']))
        require(row['numbers']==actual,'CHANNEL_WORK_RETURN','Числа не воспроизводятся по GT и маске.')
    return row


def read_report(folder,*,pool=None,verify_metrics=False):
    root=Path(folder)
    plan=V.read_work(root)
    pool=Path(pool) if pool else root/'pool'
    rows={r['slot']:unit for r in plan['rows'] if (unit:=read_unit(
        root,plan,r,pool=pool,verify_metrics=verify_metrics)) is not None}
    runtimes={digest(r['runtime']) for r in rows.values()}
    require(len(runtimes)<=1,'CHANNEL_WORK_RUNTIME','В одном CHECK смешаны вычислительные среды.')
    common=dict(schema=V.REPORT,work_id=plan['id'],phase=plan['phase'],target=plan['release']['target'],
                release_id=plan['release']['id'],p10_reference=plan['guard']['id'],expected=len(plan['rows']),
                computed=len(rows),pending_input=sum(r['source'] is None for r in plan['rows']),
                units={k:r['id'] for k,r in rows.items()},completed_at=max((r['at'] for r in rows.values()),default=None),
                scientific_qualification=False)
    if plan['phase']=='TRAIN':
        limits,animals,reason=None,{},None
        if len(rows)==len(plan['rows']):
            try:
                limits,animals=D.limits_from_train([
                    dict(r['numbers'],source_id=r['binding']['source_id'],project_id=r['binding']['project_id'],
                         role='TRAIN',arm='BASE') for r in rows.values()],plan['members'])
            except RemoteError as error:
                reason=error.code
        return sealed(dict(common,state='COMPLETE' if limits else 'HOLD' if reason else 'PARTIAL',
                           limits=limits,animals=animals,reason=reason))
    thresholds=plan['threshold']
    entries,animals=D.check_ensemble(plan['rows'],{k:r['numbers'] for k,r in rows.items()},thresholds['limits'])
    contrast=D.contrast(plan['scope'],animals,thresholds['limits'])
    if plan['history']=='RETROSPECTIVE' and plan['scope']['biological_budget_mm3'] is not None:
        contrast['scientific_state']='WAIT_INDEPENDENT_CHECK'
    return sealed(dict(common,state='COMPLETE' if all(r['state'] in ('FAIL','PASS') for r in animals.values()) else 'PARTIAL',
        threshold=thresholds,animals=animals,contrast=contrast,rows=entries,history=plan['history']))


def execute(folder,*,progress=lambda *_:None,boundary=lambda:None,runtime=None,execution_profile=None,
            useg_python=None,cache=None):
    from .learning_af488 import require_current_executor
    root=Path(folder)
    plan=V.read_work(root)
    release=plan['release']
    if release['route']=='XY':
        require_current_executor(dict(release,window_method=release['preparation'].get('window_method')))
    else:
        require(release['assembly'] is None and release['inference'].get('D_reference'),
                'WAIT_INFERENCE_PROFILE','Нужен закреплённый ортогональный профиль.')
        if release['environment']=='REAL':
            require(str(release['preparation'].get('window_method','')).startswith('P03/'),
                    'AF488_WINDOW_POLICY_CHANGED','Нужна закреплённая редакция окна P03.')
    cache=Path(cache) if cache else root.parent/'prediction-cache'
    with writer(root):
        report=read_report(root)
        existing=set(report['units'])
        pending=[r for r in plan['rows'] if r['source'] and r['slot'] not in existing]
        if not pending:
            durable_json(root/'REPORT.json',report)
            return report
        backend=_backend(root,dict(plan,model_engine=release['model_engine']),release['inference'],
                         runtime=runtime,execution_profile=execution_profile,boundary=boundary,target=release['target'],route=release['route'])
        try:
            for r in plan['rows']:
                if r['slot'] in existing:
                    require(read_unit(root,plan,r)['runtime']==backend.runtime,'CHANNEL_WORK_RUNTIME',
                            'Для продолжения нужна исходная вычислительная среда.')
            for i,r in enumerate(pending,1):
                boundary()
                labels,key=_prediction(root,plan,r,backend,cache,useg_python=useg_python,boundary=boundary)
                numerical=_cached_measure(cache,root/'pool',plan,r,labels,key)
                _write_unit(root,plan,r,labels,key,backend.runtime,numerical)
                progress(len(existing)+i,len(plan['rows']))
        finally:
            backend.close()
        report=read_report(root)
        durable_json(root/'REPORT.json',report)
        return report


def transfer(source, destination, *, receiving=False):
    """Return exact masks and rows; check the local input pool before accepting."""
    src,dst=Path(source),Path(destination)
    plan=V.read_work(src)
    if receiving:
        require(V.read_work(dst)==plan,'CHANNEL_WORK_RETURN','Возврат относится к другому закреплённому плану.')
    else:
        dst.mkdir(parents=True,exist_ok=True)
    with writer(dst):
        if not receiving:
            manifest=dst/'WORK.json'
            require(not manifest.exists() or V.read_work(dst)==plan,'CHANNEL_WORK_RETURN','Папка другого задания.')
            durable_json(manifest,plan)
        incoming=read_report(src,pool=(dst if receiving else src)/'pool',verify_metrics=receiving)
        existing=read_report(dst)
        require(all(k not in existing['units'] or existing['units'][k]==unit for k,unit in incoming['units'].items()),
                'CHANNEL_WORK_RETURN','Позиция уже принята с другими байтами.')
        runtimes=set()
        for root,mapping in ((src,incoming['units']),(dst,existing['units'])):
            one=next((r for r in plan['rows'] if r['slot'] in mapping),None)
            if one:
                runtimes.add(digest(read_unit(root,plan,one)['runtime']))
        require(len(runtimes)<=1,'CHANNEL_WORK_RUNTIME','Нельзя объединить разные вычислительные среды.')
        for slot in incoming['units'].keys()-existing['units'].keys():
            path=src/'units'/slot
            unit=read_json(path/'unit.json')
            out=dst/'units'/slot
            out.mkdir(parents=True,exist_ok=True)
            verify_sealed(unit,UNIT)
            require(unit['id']==incoming['units'][slot],'CHANNEL_WORK_RETURN','Изменилась численная строка.')
            _copy_mask(path/'labels.ome.tif',out/'labels.ome.tif',unit['labels_sha256'])
            durable_json(out/'unit.json',unit)
        if receiving:
            for item in plan['rows']:
                if item['slot'] not in incoming['units']:
                    continue
                unit=read_unit(dst,plan,item)
                key=unit['prediction_key']
                cached=dst.parent/'prediction-cache'/key
                cached.mkdir(parents=True,exist_ok=True)
                with writer(cached):
                    if not (cached/'commit.json').exists():
                        mask=dst/'units'/item['slot']/'labels.ome.tif'
                        _copy_mask(mask,cached/'labels.ome.tif',unit['labels_sha256'])
                        durable_json(cached/'commit.json',sealed(dict(schema=PREDICTION,key=key,sha256=unit['labels_sha256'])))
        result=read_report(dst)
        durable_json(dst/'REPORT.json',result)
        return result


def main():
    from argparse import ArgumentParser
    parser=ArgumentParser(description='Run or return a sealed per-channel P10 validation.')
    sub=parser.add_subparsers(dest='action',required=True)
    run=sub.add_parser('run')
    run.add_argument('folder',type=Path)
    for arg in ('runtime','execution-profile','useg-python','cache'):
        run.add_argument('--'+arg,type=Path)
    for a in ('export','receive'):
        command=sub.add_parser(a)
        command.add_argument('source',type=Path)
        command.add_argument('destination',type=Path)
    args=parser.parse_args()
    if args.action=='run':
        report=execute(args.folder,runtime=read_json(args.runtime) if args.runtime else None,
                       execution_profile=read_json(args.execution_profile) if args.execution_profile else None,
                       useg_python=args.useg_python,cache=args.cache,
                       progress=lambda n,k:print(f'{n}/{k}',flush=True))
    else:
        report=transfer(args.source,args.destination,receiving=args.action=='receive')
    print(report['id'],flush=True)


if __name__=='__main__':
    main()
