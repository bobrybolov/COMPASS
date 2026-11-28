"""Accept immutable training outputs outside the server-owned project database.

Acceptance means exact bytes and declared fixed50 lineage, never model quality
or GPU qualification. No Torch deserialization, job mutations or GT array reads.
"""
from __future__ import annotations
import hashlib,json,os,time
from pathlib import Path
from .core import TARGETS,MODEL_SHA256,atomic_json,file_hash
from .remote_contracts import RemoteError,digest,identifier,input_bundle,read_json,relative,require,sha256

SCHEMA='compass.model-return/1'
PROVENANCE='compass.model-return-provenance/1'

def _write(path,value):
    if path.exists():
        require(path.is_file() and not path.is_symlink(),'MODEL_RETURN_PATH','Недопустимый файл регистрации моделей.')
        if read_json(path)==value:return
    atomic_json(path,value)

def _json_object(client,project,h):
    sha256(h)
    data=client.request('GET',f'/v1/projects/{project}/artifacts/{h}?offset=0&length={16*1024**2}')
    require(isinstance(data,bytes) and hashlib.sha256(data).hexdigest()==h,'MODEL_INPUT_INTEGRITY','Не совпал SHA исходного манифеста обучения.')
    return json.loads(data),data

def training_context(client,id_,kind,root):
    """Recover the *submitted* input contract, not whichever inputs are current."""
    client.bound();identifier(id_);require(kind in ('BATCH','JOB'))
    task=client.request('GET',('/v2/batches/' if kind=='BATCH' else '/v1/jobs/')+id_)
    spec=task['spec'];project=task['project']
    require(task['id']==id_ and spec['operation'] in ('FINETUNE_FIXED_50','FINETUNE_ADAPTIVE') and spec['project_id']==project,'MODEL_JOB_BINDING','Это не исходное задание дообучения.')
    if kind=='BATCH':
        require(spec['source_hash']==client.expected_source,'MODEL_JOB_BINDING','Изменился код исходной партии.')
        snapshot_sha=sha256(spec['input_snapshot_sha256'])
    else:
        binding=task.get('execution_binding',{})
        require(binding.get('server_id')==client.expected_server and binding.get('workspace_id')==client.expected_workspace
                and binding.get('source_hash')==client.expected_source and binding.get('spec_hash')==digest(spec),
                'MODEL_JOB_BINDING','Нет привязки исходного последовательного задания.')
        # Old v1 jobs did not persist a frozen project snapshot digest.
        snapshot_sha=None
    binding=dict(server_id=identifier(client.expected_server),workspace_id=identifier(client.expected_workspace),
                 source_hash=sha256(client.expected_source),project_id=identifier(project),batch_id=id_)
    context=dict(binding=binding,job_kind=kind,environment_kind=spec['environment_kind'],input_snapshot_sha256=snapshot_sha,
                 payload_artifact=sha256(spec['payload_artifact']),training_input=None)
    if kind=='JOB':context['job_spec_sha256']=digest(spec)
    if spec['operation']=='FINETUNE_ADAPTIVE':context['operation']='FINETUNE_ADAPTIVE'
    if spec['environment_kind']=='REAL':
        bundle,_=_json_object(client,project,spec['payload_artifact']);input_bundle(bundle);args=bundle['request']
        h=sha256(bundle['files'][args['input_manifest']])
        require(bundle['files'][args['base_checkpoint']]==MODEL_SHA256,'MODEL_BASE_CHANGED','Исходные веса обучения не совпали.')
        _,data=_json_object(client,project,h)
        from .remote_receive import safe_path
        path=safe_path(Path(root),'.compass-model-return/input-'+h+'.json');path.parent.mkdir(parents=True,exist_ok=True)
        os.chmod(path.parent,0o700)
        if path.exists():require(file_hash(path)==h,'MODEL_INPUT_INTEGRITY','Изменился сохранённый input manifest.')
        else:
            from .core import atomic_bytes
            atomic_bytes(path,data)
        from .real_training_data import input_manifest
        from .real_training_protocol import protocol_identity
        inputs=input_manifest(path,verify_files=False)
        seed=args.get('seed',42);require(type(seed) is int and 0<=seed<2**31-4096)
        context['training_input']=dict(input_manifest_sha256=h,source_TRAIN=[s['scene_key'] for s in inputs['sources']],
                                       protocol_sha256=protocol_identity(),seed=seed,base_checkpoint_sha256=MODEL_SHA256)
        if spec['operation']=='FINETUNE_ADAPTIVE':
            from .adaptive_protocol import protocol_identity as adaptive_identity
            profile,_=_json_object(client,project,sha256(bundle['files'][args['validation_profile']]))
            context['training_input'].update(protocol_sha256=adaptive_identity(),profile_sha256=digest(profile))
            from .comparison_profiles import archive
            context['frozen_profiles']=archive(root,profile,project)
    else:require(spec['environment_kind']=='SYNTHETIC','MODEL_ENVIRONMENT','Неизвестная среда обучения.')
    return context

def validate_real_card(card,target,provenance):
    """Shared strict reader for automatic acceptance and later P09 consumption."""
    if card.get('schema')=='compass.adaptive-model/1':
        from .adaptive_model import validate_card
        return validate_card(card,target,provenance)
    expected=provenance['training_input'];binding=provenance['binding']
    require(card.get('schema')=='compass.remote-fixed-model/1' and card.get('model_kind')=='FULL_CPSAM_V2_REAL_FIXED_DOSE'
            and card.get('target')==target and card.get('file')=='last_model.pt'
            and type(card.get('updates')) is int and card['updates']==2500 and type(card.get('epochs')) is int and card['epochs']==50
            and card.get('selection')=='LAST_AFTER_EPOCH_50','MODEL_FINAL_REQUIRED','Нужна финальная модель данного канала после 50 эпох.')
    require(card.get('source_TRAIN')==expected['source_TRAIN'] and len(set(expected['source_TRAIN']))==2
            and card.get('CHECK_arrays_read')==0 and card.get('input_manifest_sha256')==expected['input_manifest_sha256']
            and card.get('protocol_sha256')==expected['protocol_sha256'],'MODEL_TRAIN_BINDING','Модель относится к другим TRAIN или протоколу.')
    for key in ('sha256','tensor_sha256','dataset_sha256','input_manifest_sha256','protocol_sha256','spec_hash'):sha256(card.get(key))
    runtime=card.get('runtime',{})
    require(runtime.get('source_hash')==binding['source_hash'] and runtime.get('device')=='cuda' and runtime.get('dtype')=='float32'
            and runtime.get('AMP') is False and runtime.get('TF32') is False and runtime.get('compile') is False
            and runtime.get('cellpose')=='4.2.1.1' and str(runtime.get('torch','')).split('+')[0]=='2.14.0',
            'MODEL_RUNTIME_BINDING','Не совпал закреплённый код или численный runtime модели.')
    require(card.get('scientific_model_C') is False and card.get('quality_metrics') is None,
            'MODEL_QUALITY_SCOPE','Возврат модели не предоставляет научную приёмку.')
    if provenance['job_kind']=='BATCH':require(card.get('training_state_schema')=='compass.training-state/2','MODEL_SEMANTIC_BINDING','Нет semantic identity целевой модели партии.')
    else:require(card['spec_hash']==provenance['job_spec_sha256'],'MODEL_SEMANTIC_BINDING','Модель относится к другому последовательному заданию.')
    if 'training_state_schema' in card:
        from .server.resume_compatibility import SCHEMA as state_schema,semantic_identity
        require(card['training_state_schema']==state_schema and card.get('semantic_sha256')==semantic_identity(
            dict(seed=expected['seed']),expected['input_manifest_sha256'],card['dataset_sha256'],target,expected['protocol_sha256']),
            'MODEL_SEMANTIC_BINDING','Модель принадлежит другому fixed50-плану.')
    return card

def validate_generation(cards):
    require(set(cards)==set(TARGETS),'MODEL_SET_INCOMPLETE','Получены не все три целевые модели.')
    require(len({c['model_kind'] for c in cards.values()})==1,'MODEL_GENERATION_MIXED','Нельзя смешать фиксированный и адаптивный режимы.')
    for key in ('input_manifest_sha256','dataset_sha256','protocol_sha256'):
        require(len({card[key] for card in cards.values()})==1,'MODEL_GENERATION_MIXED','Каналы принадлежат разным поколениям обучения.')
    require(len({tuple(c['source_TRAIN']) for c in cards.values()})==1,'MODEL_GENERATION_MIXED','Каналы обучены на разных TRAIN.')

class ModelReturn:
    def __init__(self,client,root,context):
        from .remote_receive import safe_path
        self.client=client;self.root=Path(root).resolve();self.context=context;self.checked={};self.models={};self.cards={};self.no_gain=set()
        self.private=safe_path(self.root,'.compass-model-return');self.private.mkdir(exist_ok=True)
        os.chmod(self.private,0o700)
        marker=self.private/'binding.json'
        if marker.exists():require(read_json(marker)==context,'MODEL_RETURN_BINDING','Папка принадлежит другому обучению.')
        else:atomic_json(marker,context)
        self.state=None
    def reject(self,error):
        receipt=dict(schema=SCHEMA,**self.context,state='MODEL_RETURN_REJECTED',models={},received_models=0,expected_models=3,
                     model_set_file=None,model_set_sha256=None,scientific_qualification=False,server_files_deleted=False,
                     error=error.as_dict() if hasattr(error,'as_dict') else dict(code=type(error).__name__,message=str(error)))
        path=self.root/'model-acceptance.json';_write(path,receipt)
        folder=self.client.cache/'model-returns';folder.mkdir(parents=True,exist_ok=True)
        _write(folder/(digest(self.context['binding'])+'.json'),dict(schema=SCHEMA,binding=self.context['binding'],receipt_file=str(path),receipt_sha256=file_hash(path)))
        return dict(model_state='MODEL_RETURN_REJECTED',received_models=0,expected_models=3,model_set=None,model_receipt=str(path))
    def _checked(self,artifact):
        from .remote_receive import safe_path,file_identity
        path=safe_path(self.root,artifact['export_path']);h=sha256(artifact['sha256'])
        require(path.is_file() and path.stat().st_size==artifact['size_bytes'],'MODEL_FILE_MISSING','Файл модели ещё не получен полностью.')
        stat=file_identity(path)
        if self.checked.get(str(path))!=(h,stat):
            require(file_hash(path)==h and file_identity(path)==stat,'MODEL_FILE_CHANGED','Изменился полученный файл модели.')
            self.checked[str(path)]=(h,stat)
        return path
    def accept(self,units):
        _write(self.private/'catalog.json',dict(context_sha256=digest(self.context),units=units))
        seen=set()
        for unit in units:
            target=unit['target'];require(target in TARGETS and target not in seen,'MODEL_TARGET_DUPLICATE','Повтор целевого канала в возвращённом наборе.');seen.add(target)
            if not unit['received']:continue
            artifacts=unit['requested'];names={a['export_path']:a for a in artifacts}
            require(len(names)==len(artifacts),'MODEL_ARTIFACT_CONFLICT','Повтор пути возвращённой модели.')
            if self.context.get('operation')=='FINETUNE_ADAPTIVE':
                reports=[a for a in artifacts if Path(a['export_path']).name=='adaptive-report.json']
                require(len(reports)==1,'MODEL_SELECTION_REPORT','Нет отчёта адаптивного канала.')
                report=read_json(self._checked(reports[0]))
                if report.get('state')=='NO_INNER_GAIN':
                    from .adaptive_protocol import AdaptiveController
                    require(report['target']==target and AdaptiveController.restore(report['controller']).select()==report['selection'] and report['model'] is None,'MODEL_SELECTED_POLICY','Неверный исход NO_INNER_GAIN.')
                    if self.context['environment_kind']=='REAL':
                        plans=[a for a in artifacts if Path(a['export_path']).name=='plan.json'];require(len(plans)==1,'MODEL_PLAN_CHANGED','Нет исходного no-gain плана.')
                        plan=read_json(self._checked(plans[0]));expected=self.context['training_input'];controller=AdaptiveController.restore(report['controller'])
                        require(report.get('plan_sha256')==digest(plan) and plan['target']==target and plan['sources']==expected['source_TRAIN']==controller.sources
                            and plan['input_manifest_sha256']==expected['input_manifest_sha256'] and plan['profile_sha256']==expected['profile_sha256'],'MODEL_TRAIN_BINDING','NO_INNER_GAIN относится к другим TRAIN.')
                    self.no_gain.add(target);continue
            if self.context['environment_kind']=='REAL':
                manifests=[a for a in artifacts if Path(a['export_path']).name=='model_manifest.json']
                # Legacy sequential jobs have one logical unit per target.
                require(len(manifests)==1,'MODEL_MANIFEST_MISSING','Нет единственного финального manifest канала.')
                a=manifests[0];path=self._checked(a);card=validate_real_card(read_json(path),target,self.context)
                checkpoint_name=str(Path(a['export_path']).parent/relative(card['file']))
                require(checkpoint_name in names and names[checkpoint_name]['sha256']==card['sha256'],'MODEL_CHECKPOINT_BINDING','Веса не совпали с target manifest.')
                checkpoint=names[checkpoint_name];self._checked(checkpoint)
                if card.get('schema')=='compass.adaptive-model/1':
                    from .adaptive_model import validate_evidence
                    plans=[a for a in artifacts if Path(a['export_path']).name=='plan.json'];require(len(plans)==1,'MODEL_PLAN_CHANGED','Нет исходного плана.')
                    validate_evidence(card,read_json(self._checked(plans[0])),report)
                self.cards[target]=card
                self.models[target]=dict(target=target,manifest_file=a['export_path'],manifest_sha256=a['sha256'],
                    checkpoint_file=checkpoint_name,checkpoint_sha256=checkpoint['sha256'],model_kind=card['model_kind'])
            else:
                candidates=[a for a in artifacts if Path(a['export_path']).name in (('last_model.pt',) if self.context.get('operation')=='FINETUNE_ADAPTIVE' else ('fixture-model.json',target+'-fixture-model.json'))]
                require(len(candidates)==1,'MODEL_MANIFEST_MISSING','Нет тестовой модели канала.')
                a=candidates[0];card=read_json(self._checked(a))
                require(card.get('model_kind')==('SYNTHETIC_ADAPTIVE_THRESHOLD_NOT_CPSAM' if self.context.get('operation')=='FINETUNE_ADAPTIVE' else 'SYNTHETIC_LINEAR_NOT_CPSAM') and card.get('target',target)==target,
                        'SYNTHETIC_MODEL_SCOPE','Тестовый результат не является реальной моделью CPSAM.')
                self.models[target]=dict(target=target,model_file=a['export_path'],sha256=a['sha256'],model_kind=card['model_kind'])
        complete=set(self.models)==set(TARGETS);real=self.context['environment_kind']=='REAL';model_set=None
        if real and complete:
            validate_generation(self.cards)
            provenance=dict(schema=PROVENANCE,**self.context,scientific_qualification=False)
            value=dict(schema='compass.final-model-set/1',project_id=self.context['binding']['project_id'],models=self.models,provenance=provenance)
            if self.context.get('frozen_profiles'):value['frozen_profiles']=self.context['frozen_profiles']
            model_set=self.root/'final-model-set.json';_write(model_set,value)
        terminal_no_set=bool(self.no_gain) and len(self.no_gain|set(self.models))==3
        state='ADAPTIVE_NO_MODEL_SET' if terminal_no_set else 'READY_FOR_APPLICATION' if real and complete else 'SYNTHETIC_MODELS_RECEIVED' if complete else 'PARTIAL_MODELS_RECEIVED'
        receipt=dict(schema=SCHEMA,**self.context,state=state,models=self.models,
            received_models=len(self.models),expected_models=len(TARGETS),no_gain_targets=sorted(self.no_gain),training_mode_label='адаптивное обучение' if self.context.get('operation')=='FINETUNE_ADAPTIVE' else '50 эпох',model_set_file=model_set.name if model_set else None,
            model_set_sha256=file_hash(model_set) if model_set else None,
            local_files={str(Path(p).relative_to(self.root)):list(value[1]) for p,value in self.checked.items()},
            scientific_qualification=False,server_files_deleted=False)
        path=self.root/'model-acceptance.json';_write(path,receipt)
        folder=self.client.cache/'model-returns';folder.mkdir(parents=True,exist_ok=True);os.chmod(folder,0o700)
        pointer=dict(schema=SCHEMA,binding=self.context['binding'],receipt_file=str(path),receipt_sha256=file_hash(path))
        _write(folder/(digest(pointer['binding'])+'.json'),pointer)
        self.state=dict(model_state=state,received_models=len(self.models),expected_models=len(TARGETS),
                        model_set=str(model_set) if model_set else None,model_receipt=str(path))
        return self.state

def library(cache,project_id,*,errors=None):
    """Small verified receipts for the GUI; P09 re-verifies checkpoint bytes."""
    result=[]
    for pointer in sorted((Path(cache)/'model-returns').glob('*.json')):
        try:
            p=read_json(pointer)
            if p['schema']!=SCHEMA or p['binding']['project_id']!=project_id:continue
            file=Path(p['receipt_file'])
            require(file.is_file() and not file.is_symlink() and file_hash(file)==p['receipt_sha256'],'MODEL_RECEIPT_CHANGED','Изменилась запись принятой модели.')
            value=read_json(file);require(value['binding']==p['binding'] and value['schema']==SCHEMA,'MODEL_RETURN_BINDING','Изменилась привязка модели.')
            from .remote_receive import safe_path,file_identity
            require(all(list(file_identity(safe_path(file.parent,n)))==stat for n,stat in value.get('local_files',{}).items()),
                    'MODEL_FILE_CHANGED','Файлы принятой модели изменились; требуется проверка.')
            model_set=file.parent/value['model_set_file'] if value['model_set_file'] else None
            if model_set:require(model_set.is_file() and file_hash(model_set)==value['model_set_sha256'],'MODEL_SET_CHANGED','Набор моделей изменился.')
            result.append(dict(value,receipt_file=str(file),model_set=str(model_set) if model_set else None))
        except (OSError,ValueError,KeyError,TypeError,AttributeError,RemoteError) as error:
            if errors is not None:errors.append(dict(file=str(pointer),message=str(error)))
    return result

def _local_unit(root,unit):
    from .remote_receive import safe_path
    return unit.get('server_done',unit['received']) and bool(unit['requested']) and all(
        safe_path(root,a['export_path']).is_file() and safe_path(root,a['export_path']).stat().st_size==a['size_bytes'] for a in unit['requested'])

def recovery_candidates(cache,project_id):
    """Cheap discovery; all hashing happens in the receiving/background thread."""
    result=[]
    for record in library(cache,project_id):
        if record['state'] in ('READY_FOR_APPLICATION','SYNTHETIC_MODELS_RECEIVED','ADAPTIVE_NO_MODEL_SET'):continue
        root=Path(record['receipt_file']).parent;catalog=root/'.compass-model-return/catalog.json'
        try:
            value=read_json(catalog);units=value['units']
            if len(units)==3 and all(_local_unit(root,u) for u in units):result.append(root)
        except (OSError,ValueError,KeyError,TypeError,RemoteError):pass
    return result

def recover(cache,directory):
    """Complete acceptance after process loss using saved authenticated metadata.

    No connection or job mutation is needed when every final file arrived.
    Partial files remain partial; stale/corrupt manifests fail closed.
    """
    import fcntl,types
    from .remote_receive import safe_path,SCHEMA as receive_schema
    root=Path(directory).resolve();private=safe_path(root,'.compass-model-return')
    context=read_json(private/'binding.json');catalog=read_json(private/'catalog.json')
    require(catalog['context_sha256']==digest(context),'MODEL_RETURN_BINDING','Изменился локальный контекст возврата.')
    transport_root=safe_path(root,'.compass-receive')
    transport=read_json(safe_path(transport_root,'binding.json'))
    require(transport==dict(schema=receive_schema,**{k:context['binding'][k] for k in ('server_id','workspace_id','source_hash','project_id')}),
            'MODEL_RETURN_BINDING','Нет совпадающего журнала проверенной передачи.')
    if context['job_kind']=='BATCH':
        batch=read_json(safe_path(transport_root,'batch.json'))
        require(batch.get('batch_id')==context['binding']['batch_id'] and batch.get('batch_source_hash')==context['binding']['source_hash']
                and batch.get('input_snapshot_sha256')==context['input_snapshot_sha256'],'MODEL_RETURN_BINDING','Файлы относятся к другой партии.')
    units=catalog['units'];require(len(units)==3 and all(_local_unit(root,u) for u in units),'MODEL_FILES_INCOMPLETE','Не все финальные файлы получены.')
    lease=safe_path(transport_root,'writer.lock').open('a+b')
    try:
        try:fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RemoteError('RECEIVE_ALREADY_OWNED','В эту папку ещё идёт передача.')
        acceptor=ModelReturn(types.SimpleNamespace(cache=Path(cache)),root,context)
        try:return acceptor.accept([dict(u,received=True) for u in units])
        except Exception as error:acceptor.reject(error);raise
    finally:lease.close()

def receive_job(client,id_,destination,*,workers=4,watch=True,progress=None,cancel=None,poll_seconds=2,slice_seconds=None):
    """The legacy sequential route exposes final models only on SUCCEEDED."""
    from .remote_receive import receive_files
    import threading
    cancel=cancel or threading.Event();root=Path(destination).absolute();root.mkdir(parents=True,exist_ok=True)
    reader=client.readonly_copy();context=training_context(reader,id_,'JOB',root)
    while True:
        task=reader.request('GET','/v1/jobs/'+id_)
        if task['state']=='SUCCEEDED':break
        if cancel.is_set() or not watch or task['state'] not in ('QUEUED','RUNNING','LAUNCHING','WAIT_RESOURCE','PAUSING','CANCELLING'):
            active=task['state'] in ('QUEUED','RUNNING','LAUNCHING','WAIT_RESOURCE','PAUSING','CANCELLING')
            return dict(state='RECEIVED' if active and not cancel.is_set() and not watch else 'PAUSED',server_state=task['state'],full_roster_received=False,received_units=0,expected_units=3,model_state='WAITING_FINAL_MODELS',received_models=0,expected_models=3)
        if progress:progress(dict(model_state='WAITING_FINAL_MODELS',received_models=0,expected_models=3,server_state=task['state']))
        cancel.wait(poll_seconds)
    result=task['result'];require(result.get('operation')==context.get('operation','FINETUNE_FIXED_50') and result.get('environment_kind')==context['environment_kind'],'MODEL_JOB_BINDING','Изменился результат обучения.')
    artifacts=[dict(a,export_path=a['name']) for a in result.get('artifacts',[])]
    units=[]
    for target in TARGETS:
        selected=[a for a in artifacts if '/training/'+target+'/' in '/'+a['export_path'] or context.get('operation')=='FINETUNE_ADAPTIVE' and '/adaptive/'+target+'/' in '/'+a['export_path'] or Path(a['export_path']).name==target+'-fixture-model.json']
        units.append(dict(target=target,received=False,server_done=True,requested=selected))
    acceptor=ModelReturn(reader,root,context);acceptor.accept(units)
    transfer=receive_files(reader,task['project'],artifacts,root,workers=workers,progress=progress,cancel=cancel,slice_seconds=slice_seconds)
    try:accepted=acceptor.accept([dict(u,received=_local_unit(root,u)) for u in units])
    except Exception as error:acceptor.reject(error);raise
    atomic_json(root/'execution.json',result)
    received_units=sum(_local_unit(root,u) for u in units)
    return dict(transfer,transfer=transfer,received_units=received_units,expected_units=3,server_state=task['state'],full_roster_received=received_units==3,**accepted)
