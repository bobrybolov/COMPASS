"""Re-evaluate stored CHECK labels using the frozen M07b specification."""
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from . import experiment_check_density as D, experiment_check_geometry as G
from . import experiment_comparison as C, experiment_manager as E
from . import experiment_transfer as T, experiment_transfer_results as Results, experiment_transfer_worker as W
from .analysis_contracts import check_binding, identity, read, require, sealed, verify_sealed
from .core import RouteError
from .learning_check_metrics import evaluate
from .xy_volume_input import image_hash


class Predictions:
    def __init__(self,root,base,state):
        self.root=Path(root)
        self.base,self.state=base,state
        self.index={}
        self.bindings={}
        self.predictions=None

    def plans(self, report_id=None, boundary=lambda:None):
        for file in T.jobs(self.root):
            boundary()
            job=file.parent
            try:
                plan=T.read_plan(job)
                require(plan['experiment_id']==self.base['experiment_id'],'TRANSFER_PLAN','План другого эксперимента.')
                if report_id:
                    path=job/'snapshots'/(T.sha(report_id)+'.json')
                    if not path.is_file():
                        continue
                    snapshot=Results.read_snapshot(job,report_id)
                else:
                    snapshot=Results.read_snapshot(job) if (job/'HEAD.json').is_file() else None
            except D.INPUT_ERRORS:
                if report_id:
                    continue
                # A bad optional snapshot does not block inspection of another plan.
                continue
            yield job,plan,snapshot

    def resolve(self,q,boundary):
        key=(q['model_report_id'],q['model_id'],q['channels'][0],q['mode'],q['level'])
        if key not in self.index:
            items=defaultdict(list)
            for job,plan,snapshot in self.plans(q['model_report_id'],boundary):
                old={identity({k:r[k] for k in (spec_keys())}):r for r in (snapshot['rows'] if snapshot else ())}
                for addr,spec,slot,model,reason in W.specifications(plan):
                    if (spec['target'],spec['mode'],spec['level'])!=key[2:] or key[1] and spec['model_id']!=key[1]:
                        continue
                    items[(spec['project_id'],spec['scene_id'])].append(
                        (job,plan,addr,spec,slot,model,reason,old.get(addr)))
            self.index[key]=items
        return self.index[key]

    def _uncomputed(self,plan,model,spec,source,truth,support,boundary):
        """Recover a saved W prediction for a cell interrupted before scoring."""
        require(spec['mode']=='W','WAIT_COMPATIBLE_CHECK_PREDICTION',
                'У RAW-прогноза нет принятой привязки к тому же CHECK.')
        require(spec['level']=='XY' or plan['route']!='XY','WAIT_COMPATIBLE_CHECK_PREDICTION',
                'Нужна сохранённая объёмная сборка этой XY-модели.')
        from .learning_data import arrays

        image, _, _ = arrays(self.root,source)
        with np.load(E.checked(self.root,source['data']),allow_pickle=False) as stored:
            context=stored['context_image'] if 'context_image' in stored else image
        fingerprint=dict(project_id=spec['project_id'],source_region=source['native_identity'],
                         target=spec['target'],shape=list(image.shape),grid=source['geometry'],mode='W',
                         W_sha256=image_hash(image),context_sha256=image_hash(context),
                         support_sha256=image_hash(support),raw_recipe=None)
        if self.predictions is None:
            self.predictions=defaultdict(list)
            for path in sorted((T.folder(self.root)/'predictions').glob('*/prediction.json')):
                boundary()
                try:
                    ref=verify_sealed(read(path),W.PREDICTION)
                    binding=ref['binding']
                    require(ref['key']==path.parent.name==identity(binding),'TRANSFER_PREDICTION','Чужой прогноз.')
                    address=identity({k:binding[k] for k in ('weights','profile','route','engine','input')})
                    self.predictions[address].append((path.parent,ref))
                except D.INPUT_ERRORS:
                    continue
        identity_input=dict(weights=model['weights']['sha256'],profile=identity(model['profile']),
                            route=model['route'],engine=model['engine'],input=fingerprint)
        candidates=[(p,ref) for p,ref in self.predictions[identity(identity_input)]
                    if ref['binding']['operator'].get('matching')==W.POLICY
                    and ref['binding']['operator'].get('fixture')==(source['environment']=='SYNTHETIC')]
        require(len(candidates)==1,'WAIT_COMPATIBLE_CHECK_PREDICTION',
                'Нет единственного сохранённого прогноза на этих весах, W и опоре.')
        path,ref=candidates[0]
        pred=W._read_prediction(path,ref['key'],list(truth.shape))
        return ref['key'],pred,dict(fingerprint,model_input_ref=source['data']),ref['binding']['operator']

    def cell(self, job,plan,addr,spec,slot,model,reason,old,project,records,source,repeats,boundary):
        require(not reason,reason or 'WAIT_CHECK_INDEPENDENCE','Ячейка ожидает независимые входы.')
        require(spec['independence']=='ELIGIBLE' and not spec['TRAIN_overlap'],
                'WAIT_CHECK_INDEPENDENCE','Не подтверждена независимость от TRAIN и предков модели.')
        require(slot['source'] and source and source['id']==slot['source']['id'] and
                source['data']==slot['source']['data'] and source['role']=='CHECK'
                and source['id'] not in repeats and source['environment']==project['environment']
                and source['biological_unit_id']==project['biological_unit_id'],
                'CHECK_GT_NOT_CURRENT','Модельный результат относится к другой редакции GT или повторному полю.')
        channel,pin=G.channel(self.root,project,records,source,spec['scene_id'],volume=spec['level']=='3D')
        truth=channel.labels
        support=channel.observed.astype(np.uint8)
        entry=slot['reference']
        require(entry['GT_array_sha256']==image_hash(truth) and entry['support_sha256']==image_hash(support),
                'TRANSFER_CHECK_BYTES','Фактическая GT или физическая опора изменилась.')
        current_p10=plan['guard'] if spec['level']=='3D' and not spec['p10_TRAIN_overlap'] else None
        saved=(old or {}).get('cell')
        if saved is None:
            saved=W._cached_cell(self.root,job,addr)
        if saved:
            key=saved['key']
            path=T.folder(self.root)/'cells'/T.sha(key)
            actual=W.read_cell(path,key)
            require(actual==saved and W.matches(saved,slot,model,spec,plan),'TRANSFER_CELL_CHANGED',
                    'Изменилась привязка сохранённой оценки.')
            labels=np.load(path/'labels.npy',allow_pickle=False)
            conditions=saved['conditions']
            prediction=saved['prediction']
        else:
            prediction,labels,fp,operator=self._uncomputed(plan,model,spec,source,truth,support,boundary)
            conditions=dict(project_id=spec['project_id'],target=spec['target'],region=source['native_identity'],
                            GT_sha256=image_hash(truth),GT_file_sha256=source['data']['sha256'],
                            geometry=source['geometry'],native_spacing=pin['native_spacing_zyx_um'],
                            level=spec['level'],mode=spec['mode'],input=fp,inference_profile=identity(model['profile']),
                            assembly_sha256=None,method='XY_ACQUIRED' if spec['level']=='XY' else 'NATIVE_3D',
                            guard_sha256=current_p10['id'] if current_p10 else None,operator=operator)
            key=identity(dict(prediction=prediction,comparison=conditions))
        require(labels.dtype==np.uint32 and labels.shape==truth.shape and not np.any(labels[~channel.observed])
                and conditions['native_spacing']==pin['native_spacing_zyx_um'],
                'TRANSFER_PROJECTION','Сохранённая маска не совпала с точной опорой CHECK.')
        boundary()
        route='XY' if spec['level']=='XY' else 'ORTHOGONAL'
        metrics=evaluate(truth,labels,support,source['geometry']['spacing_zyx_um'],route)
        counts=None
        why=None
        if current_p10:
            from .learning_af488_check import numbers
            from .learning_density_check import count_ready

            try:
                n=numbers(truth,labels,channel.observed,source['geometry'],
                          pin['native_spacing_zyx_um'],current_p10,target=spec['target'])
                counts={k:n[k] for k in ('N_GT','N_pred','V_um3')}
                why=None if count_ready(counts) else 'WAIT_POSITIVE_P10_SUPPORT'
            except D.INPUT_ERRORS as error:
                why=getattr(error,'code','WAIT_P10_SUPPORT')
        elif spec['level']=='3D':
            why='P10_TRAIN_OVERLAP' if spec['p10_TRAIN_overlap'] else 'WAIT_COMMON_P10'
        result=sealed(dict(schema=W.CELL,key=key,prediction=prediction,conditions=conditions,
                           metrics=metrics,density=counts,density_reason=why,
                           weights_sha256=model['weights']['sha256'],GT_ref=source['data'],
                           qualification='DESCRIPTIVE_CHECK',CHECK_used_to_select=False,
                           **({'prediction_evidence':saved['prediction_evidence']}
                              if saved and 'prediction_evidence' in saved else {})))
        return result,labels,channel,pin

    def diagnostics(self,project,records,sources,scene,q,repeats,boundary):
        target=q['channels'][0]
        candidates=self.resolve(q,boundary).get((project['project_id'],scene),[])
        source=sources[target].get(scene)
        matching=[v for v in candidates if source and v[4]['source'] and v[4]['source']['id']==source['id']]
        ready=[v for v in matching if not v[6]]
        require(len({v[3]['model_id'] for v in ready})<=1,'CHECK_MODEL_AMBIGUOUS','Выберите одну версию модели.')
        require(ready,'WAIT_CHECK_INDEPENDENCE' if matching else 'WAIT_COMPATIBLE_CHECK_PREDICTION',
                'По этому полю нужен сохранённый прогноз независимого CHECK.')
        last=None
        selected=None
        for info in ready:
            try:
                value=self.cell(*info,project,records,source,repeats[target],boundary)
            except D.INPUT_ERRORS as error:
                if getattr(error,'code',None) in ('CANCELLED','D08_CANCELLED'):
                    raise
                last=error
                continue
            require(selected is None or selected[0][0]['key']==value[0]['key'],
                    'CHECK_MODEL_AMBIGUOUS','Совместимо несколько разных прогнозов. Выберите снимок CHECK.')
            if selected is None:
                selected=(value,info[3])
        if selected is None:
            raise last
        (cell,labels,channel,pin),spec=selected
        require(spec['level']=='3D','WAIT_P16_DIAGNOSTICS','Для P16 нужны исходные объёмные ID предсказания.')
        channel.labels=labels
        rows,record=diagnostic_rows(self.root,self.state,project,scene,target,channel,cell,pin,labels,boundary)
        qstate=Counter(o['state'] for o in rows)
        return dict(scene_id=scene,source_pins={target:pin},p10_id=cell['conditions']['guard_sha256'],
                    diagnostics=dict(**record,states=dict(qstate),objects=rows,
                                     weights_sha256=cell['weights_sha256'],condition=cell['conditions'],
                                     historical_reuse=True,source_id=cell['prediction'],
                                     independence=spec['independence'],check_look=spec['check_look']),used=True)


def spec_keys():
    return ('slot_id','project_id','biological_unit_id','scene_id','check_revision','source_id',
            'target','mode','level','model_id','model_kind','weights_sha256','independence',
            'TRAIN_overlap','p10_TRAIN_overlap','check_look','relation')


def diagnostic_input(unit,conditions,pin):
    fingerprint=conditions['input']
    if unit.get('prepared_input_sha256')==fingerprint['W_sha256']:
        return conditions['mode']=='RAW' or (pin['preparation_sha256'] and
                                            unit.get('preparation_sha256')==pin['preparation_sha256'])
    # A local application records the input archive SHA instead of the W array SHA.
    return (conditions['mode']=='W' and unit.get('prepared_input_sha256')==pin['data_sha256']
            and pin['preparation_sha256'] and unit.get('preparation_sha256')==pin['preparation_sha256'])


def diagnostic_rows(root,state,project,scene,target,channel,cell,pin,labels,boundary):
    """Read a proven P16 observation for this exact saved 3D prediction."""
    from . import experiment_analysis_binding as B
    from .analysis_field_geometry import _crop_rows
    from tifffile import imread

    require(cell['conditions']['level']=='3D','WAIT_P16_DIAGNOSTICS','P16 требует объёмного результата.')
    for ref in reversed(state['bindings'].get(project['project_id'],[])):
        boundary()
        try:
            path,bound=B.open_binding(root,ref)
            tables=bound.get('contribution_tables',{}).get('DATASET',{})
            if not {'MODEL_PROVENANCE','OBJECTS'}<=set(tables):
                continue
            require(bound['project_id']==project['project_id'] and bound['environment']==project['environment'],
                    'CHECK_DIAGNOSTICS_SCOPE','Сводка другого животного.')
            units=[u for u in B.rows(path,bound,tables['MODEL_PROVENANCE']) if u['scene_id']==scene
                   and u['target']==target and u.get('role')=='CHECK'
                   and diagnostic_input(u,cell['conditions'],pin)
                   and u.get('model_sha256')==cell['weights_sha256'] and u.get('grid')==channel.grid
                   and u.get('inference_profile_sha256')==cell['conditions']['inference_profile']
                   and u.get('method')==cell['conditions']['method']
                   and (cell['conditions']['assembly_sha256'] is None or
                        u.get('profile_sha256')==cell['conditions']['assembly_sha256'])]
            if len(units)!=1:
                continue
            unit=units[0]
            pred=imread(check_binding(unit['labels']))
            support=imread(check_binding(unit['support']))
            if pred.dtype!=np.uint32 or not np.array_equal(pred,labels) or not np.array_equal(support,channel.observed):
                continue
            objects={r['id']:r for r in B.rows(path,bound,tables['OBJECTS'])
                     if r['source_unit_key']==unit['unit_key'] and r.get('role')=='CHECK'}
            anchors=[a['id'] for a in _crop_rows(channel) if a['anchor_in_core']]
            joined=[]
            for i in anchors:
                item=objects.get(i,{})
                e=item.get('P16_evidence') or {}
                status=item.get('P16')
                known=status in ('GOOD','WARN','BAD') and e.get('profile_id') and e.get('diagnostics_id')
                joined.append(dict(id=i,state=status if known else 'UNKNOWN',reason=item.get('P16_reason'),
                                   profile_id=e.get('profile_id'),diagnostics_id=e.get('diagnostics_id'),
                                   origin=e.get('diagnostics_origin')))
            if not joined:
                return [],dict(profile_id=None,diagnostics_id=None,dataset_binding=bound['id'])
            pins={(o['profile_id'],o['diagnostics_id']) for o in joined if o['profile_id'] and o['diagnostics_id']}
            require(len(pins)==1,'WAIT_P16_PROFILE','Нет единственной совместимой диагностики P16.')
            profile,diagnostics=next(iter(pins))
            return joined,dict(profile_id=profile,diagnostics_id=diagnostics,dataset_binding=bound['id'])
        except D.INPUT_ERRORS as error:
            if getattr(error,'code',None) in ('CANCELLED','D08_CANCELLED'):
                raise
    raise RouteError('WAIT_P16_DIAGNOSTICS','Нет совместимых сохранённых логитов и профиля P16 для этой маски.')


def recheck(root,job,*,snapshot_id=None,boundary=lambda:None,progress=lambda *_:None):
    from .experiment_check_measurements import _records, _verify_current

    root,job=Path(root),Path(job)
    require(job.resolve().is_relative_to(T.folder(root).resolve()) and not job.is_symlink(),
            'CHECK_MODEL_SCOPE','Выберите сохранённый запуск этого эксперимента.')
    plan=T.read_plan(job)
    base,state=C.inspection_context(root)
    require(plan['experiment_id']==base['experiment_id'],'CHECK_MODEL_SCOPE','Матрица другого эксперимента.')
    rev=list(C.revisions(base,state))
    reader=Predictions(root,base,state)
    old=Results.read_snapshot(job,snapshot_id) if snapshot_id or (job/'HEAD.json').is_file() else None
    old_rows={identity({k:r[k] for k in spec_keys()}):r for r in old['rows']} if old else {}
    current=base['projects']
    source_map=D._sources(base)
    projects={}
    pinned={}
    specs=list(W.specifications(plan))
    output=[]
    for i,(addr,spec,slot,model,held) in enumerate(specs,1):
        boundary()
        pid,target,sid=(spec[k] for k in ('project_id','target','scene_id'))
        cell=None
        try:
            require(not held,held or 'WAIT_CHECK_INDEPENDENCE','Нужен независимый CHECK.')
            project=current.get(pid)
            require(project and not project['archived'],'WAIT_CHECK_PROJECT','Проект отсутствует в действующем составе.')
            if pid not in projects:
                pinned[pid],projects[pid]=_records(project)
            records=projects[pid]
            roster=D._roster(project,records,source_map.get((pid,target),{}))
            require(sid in roster,'WAIT_FROZEN_CHECK_ROSTER','Поле вышло из действующего CHECK.')
            group=source_map.get((pid,target),{})
            repeats=D._duplicate_regions(base,[group[x] for x in roster if x in group])
            require(spec['level']!='3D' or not plan['guard'] or P10_current(root,base,state,plan,project),
                    'CHECK_MODEL_P10_STALE','Изменился применимый эталон P10 этого плана.')
            cell,*_=reader.cell(job,plan,addr,spec,slot,model,held,old_rows.get(addr),project,records,
                                group.get(sid),repeats,boundary)
        except D.INPUT_ERRORS as error:
            if getattr(error,'code',None) in ('CANCELLED','D08_CANCELLED'):
                raise
            held=getattr(error,'code','WAIT_CHECK_PREDICTION')
        row=dict(spec,cell=cell,state='MEASURED' if cell else 'HELD',reason=None if cell else held)
        output.append(row)
        progress(i,len(specs),sid)
    _verify_current(root,rev,current,pinned,boundary)
    return Results.validate(Results._snapshot(plan,output,'LOCAL_RECHECK'))


def P10_current(root,base,state,plan,project):
    from .experiment_p10 import scoped

    value=scoped(root,base,state,project['project_id'],project['environment'])
    return value is not None and value[0]['id']==plan['guard']['id']
