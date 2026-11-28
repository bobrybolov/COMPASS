"""Prepared immutable continuation; never stops or replays the old coordinator."""
import time
from pathlib import Path
from czi_route.core import atomic_json,file_hash
from czi_route.remote_contracts import read_json,digest,require,new_id
from czi_route import xy_volume_workflow as W
from .xy_volume_execution_context import ExecutionContext
from .xy_volume_acceptance import strict_unit
from .xy_volume_coordinator import coordinator


def prepare(root,destination,proof,*,owner_deadline_utc,operator_manifest):
    root=Path(root).resolve();destination=Path(destination).resolve()
    require(proof.get('schema')=='compass.xy-volume-quiescence/1' and proof.get('process_state')=='STOPPED_CONFIRMED'
            and proof.get('active_jobs')==[] and proof.get('unknown_commands')==[] and proof.get('publication_state')=='IDLE'
            and proof.get('poweroff_state')=='NOT_IN_PROGRESS' and 0<=time.time()-proof.get('observed_at',0)<=10,
            'XV_CONTINUATION_QUIESCENCE','Нужна свежая сверка завершения прежнего координатора, его jobs, публикации и poweroff.')
    require(type(owner_deadline_utc) in (int,float) and time.time()+10<owner_deadline_utc<=proof['owner_deadline_utc'],'XV_CONTINUATION_DEADLINE','Continuation не продлевает исходный owner deadline.')
    require(proof['plan_sha256']==file_hash(root/'plan.json') and proof['project_id']==read_json(root/'plan.json')['project_id'],'XV_CONTINUATION_BINDING','Proof другого frozen проекта.')
    from czi_route.server.qualification import code_identity
    require(isinstance(proof.get('identity'),dict) and all(proof['identity'].get(k) for k in ('host','host_key_sha256','server_id','workspace_id','boot_id','source_hash')) and proof['identity']['source_hash']==code_identity(),'XV_CONTINUATION_BINDING','Исходная native версия не совпала.')
    require(not destination.exists() and not destination.is_relative_to(root),'XV_CONTINUATION_SCOPE','Нужен новый отдельный receipt prefix.')
    with coordinator(root):
        journal=root/'publication-journal.json'
        require(not journal.exists() or read_json(journal).get('state')=='COMMITTED','XV_PUBLICATION_RECOVERING','Сначала recovery прежней публикации.')
        require(read_json(root/'control.json')['intent']!='RUN','XV_CONTINUATION_QUIESCENCE','Исходный RUN ещё не закрыт.')
        report=W.read_report(root/'report.json');context=ExecutionContext(root,use_cache=False,binding=proof['identity'])
        reused=[]
        for row in report['rows']:
            if not row.get('unit'):continue
            u=strict_unit(root/row['unit']);context.unit_binding(context.row(row['key']),u)
            reused.append(dict(key=row['key'],unit_sha256=file_hash(root/row['unit'])))
        known={v['key'] for v in reused}
        require(set(proof.get('computed_unit_keys',[]))<=known,'XV_CONTINUATION_RETURN_REQUIRED','Есть вычисленные units вне native registry; сначала принять исходные receipts, повтор запрещён.')
        destination.mkdir(parents=True)
        value=dict(schema='compass.xy-volume-continuation/1',id=new_id(),state='PREPARED_NOT_STARTED',root=str(root),identity=proof['identity'],
                   plan_sha256=context.plan_sha256,owner_deadline_utc=owner_deadline_utc,operator_manifest=operator_manifest,
                   reused_units=reused,proof=proof,proof_sha256=digest(proof),old_receipts_overwritten=False,automatic_start=False)
        atomic_json(destination/'continuation.json',value);return value
