"""Evaluate compatible saved 3D CHECK masks under the original M06a limits."""
from pathlib import Path

import numpy as np

from . import experiment_transfer as T, experiment_transfer_worker as Matrix
from . import learning_channel_validation as V, learning_channel_worker as W
from .analysis_contracts import identity
from .experiment_check_prediction import Predictions
from .learning_af488_check import numbers
from .learning_density_check import count_ready
from .remote_contracts import require
from .xy_volume_acceptance import durable_json


def _compatible(work,item,plan,spec,slot,model,old,code):
    if not old or not old['cell'] or plan['assembly'] is None:
        return False
    release=work['release']
    target=release['target']
    cell=old['cell']
    conditions=cell['conditions']
    operator=conditions['operator']
    grid=item['geometry']
    return (model['id']==release['model_id'] and model['route']=='XY'
            and model['profile']==release['inference'] and model['weights']==release['weights']
            and model['engine']==release['model_engine'] and model['environment']==release['environment']
            and slot['source']==item['source'] and spec['independence']=='ELIGIBLE'
            and not spec['TRAIN_overlap'] and not spec['p10_TRAIN_overlap']
            and conditions['guard_sha256']==work['guard']['id']
            and count_ready(cell.get('density') or {})
            and conditions['geometry']==grid['grid'] and conditions['native_spacing']==grid['native_spacing_zyx_um']
            and conditions['input']['W_sha256']==grid['W_sha256']
            and conditions['input']['support_sha256']==grid['support_sha256']
            and plan['assembly']['profiles'].get(target)==release['assembly']['profiles'][target]
            and operator['source_sha256']==code and operator['matching']==Matrix.POLICY
            and operator['fixture']==(release['environment']=='SYNTHETIC'))


def _candidates(root,work,item,entries,code):
    found={}
    for _,plan,_,spec,slot,model,reason,old in entries:
        if reason or not _compatible(work,item,plan,spec,slot,model,old,code):
            continue
        cell=old['cell']
        path=T.folder(root)/'cells'/T.sha(cell['key'])
        require(Matrix.read_cell(path,cell['key'])==cell and Matrix.matches(cell,slot,model,spec,plan),
                'CHANNEL_WORK_CHANGED','Сохранённая маска относится к другой позиции CHECK.')
        op=cell['conditions']['operator']
        runtime={} if op['fixture'] else op['runtime']
        found[cell['key']]=dict(path=path,cell=cell,plan_id=plan['id'],runtime=runtime)
    return list(found.values())


def accept(root,folder,*,boundary=lambda:None,progress=lambda *_:None):
    """Keep the existing WORK and recompute numbers locally without model inference."""
    from .server.qualification import code_identity

    folder=Path(folder)
    work=V.read_work(folder)
    base,state,_=V.current_check(root,work)
    release=work['release']
    query=dict(model_report_id=None,model_id=release['model_id'],channels=[release['target']],mode='W',level='3D')
    index=Predictions(root,base,state).resolve(query,boundary)
    code=code_identity()
    written=0
    with W.writer(folder):
        before=W.read_report(folder)
        remaining=[r for r in work['rows'] if r['source'] and r['slot'] not in before['units']]
        existing={identity(W.read_unit(folder,work,r)['runtime'])
                  for r in work['rows'] if r['slot'] in before['units']}
        choices={}
        for r in remaining:
            boundary()
            entries=index.get((r['project_id'],r['scene_id']),())
            options=_candidates(root,work,r,entries,code)
            choices[r['slot']]=[p for p in options if not existing or identity(p['runtime']) in existing]
        runtimes={identity(p['runtime']) for options in choices.values() for p in options}
        require(len(runtimes)<=1,'CHANNEL_WORK_RUNTIME','Для этого CHECK найдены прогнозы разных вычислительных сред.')
        V.current_check(root,work)
        for i,r in enumerate(remaining,1):
            boundary()
            options=choices[r['slot']]
            require(len(options)<=1,'CHECK_MODEL_AMBIGUOUS','Для стека CHECK найдены разные совместимые маски.')
            if options:
                match=options[0]
                labels=np.load(match['path']/'labels.npy',allow_pickle=False)
                image,truth,support=W._images(folder/'pool',r,reference=True)
                require(labels.dtype==np.uint32 and labels.shape==image.shape and not np.any(labels[~support]),
                        'CHANNEL_WORK_CHANGED','Сохранённая маска отличается от сетки и опоры CHECK.')
                geometry=r['geometry']
                numerical=numbers(truth,labels,support,geometry['grid'],geometry['native_spacing_zyx_um'],
                    work['guard'],target=release['target'],coordinate_error=geometry['coordinate_error_xyz_um'],
                    diagnostics=True)
                cell=match['cell']
                require(all(numerical[k]==cell['density'][k] for k in ('N_GT','N_pred','V_um3'))
                        and numerical['volume_metrics']==cell['metrics'],
                        'CHANNEL_WORK_CHANGED','Числа матрицы CHECK не воспроизводятся по её маске.')
                key=W.prediction_key(work,r,match['runtime'])
                origin=dict(matrix_plan=match['plan_id'],matrix_cell=cell['id'],prediction=cell['prediction'])
                W._write_unit(folder,work,r,labels,key,match['runtime'],numerical,origin=origin)
                written+=1
            progress(i,len(remaining))
        report=W.read_report(folder)
        durable_json(folder/'REPORT.json',report)
    return written,report
