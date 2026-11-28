"""Finite inference-only T54 SYN worker, committed one held-out project at a time."""
from __future__ import annotations
import fcntl,io,os,shutil,tempfile,time,uuid
from pathlib import Path
import numpy as np
from .core import RouteError,atomic_json,atomic_bytes,file_hash,identity
from . import transfer_evaluation as api,grouped_run as group,transfer_history as history
from .research_queue import owner
from .synthetic_route import miniature_model,predict_volume,tensor_identity
from .synthetic_3d import phantom,normalized_core
from .transfer_metrics import volume_metrics,aggregate_sources,array_hash
from .transfer_report import summarize,report_files


class SafeStop(Exception):
    def __init__(self,state):self.state=state


def project_commit(root,task,plan,parent,runtime,poll):
    import torch
    destination=root/'projects'/task['id']
    expected_train=[r['project_id'] for key in task['train_cells'] for r in parent['catalog']['rows'] if r['design_cell_id']==key]
    if destination.exists():return api.validate_commit(destination,task,expected_train_projects=expected_train,
        expected_plan=plan,expected_plan_sha256=file_hash(root/'eval_plan.json'),expected_runtime=runtime)
    source_keys=[identity([plan['experiment_fingerprint'],task['target'],s['source_id']]) for s in task['sources']]
    exposure=history.reserve(plan['history_directory'],plan['id'],task['id'],file_hash(root/'eval_plan.json'),source_keys)
    building=root/'projects'/('.building-'+uuid.uuid4().hex);building.mkdir(parents=True)
    try:
        # Portable model package is validated in a scratch cache outside the
        # protected evaluation root. Its original bytes are never modified.
        with tempfile.TemporaryDirectory(prefix='czi-transfer-model-') as td:
            modelroot=group.import_result(root/'bound_snapshot'/task['model_zip']['path'],Path(td)/'model')
            modelreport=group.validate_result(modelroot)
            if file_hash(modelroot/'result/model.pt')!=task['model']['weights_sha256']:
                raise RouteError('TRANSFER_MODEL_CHANGED','Изменены выбранные веса.')
            base=miniature_model();net=miniature_model()
            weights=torch.load(modelroot/'result/model.pt',map_location='cpu',weights_only=True)
            net.load_state_dict(weights,strict=True)
            if tensor_identity(weights)!=modelreport['final_tensor_sha256'] or tensor_identity(base.state_dict())!=modelreport['base_tensor_sha256']:
                raise RouteError('TRANSFER_TENSOR_CHANGED','Тензоры не совпадают с frozen model/base.')
            sources=[]
            for i,s in enumerate(task['sources']):
                poll()
                seed=int(identity([plan['seed'],s['source_id'],task['target'],'T54_HELDOUT_V1'])[:8],16)
                volume=phantom(seed,empty=task['synthetic_case']=='NEGATIVE_WITH_BRIGHT_ARTIFACT')
                if task['synthetic_case']=='NEGATIVE_WITH_BRIGHT_ARTIFACT':volume['W'][4:8,12:20,12:20]+=6000
                image,norm=normalized_core(volume,True)
                # No GT argument is accepted by inference. Both weights reuse
                # the exact same normalized array and frozen route.
                _,pb=predict_volume(base,image);poll();_,pf=predict_volume(net,image)
                truth,support=volume['labels'][2:11],volume['support'][2:11]
                values=dict(W=volume['W'],image=image,truth=truth,support=support,base=pb,frozen=pf)
                stream=io.BytesIO();np.savez_compressed(stream,**values);name=f'source-{i:03d}.npz';atomic_bytes(building/name,stream.getvalue())
                sources.append(dict(source_id=s['source_id'],arrays=name,synthetic_seed=seed,
                    truth_class='SYNTHETIC_NOT_HUMAN_GT',declared_metadata_GT_id=s['GT_release_id'],
                    actual_GT_array_sha256=array_hash(truth),normalized_input_sha256=array_hash(image),
                    normalization=norm,route_plan_sha256=identity(plan['route']),
                    base=volume_metrics(truth,pb,support),frozen=volume_metrics(truth,pf,support)))
        by_cell={r['design_cell_id']:r['project_id'] for r in parent['catalog']['rows']}
        train=[by_cell[k] for k in task['train_cells']]
        lineage=dict(gradient_project_ids=train,inner_validation_project_ids=train,
            policy_development_project_ids=train,preparation_reference_fitting_project_ids=[],
            preparation_reference='FIXED_EXTERNAL_SYN_FUNCTION_NO_FITTING',
            checkpoint_sha256=task['model']['weights_sha256'],base_tensor_sha256=modelreport['base_tensor_sha256'],
            training_recipe_sha256=task['model']['run_plan_sha256'],upstream_pretraining='MINIATURE_SYN_ONLY_NO_BIOLOGICAL_CLAIM')
        reused=any(exposure['prior_reservations'].values())
        use='SYN_REUSED_TEST_DATA' if reused else 'SYN_FIRST_EXPOSURE'
        row=dict(task=task,source_rows=sources,exposure=exposure,runtime=runtime,lineage=lineage,
            local_fit_class='SEEN_LOCAL' if task['test_project_id'] in train else 'EXCLUDED_FROM_LOCAL_FIT',
            novelty_class=api.lineage_class(lineage,task['test_project_id'],use),test_use_history=use,
            CHECK_released=False,scientific_qualified=False)
        for arm in ('base','frozen'):
            row[arm]=aggregate_sources([dict(source_id=s['source_id'],state='COMPLETE',metrics=s[arm]) for s in sources],[s['source_id'] for s in task['sources']])
        atomic_json(building/'project.json',row)
        atomic_json(building/'manifest.json',dict(task_id=task['id'],task_sha256=identity(task),
            files={p.name:dict(bytes=p.stat().st_size,sha256=file_hash(p)) for p in building.iterdir() if p.is_file()}))
        api.validate_commit(building,task,expected_train_projects=expected_train,expected_plan=plan,
            expected_plan_sha256=file_hash(root/'eval_plan.json'),expected_runtime=runtime)
        building.rename(destination);return row
    finally:
        if building.exists():shutil.rmtree(building)


def execute(request,progress=None):
    root=Path(request['evaluation_directory']).resolve();plan,_,parent=api.validate_plan(root)
    with owner(root):
        state=group.read(root/'run.json')
        if (state['id']!=plan['id'] or state['plan_sha256']!=file_hash(root/'eval_plan.json')
                or state['CHECK_released'] is not False
                or state['state'] not in ('PENDING','RUNNING','PAUSED','CANCELLED','TIME_LIMIT','FAILED','COMPLETE')):
            raise RouteError('TRANSFER_PLAN_CHANGED','Запуск не связан с исходным планом.')
        # Publication of an immutable result precedes run.json COMPLETE.
        # A crash in between must read/reconcile that result, never replay it.
        if (root/'result/manifest.json').is_file():
            data=api.validate_result(root/'result')
            if file_hash(root/'result/eval_plan.json')!=file_hash(root/'eval_plan.json'):
                raise RouteError('TRANSFER_RESULT_CHANGED','Готовый результат относится к другому плану.')
            if state['state'] not in ('CANCELLED','TIME_LIMIT','FAILED'):
                intent=group.read(root/'control.json')['intent']
                if intent not in ('RUN','PAUSE','CANCEL'):raise RouteError('TRANSFER_PLAN_CHANGED','Неверное управление запуском.')
                state.update(state='CANCELLED' if intent=='CANCEL' else 'COMPLETE',completed_projects=data['measured_project_outcomes'],active_project=None,
                    result=str(root/'result'),reconciled_immutable_result=True)
                atomic_json(root/'run.json',state)
            return state
        if state['state']=='COMPLETE':raise RouteError('TRANSFER_RESULT_MISSING','Завершённый запуск не содержит готового отчёта.')
        if state['state'] in ('CANCELLED','TIME_LIMIT','FAILED'):return state
        api.validate_plan(root,execution=True)
        import torch
        from .training_runtime import torch_runtime
        started=time.monotonic();runtime=torch_runtime(1)
        nice=os.getpriority(os.PRIO_PROCESS,0)
        if nice<10:os.nice(10-nice)
        runtime=dict(runtime,nice=os.getpriority(os.PRIO_PROCESS,0),concurrency=1,training=False)
        if 'runtime' in state and state['runtime']!=runtime:
            state['error']=dict(code='TRANSFER_RUNTIME_CHANGED',message='Изменилась среда; прежние результаты сохраняются без продолжения.')
            atomic_json(root/'run.json',state)
            raise RouteError('TRANSFER_RUNTIME_CHANGED','Среда/численный профиль изменились; resume заблокирован.')
        state['runtime']=runtime;atomic_json(root/'run.json',state)
        def save(status,**values):
            state.update(state=status,**values);atomic_json(root/'run.json',state)
        def poll():
            intent=group.read(root/'control.json')['intent']
            if intent=='CANCEL':raise SafeStop('CANCELLED')
            if time.time()>=plan['deadline_unix'] or time.monotonic()-started>=plan['wall_seconds']:raise SafeStop('TIME_LIMIT')
            if intent=='PAUSE':raise SafeStop('PAUSED')
        commits=[];resource=Path.home()/'.cache/czi-route-research-cpu.lock';resource.parent.mkdir(parents=True,exist_ok=True)
        if resource.is_symlink():raise RouteError('TRANSFER_RESOURCE','Ссылка вместо resource lock запрещена.')
        lease=resource.open('a+b')
        try:
            poll();save('RUNNING')
            while True:
                poll()
                try:fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB);break
                except BlockingIOError:time.sleep(.1)
            for task in plan['tasks']:
                poll()
                if task['state']=='UNAVAILABLE':continue
                row=project_commit(root,task,plan,parent,runtime,poll);commits.append(row)
                save('RUNNING',completed_projects=max(state['completed_projects'],len(commits)),active_project=task['test_project_id'])
                if progress:progress(len(commits),sum(t['state']=='PENDING' for t in plan['tasks']),'T54 SYN · '+task['scenario_id']+' · '+task['test_design_cell'])
            poll()
            data=summarize(plan,commits);building=root/('.result-'+uuid.uuid4().hex);building.mkdir()
            try:
                shutil.copy2(root/'eval_plan.json',building/'eval_plan.json');shutil.copytree(root/'bound_snapshot',building/'bound_snapshot')
                if (root/'projects').exists():
                    (building/'projects').mkdir()
                    for task in plan['tasks']:
                        if (root/'projects'/task['id']).exists():shutil.copytree(root/'projects'/task['id'],building/'projects'/task['id'])
                atomic_json(building/'evaluation.json',data)
                for name,b in report_files(data).items():atomic_bytes(building/name,b)
                files={str(p.relative_to(building)):dict(bytes=p.stat().st_size,sha256=file_hash(p)) for p in building.rglob('*') if p.is_file()}
                if sum(r['bytes'] for r in files.values())>api.LIMIT:raise RouteError('TRANSFER_DISK_BUDGET','Снимок превышает256MiB.')
                atomic_json(building/'manifest.json',dict(schema=api.RELEASE,id=plan['id'],files=files,CHECK_released=False))
                api.validate_result(building);building.rename(root/'result')
            finally:
                if building.exists():shutil.rmtree(building)
            save('COMPLETE',active_project=None,result=str(root/'result'));return state
        except SafeStop as stop:save(stop.state,active_project=None);return state
        except Exception as e:save('FAILED',error=dict(code=getattr(e,'code',type(e).__name__),message=str(e)));raise
        finally:lease.close()
