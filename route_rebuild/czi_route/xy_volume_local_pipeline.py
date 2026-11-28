"""Local CPU assembly through the same pending/publication/return contracts."""
import time
from pathlib import Path
from czi_route import xy_volume_workflow as W,xy_volume_runtime as R
from czi_route.core import atomic_json,file_hash
from czi_route.remote_contracts import read_json,require,digest
from .xy_volume_coordinator import coordinator,options,recover_options
from .xy_volume_execution_context import ExecutionContext
from .xy_volume_acceptance import prepare_received,publish_prepared,recover,pending
from .xy_volume_progress import write_progress,Performance
from .xy_volume_return import verify_returns


def _ready(root,*,python=None,progress=lambda **v:None,external_boundary=lambda:None,use_cache=True):
    root=Path(root)
    with coordinator(root):
        recover_options(root);context=ExecutionContext(root,use_cache=use_cache);p=context.plan
        require(p['scope']=='PROJECT' and not any(r.get('GT') for r in p['units']),'XV_PIPELINE_SCOPE','Пакетный local CPU маршрут только для GT-free PROJECT.')
        def boundary():context.boundary(external=external_boundary)
        from czi_route.server.qualification import code_identity
        performance=Performance(code_identity(),pins=context.identity)
        settings=options(read_json(root/'pipeline-settings.json') if (root/'pipeline-settings.json').exists() else None)
        report=recover(root,context=context) or W.read_report(root/'report.json')
        known={r['key'] for r in report['rows'] if r.get('unit') and r['state']!='PARTIAL_SOLUTION'};computed=len(known);batches=0
        performance.initial_completed_cycles=len(read_json(root/'return-index.json')['units']) if (root/'return-index.json').exists() else 0
        atomic_json(root/'state.json',dict(state='RUNNING',completed=len(known),expected=len(context.rows)))
        write_progress(root,context,report=report,computed=computed,queued=len(context.rows)-computed,running=0);last_update=0.
        try:
            for row in context.rows:
                boundary()
                if row['blockers'] or row['key'] in known:continue
                try:
                    def update(**v):
                        nonlocal last_update
                        if time.monotonic()-last_update>=1:
                            write_progress(root,context,report=report,computed=computed,queued=max(0,len(context.rows)-computed-1),running=1);last_update=time.monotonic()
                        atomic_json(root/'progress.json',dict(v,scene_id=row['scene_id'],target=row['target'],method=row['method']));progress(**v)
                    with performance.stage('CPU_ASSEMBLY'):
                        unit=root/'staging'/row['key'];input_path=R.checked(root,row['input'],row['input_sha256']);profile=read_json(root/row['profile']);require(digest(profile)==row['profile_sha256'],'XV_PROFILE_CHANGED','Профиль изменён перед вычислением.');R.assemble(input_path,profile,unit,python=python,boundary=boundary,progress=update)
                    computed+=1
                    receipt=dict(units=[dict(ordinal=0,scene_id=row['scene_id'],target=row['target'],server_state='SUCCEEDED',received=True,requested=[dict(export_path=str((unit/'unit.json').relative_to(root)),sha256=file_hash(unit/'unit.json'))])])
                    with performance.stage('VERIFICATION'):prepare_received(root,receipt,root,context=context,unit_keys=[row['key']],boundary=boundary,max_pending_bytes=settings['pending_bytes'])
                except W.Held:raise
                except Exception as error:
                    if getattr(error,'code',None)=='XV_BACKPRESSURE':
                        report=publish_prepared(root,context=context,force=True) or report
                        W.control(root,'PAUSE');raise W.Held('RESOURCE_WAIT')
                    atomic_json(root/'pending-errors'/(row['key']+'.json'),dict(code=getattr(error,'code',type(error).__name__),message=str(error)))
                with performance.stage('PUBLICATION'):changed=publish_prepared(root,context=context,maximum_wait=settings['publication_wait_seconds'])
                if changed:
                    report=changed;batches+=1;accepted={r['key'] for r in report['rows'] if r.get('unit') and r['state']!='PARTIAL_SOLUTION'};newly=accepted-known;known=accepted
                    with performance.stage('RECEIVER_SHA'):verify_returns(root,context=context,keys=newly)
                write_progress(root,context,report=report,computed=computed,queued=len(context.rows)-computed,running=1)
            while pending(root,context) or any((root/'pending-errors').glob('*.json')):
                with performance.stage('PUBLICATION'):report=publish_prepared(root,context=context,force=True) or report
                batches+=1
            with performance.stage('FINAL_SHA'):index=verify_returns(root,context=context,final=True)
            write_progress(root,context,report=report,computed=computed,queued=0,running=0)
            W.accept(root);atomic_json(root/'state.json',dict(state='MASKS_READY' if report['completed_units']==report['expected_units'] else 'PARTIAL',completed=report['completed_units'],expected=report['expected_units']))
            performance.write(root,completed_cycles=len(index['units']),correctness='EXACT_NATIVE_RECEIPTS',cache=context.verification,completed_batches=batches);return report
        except W.Held as held:
            while pending(root,context):report=publish_prepared(root,context=context,force=True) or report
            accepted={r['key'] for r in report['rows'] if r.get('unit') and r['state']!='PARTIAL_SOLUTION'}
            with performance.stage('RECEIVER_SHA'):index=verify_returns(root,context=context,keys=accepted-known)
            atomic_json(root/'state.json',dict(state=held.state,completed=report['completed_units'],expected=report['expected_units']))
            write_progress(root,context,report=report,computed=computed);performance.write(root,completed_cycles=len(index['units']),cache=context.verification,completed_batches=batches);return report


def _route(root,*,python=None,xy_python=None,progress=lambda **v:None,external_boundary=lambda:None,use_cache=True):
    root=Path(root);raw=read_json(root/'plan.json')
    missing=any('WAIT_XY_PREDICTION' in r['blockers'] and not (root/'resolutions'/(r['key']+'.json')).exists() for r in raw['units'])
    if not missing:return _ready(root,python=python,progress=progress,external_boundary=external_boundary,use_cache=use_cache)
    # Preserve the existing missing-XY executor, including its exact reuse and
    # model/processed-W gates. The ready-XY optimized path never calls it.
    with coordinator(root):
        recover_options(root);context=ExecutionContext(root,use_cache=use_cache);p=context.plan
        require(p['scope']=='PROJECT' and not any(r.get('GT') for r in p['units']),'XV_PIPELINE_SCOPE','Missing XY маршрут только для PROJECT.')
        if not (root/'auto-budget.json').exists():atomic_json(root/'auto-budget.json',dict(deadline_utc=context.deadline(),plan_sha256=context.plan_sha256))
        write_progress(root,context,computed=0,queued=len(p['units']),running=0)
    report=W.run(root,python=python,xy_python=xy_python,progress=progress,external_boundary=external_boundary)
    with coordinator(root):
        context=ExecutionContext(root,use_cache=use_cache);state=read_json(root/'state.json')['state']
        verify_returns(root,context=context,final=state not in ('PAUSED','PAUSED_LIMIT','CANCELLED'))
        write_progress(root,context,report=report,computed=report['completed_units'],queued=0,running=0)
    return report


def run(root,*,python=None,xy_python=None,progress=lambda **v:None,external_boundary=lambda:None,use_cache=True):
    try:return _route(root,python=python,xy_python=xy_python,progress=progress,external_boundary=external_boundary,use_cache=use_cache)
    except Exception as error:
        if getattr(error,'code',None) in ('XV_WRITER','XV_PIPELINE_SCOPE'):raise
        root=Path(root)
        try:
            with coordinator(root):
                intent=read_json(root/'control.json')['intent']
                if intent=='RUN':W.control(root,'PAUSE')
                atomic_json(root/'state.json',dict(state='CANCELLED' if intent=='CANCEL' else 'RECOVERING',reason=getattr(error,'code',type(error).__name__)))
        except Exception:pass  # Never overwrite an active writer or the original failure.
        raise
