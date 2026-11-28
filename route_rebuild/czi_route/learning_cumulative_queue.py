"""Prepare a prospective study from registered TRAIN runs; reconcile existing server commands on each visit."""
import fcntl
from pathlib import Path

from .analysis_contracts import verify_sealed
from .article_intake_io import check, document, member
from .core import atomic_json,file_hash,identity
from .learning_cumulative import SCHEMA,validate_job
from .learning_protocol import MULTIPROJECT_RECIPE as RECIPE
from . import learning_cumulative_remote as remote


def prepare(workspaces, experiment_id, expanded_root, old_root, *, boundary=lambda:None):
    from .server.qualification import code_identity
    from .training_plan import cumulative_study
    expanded_root,old_root=map(lambda x:Path(x).resolve(strict=True),(expanded_root,old_root))
    def read_run(root):
        a=document(member(root,'plan.json'))
        receipt=document(member(root,'plan-commit.json'))
        if receipt.get('schema')=='compass.learning-plan-commit/1':
            from .learning_run import plan
            check(plan(root)==a,'canonical run commit')
        else:
            check(identity(a)==receipt['plan_digest'] and a['only_gradient_role']=='TRAIN'
                  and a['CHECK_used_for_selection'] is False,'original research run')
        check(file_hash(member(root,'plan.json'))==receipt['sha256'] and a['experiment_id']==experiment_id and
              a['route']=='XY' and a['recipe']==RECIPE and all(s['role']=='TRAIN' for s in a['sources']),
              'frozen XY TRAIN run')
        return a
    expanded=read_run(expanded_root);old=read_run(old_root)
    check(old['mode']=='FIXED_100' and old['data_environment']==expanded['data_environment']
          and set(expanded['targets'])<=set(old['targets']),'parent cohort')
    rows=expanded['sources'];index={s['id']:s for s in rows}
    check(all(index.get(s['id'])==s for s in old['sources']),'saved original TRAIN changed')
    for s in old['sources']:
        boundary()
        obj=s['data'];source=member(old_root,'pool/'+obj['file'])
        check(obj['file']=='objects/'+obj['sha256'] and source.stat().st_size==obj['bytes']
              and file_hash(source)==obj['sha256'],'original TRAIN pool bytes')
    original=sorted({s['biological_unit_id'] for s in old['sources']})
    dataset=member(expanded_root,'dataset/dataset.json')
    if not dataset.is_file():
        dataset=prepare_dataset(workspaces,expanded_root,expanded,boundary)
    meta=document(dataset)
    if expanded['data_environment']=='REAL':
        from .flow_targets import CELLPOSE_DYNAMICS_SHA256
        check(meta.get('binding')==identity(dict(sources=expanded['sources'],route='XY',flow_sha256=CELLPOSE_DYNAMICS_SHA256))
              and meta.get('CHECK_arrays_read')==0 and meta.get('route')=='XY','expanded TRAIN dataset binding')
    parents={};weights={};runtimes={}
    for t in expanded['targets']:
        boundary()
        aroot=member(old_root,'targets/'+t)
        card=document(member(aroot,'model-card.json'));commit=document(member(aroot,'model-commit.json'))
        check(file_hash(member(aroot,'model-card.json'))==commit['card_sha256'] and
              card['target']==t and card['plan_sha256']==commit['plan_sha256']==identity(old)
              and card['sha256']==commit['weights_sha256'] and card['epochs']==RECIPE['fixed_epochs']
              and set(card['source_TRAIN'])=={s['id'] for s in old['sources'] if s['target']==t}
              and card['updates']==len(original)*RECIPE['exposures_per_n']['XY']*card['epochs']
              and card['new_final_optimizer'] and card['CHECK_used_for_selection'] is False,'original A dose')
        base=card['initialization_sha256']
        p=member(old_root,'pool/objects/'+base)
        model=member(aroot,card['file'])
        check(file_hash(p)==base and file_hash(model)==card['sha256'],'BASE or A bytes unavailable')
        weights.update({base:str(p),card['sha256']:str(model)})
        parents[t]=dict(BASE=base,A=card['sha256'],card=commit['card_sha256'])
        runtime=expanded.get('runtime')
        bind_path=member(expanded_root,'execution-bindings/'+t+'.json')
        if runtime is None and bind_path.exists():
            binding=verify_sealed(document(bind_path),
                                  'compass.learning-execution-binding/1')
            check(binding['run_id']==expanded['run_id'] and binding['plan_sha256']==identity(expanded)
                  and binding['target']==t,'TRAIN device binding')
            runtime=binding['runtime']
        if runtime is None:
            runtime=card['runtime']
        check(isinstance(runtime,dict) and runtime,'missing execution runtime')
        for b in 'BCD':runtimes[b+'/'+t]=runtime
    study=cumulative_study(experiment_id,rows,original,parents,expanded['targets'],dataset_sha256=file_hash(dataset),
               runtime=next(iter(runtimes.values())),runtime_by_job=runtimes,code=code_identity(),environment=expanded['data_environment'],base_seed=old['seed'])
    home=Path(workspaces)/study['id'];home.mkdir(parents=True,exist_ok=True)
    atomic_json(home/'locations.json',dict(dataset=str(dataset.parent),weights=weights,
               server_project=sorted({s['project_id'] for s in rows})[0]))
    atomic_json(home/'study.json',study)
    return home


def prepare_dataset(workspaces,run,plan,boundary):
    """Materialize only the declared TRAIN rows, without changing the input run."""
    import os
    import subprocess
    import sys
    from tempfile import TemporaryDirectory
    from .learning_data import prepare_analytical
    base=Path(workspaces)/'datasets'
    base.mkdir(exist_ok=True,parents=True)
    key=identity(dict(inputs=plan['sources'],route='XY',environment=plan['data_environment'],recipe=plan['recipe']))
    final=base/key
    with (base/(key+'.lock')).open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if not final.exists():
            with TemporaryDirectory(dir=base) as tmp:
                stage=Path(tmp)/'data'
                boundary()
                if plan['data_environment']=='SYNTHETIC':
                    prepare_analytical(run/'pool',plan['sources'],stage,'XY')
                else:
                    interpreter=Path.home()/'.local/share/compass-czi63x/environments/cellpose-cpu-py312-candidate-v2/bin/python'
                    python=str(interpreter) if interpreter.is_file() else sys.executable
                    env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]),PYTHONDONTWRITEBYTECODE='1')
                    with (Path(tmp)/'prepare.log').open('w+') as log:
                        proc=subprocess.Popen([python,'-m','czi_route.learning_cumulative_queue',
                            str(run),identity(plan),str(stage)],
                            env=env,stdout=log,stderr=log)
                        try:
                            while proc.poll() is None:
                                boundary()
                                try:proc.wait(timeout=.25)
                                except subprocess.TimeoutExpired:pass
                        finally:
                            if proc.poll() is None:
                                proc.terminate()
                                proc.wait()
                        log.seek(0)
                        check(proc.returncode==0,'TRAIN flow preparation: '+log.read()[-1200:])
                boundary()
                stage.rename(final)
    return member(final,'dataset.json')


def read(workspace,experiment_id):
    s=verify_sealed(document(member(workspace,'study.json')),SCHEMA)
    check(s['experiment_id']==experiment_id and s['CHECK_used_for_selection'] is False and
          s['production_registration'] is False and all(validate_job(j)['experiment_id']==experiment_id for j in s['jobs']),
          'foreign study')
    return s


def transfer(workspace,job):
    """Start a scoped handoff from a verified, explicitly paused research branch."""
    root=Path(workspace)
    study=read(root,job['experiment_id'])
    check(any(j==job for j in study['jobs']),'unrelated transfer branch')
    state=branch_status(root,job)
    check(state['state']=='PAUSED' and state.get('received'),'receive the original paused checkpoint first')
    from .learning_cumulative_recovery import files
    snapshot=Path(state['received'])
    status,_=files(snapshot,job)
    check(status['update']==state['update'] and 0<status['update']<job['updates'],'paused optimizer cursor')
    origin=document(member(root,job['id']+'/address.json'))
    ticket=dict(job=job['id'],snapshot=str(snapshot.resolve(strict=True)),update=status['update'],
                state_sha256=status['state_file']['sha256'],origin=origin,server_job=state['job_id'])
    dest=root/'transfers'/identity(ticket)
    dest.mkdir(parents=True,exist_ok=True)
    atomic_json(dest/'study.json',study)
    atomic_json(dest/'locations.json',dict(document(member(root,'locations.json')),recovery=ticket))
    return dest


def branch_status(workspace,job):
    root=Path(workspace)/job['id']
    marker=root/'remote-commands/cumulative.json'
    if marker.is_file():
        cmd=document(marker)
        state={'state':'RECONCILE','command':cmd['command_id'],'job_id':(cmd.get('reply') or {}).get('id')}
    else:
        state={'state':'READY','job_id':None}
    observed=root/'observed.json'
    if observed.is_file():
        obs=document(observed)
        check(obs['job']==job['id'],'unrelated queue progress')
        state.update(obs)
    return state


def advance(workspace,job,client,project,profile,deadline,*,send=False,progress=None,intent=None):
    root=Path(workspace)
    home=member(root,job['id']);home.mkdir(exist_ok=True)
    with (home/'command.lock').open('a+b') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        binding=dict(server=client.snapshot['server_id'],workspace=client.snapshot['workspace_id'],project=project['id'])
        locations=document(member(root,'locations.json'))
        check(project['id']==locations['server_project'],'server project does not match the frozen TRAIN scope')
        ticket=locations.get('recovery')
        if ticket:
            check(job['id']==ticket['job'] and (binding['server'],binding['workspace'])!=
                  (ticket['origin']['server'],ticket['origin']['workspace']),'transfer requires the assigned branch and another workspace')
        dest=home/'address.json'
        if dest.exists():check(document(dest)==binding,'previously accepted server and project')
        elif send:atomic_json(dest,binding)
        return _advance(root,job,client,project,profile,deadline,send,progress,intent)


def _advance(root,job,client,project,profile,deadline,send,progress,intent):
    locations=document(member(root,'locations.json'))
    st=branch_status(root,job)
    marker=root/job['id']/'remote-commands/cumulative.json'
    if marker.exists():
        saved=document(marker)
        check(saved['profile_id']==profile['id'],'reconcile on original device')
        reply=saved.get('reply')
        if not reply:
            known=client.request('GET','/v1/commands/'+saved['command_id'])
            reply=known.get('response') if known.get('found') else None
    else:reply=None
    if not reply and send:
        check(profile['environment_kind']==job['environment'] and profile.get('qualified') and
            'FINETUNE_EXPERIMENT' in profile['operations'] and
            (job['environment']!='REAL' or profile.get('device') in ('cuda','gpu')),'qualified device for training')
        recovery=locations.get('recovery')
        if recovery:
            cursor=document(member(recovery['snapshot'],'cursor.json'))
            check(cursor['job']==job['id'] and cursor['update']==recovery['update'] and
                  cursor['state_file']['sha256']==recovery['state_sha256'],'selected transfer changed')
        reply=remote.submit(client,project,profile,root,job,locations['weights'][job['initial_sha256']],
                         locations['dataset'],deadline,progress=progress,recovery=recovery['snapshot'] if recovery else None)
    if not reply:return st
    server_id=reply['id']
    item=client.request('GET','/v1/jobs/'+server_id)
    check(item['project']==project['id'] and item['spec']['operation']=='FINETUNE_EXPERIMENT','remote project')
    if intent is not None:
        from .remote_contracts import new_id
        check(intent in ('PAUSE','RESUME'),'unknown research control')
        previous=item['state']
        if intent=='RESUME' and previous in ('PAUSED','INTERRUPTED'):
            before=(item.get('learning_budget') or {}).get('deadline',saved['args']['deadline'])
            if before<time.time():
                extension=root/job['id']/('extend-'+str(before)+'.json')
                if not extension.exists():
                    atomic_json(extension,dict(command_id=new_id(),expected_deadline=before,deadline=deadline))
                payload=document(extension)
                if payload['deadline']<=time.time():
                    # An accepted extension is already reflected by the live budget above.
                    payload=dict(command_id=new_id(),expected_deadline=before,deadline=deadline)
                    atomic_json(extension,payload)
                client.request('POST','/v1/jobs/'+server_id+'/learning-budget',payload)
            client.control(server_id,intent)
        elif intent=='PAUSE' and previous in ('QUEUED','WAIT_RESOURCE','LAUNCHING','RUNNING'):
            client.control(server_id,intent)
        item=client.request('GET','/v1/jobs/'+server_id)
    counter=item.get('progress') or {}
    fence=counter.get('_identity',{})
    if counter.get('job')!=job['id'] or (fence.get('attempt_id'),fence.get('fence'))!=(item.get('attempt'),item.get('fence')):
        counter={}
    result=(item.get('result') or {}) if item['state'] in ('SUCCEEDED','PAUSED','CANCELLED') else {}
    update=result.get('update',counter.get('completed'))
    obs=dict(job=job['id'],job_id=server_id,state=item['state'],update=update,total=job['updates'],
             started=counter.get('started',item.get('started')),eta_seconds=counter.get('eta_seconds'),
             available_model_updates=sorted(map(int,result.get('releases',{}))))
    if result.get('state') in ('CUMULATIVE_MILESTONES_READY','CUMULATIVE_CHECKPOINT_READY'):
        out=remote.receive(client,project['id'],job,server_id,root/'received',progress=progress)
        obs.update(received=str(out),eta_seconds=0 if item['state']=='SUCCEEDED' else None)
    atomic_json(root/job['id']/'observed.json',obs)
    return obs


def with_profile(workspace,job,config,deadline,*,send,progress,intent=None):
    from .remote_client import Client
    from .remote_connection import Tunnel
    cfg=document(config)
    check(cfg['mode'] in ('SSH','LOOPBACK_TEST') and cfg.get('expected_server') and cfg.get('expected_workspace'),
          'select a bound COMPASS server profile')
    ws=Path(workspace);tunnel=None
    try:
        url=cfg['url']
        if cfg['mode']=='SSH':
            tunnel=Tunnel(cfg['ssh'],ws/'cumulative-ssh.log')
            url=tunnel.start()
        client=Client(url,Path(cfg['token_file']).expanduser().read_text().strip(),ws/'remote-client',
                      expected_server=cfg['expected_server'],expected_workspace=cfg['expected_workspace'],expected_source=job['code'])
        client.connect();client.bound()
        if cfg['mode']=='LOOPBACK_TEST':check(client.snapshot.get('test_server') is True,'test endpoint')
        anchor=document(member(ws,'locations.json'))['server_project']
        project=client.request('GET','/v1/projects/'+anchor)
        marker=ws/job['id']/'remote-commands/cumulative.json'
        pinned=document(marker)['profile_id'] if marker.exists() else None
        profiles=[p for p in client.snapshot['profiles'] if p.get('qualified') and
                  p['environment_kind']==job['environment'] and 'FINETUNE_EXPERIMENT' in p['operations'] and
                  (not pinned or p['id']==pinned) and (job['environment']!='REAL' or
                  p.get('gpu_uuid')==job['runtime'].get('gpu_uuid') and p.get('gpu_uuid'))]
        check(profiles,'no qualified device matching the frozen runtime')
        return advance(ws,job,client,project,sorted(profiles,key=lambda p:p['id'])[0],deadline,send=send,progress=progress,intent=intent)
    finally:
        if tunnel:tunnel.close()


if __name__=='__main__':
    import argparse
    from .learning_data import prepare as materialize
    parser=argparse.ArgumentParser(description='Prepare the frozen XY TRAIN data')
    parser.add_argument('run',type=Path)
    parser.add_argument('digest')
    parser.add_argument('output',type=Path)
    args=parser.parse_args()
    plan=document(member(args.run,'plan.json'))
    check(identity(plan)==args.digest and plan['route']=='XY' and plan['data_environment']=='REAL'
          and plan['only_gradient_role']=='TRAIN' and plan['CHECK_used_for_selection'] is False,'flow input changed')
    materialize(args.run/'pool',plan['sources'],args.output,'XY')
