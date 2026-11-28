"""Use the existing fenced FINETUNE_EXPERIMENT queue and its durable command receipts."""
import time
import re
from pathlib import Path

from .article_intake_io import check, member
from .core import atomic_json, file_hash
from .learning_cumulative import validate_job
from .learning_cumulative_run import checked_dataset
from .remote_contracts import read_json


def submit(client, project, profile, workspace, job, initial, dataset, deadline, *, progress=None, recovery=None):
    from .learning_remote import submit as enqueue
    from .server.qualification import code_identity
    validate_job(job)
    check(job['code']==code_identity(),'operator changed')
    check(file_hash(initial)==job['initial_sha256'],'initialization bytes')
    root=Path(workspace)/job['id']
    root.mkdir(parents=True,exist_ok=True)
    marker=root/'remote-commands/cumulative.json'
    if deadline<=time.time():
        check(marker.is_file(),'allocation expired')
        existing=client.request('GET','/v1/commands/'+read_json(marker)['command_id'])
        check(existing.get('found'),'allocation expired before acceptance')
        return existing['response']
    name=root/'job.json'
    if name.exists():
        check(read_json(name)==job,'frozen queue input')
    else:
        atomic_json(name,job)
    rows=checked_dataset(dataset,job,lambda:None)
    files={'job.json':name,'initial.pt':Path(initial),'dataset/dataset.json':member(dataset,'dataset.json')}
    if job['environment']=='REAL':
        for row in rows:
            files['dataset/'+row['file']]=member(dataset,row['file'])
    if recovery is not None:
        from .learning_cumulative_recovery import files as recovery_files
        _,names=recovery_files(recovery,job)
        files.update({'resume/'+n:member(recovery,n) for n in names})
    args=dict(experiment_id=job['experiment_id'],run_id=job['id'],target=job['target'],plan_file='job.json',
        plan_sha256=job['id'],files={n:n for n in files if n!='job.json'},deadline=deadline,source_id=None)
    return enqueue(client,project,profile,root,'cumulative','FINETUNE_EXPERIMENT',files,args,
                   environment=job['environment'],progress=progress)


def server(ctx, operation, job):
    from .learning_run import execute_cumulative
    from .server.learning import copy_input
    from .server.qualification import require_qualification, runtime_inventory
    validate_job(job)
    args=ctx.request['request']
    check(operation=='FINETUNE_EXPERIMENT' and job['id']==args['run_id']==args['plan_sha256']
          and job['target']==args['target'] and job['experiment_id']==args['experiment_id']
          and job['code']==ctx.request['source_hash'] and job['environment']==ctx.request['environment_kind'],
          'server research job binding')
    runtime,profile=job['runtime'],None
    if job['environment']=='REAL':
        profile=ctx.request['profile']
        receipt=require_qualification(Path(ctx.request['workspace_root']),profile,operation)
        check(receipt['schema']=='compass.learning-runtime-qualification/2' and
              runtime_inventory(profile)==runtime,'qualified GPU runtime')
    root=ctx.folder/'cumulative'
    root.mkdir(exist_ok=True)
    for name in ('initial.pt','dataset/dataset.json'):
        copy_input(ctx,args['files'][name],member(root,name))
    rows=checked_dataset(root/'dataset',job,ctx.boundary)
    sections={'dataset/'+r['file'] for r in rows} if job['environment']=='REAL' else set()
    snapshot={n for n in args['files'] if n.startswith('resume/')}
    check(set(args['files'])=={'initial.pt','dataset/dataset.json'}|sections|snapshot,'TRAIN-only payload')
    for n in sorted(snapshot):
        check(re.fullmatch(r'resume/(job\.json|cursor\.json|(?:state|weights)-[1-9][0-9]*\.pt|history/[1-9][0-9]*\.json)',n),'recovery scope')
        copy_input(ctx,args['files'][n],member(root,n))
    if snapshot:
        from .learning_cumulative_recovery import restore,files as recovery_files
        _,names=recovery_files(root/'resume',job)
        check(snapshot=={'resume/'+n for n in names},'unreferenced recovery bytes')
        restore(root/'resume',root/'trajectory',job)
    for name in sorted(sections):
        ctx.boundary()
        copy_input(ctx,args['files'][name],member(root,name))
    from .server.control import Boundary
    from .learning_cumulative_recovery import files as recovery_files
    folder=root/'trajectory'
    def publication(state):
        result,names=recovery_files(folder,job)
        return dict(operation=operation,state=state,run_id=job['id'],target=job['target'],update=result['update'],
                plan_sha256=job['id'],experiment_id=job['experiment_id'],environment_kind=job['environment'],output_files=[ctx.output(folder/n) for n in names],
                releases=result['releases'],full_CPSAM_executed=job['environment']=='REAL',scientific_qualification=False)
    try:
        execute_cumulative(folder,job,root/'initial.pt',root/'dataset',runtime=runtime,
                           execution_profile=profile,boundary=ctx.boundary,progress=ctx.progress)
    except Boundary as interrupted:
        if (folder/'cursor.json').is_file():
            interrupted.recovery_result=publication('CUMULATIVE_CHECKPOINT_READY')
        raise
    return publication('CUMULATIVE_MILESTONES_READY')


def receive(client, project_id, job, server_job, destination, *, progress=None):
    """Return verified research weights or a paused optimizer without registering production models."""
    from .learning_cumulative_recovery import files as recovery_files
    from .core import identity
    validate_job(job)
    item=client.request('GET','/v1/jobs/'+server_job)
    result=item.get('result') or {}
    check(item['project']==project_id and item['spec']['operation']=='FINETUNE_EXPERIMENT' and
          (item['state'],result.get('state')) in (('SUCCEEDED','CUMULATIVE_MILESTONES_READY'),
              ('PAUSED','CUMULATIVE_CHECKPOINT_READY'),('CANCELLED','CUMULATIVE_CHECKPOINT_READY'))
          and result.get('execution_binding')==item['execution_binding'] and item['execution_binding']['source_hash']==job['code']
          and result.get('plan_sha256')==result.get('run_id')==job['id'] and result.get('target')==job['target']
          and result.get('experiment_id')==job['experiment_id'] and result.get('environment_kind')==job['environment'],
          'research result identity')
    path=Path(destination)/job['id']/('update-'+str(result['update'])+'-'+identity(result)[:16])
    outputs=[]
    for artifact in result['artifacts']:
        prefix='cumulative/trajectory/'
        name=artifact['name'].removeprefix(prefix)
        check(artifact['name']==prefix+name and re.fullmatch(
            r'job\.json|cursor\.json|(?:state|weights)-[1-9][0-9]*\.pt|history/[1-9][0-9]*\.json',name),
            'research return path')
        outputs.append(dict(artifact,export_path=name))
    check(len(outputs)==len({o['export_path'] for o in outputs}),'duplicate research artifact')
    client.download_many(project_id,outputs,path,workers=3,progress=progress)
    status,names=recovery_files(path,job)
    check(set(names)=={o['export_path'] for o in outputs} and status['update']==result['update']
          and status['releases']==result['releases'],'complete returned checkpoint')
    pointer=path.parent/'received.json'
    if pointer.exists():
        previous=read_json(pointer)
        check(previous['job']==job['id'],'received checkpoint belongs to another job')
        prior,_=recovery_files(member(path.parent,previous['folder']),job)
        from .learning_cumulative_recovery import compatible_prefix
        if prior['update']>=status['update']:
            compatible_prefix(status,prior)
            return path
        compatible_prefix(prior,status)
    atomic_json(pointer,dict(job=job['id'],folder=path.name,update=status['update'],result_sha256=identity(result)))
    return path
