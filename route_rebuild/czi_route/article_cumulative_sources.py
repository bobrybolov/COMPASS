"""Audit immutable TRAIN evidence. Historical readback and freshly verified bytes keep distinct statuses."""
from .analysis_contracts import verify_sealed
from .article_check_math import close
from .article_intake_io import check
from .article_inventory import _identifier
from .core import MODEL_SHA256, TARGETS, identity
from .learning_cumulative import design
from .learning_protocol import MULTIPROJECT_RECIPE as RECIPE, learning_rate, seed


def verified_bytes(scans, name, sha, size=None):
    row=scans.get(name)
    if row is None:
        return False
    check(row['sha256']==sha and type(row['bytes']) is int and row['bytes']>0
          and (size is None or row['bytes']==size), name+' bytes')
    return True


def source_catalog(ev, intake_id, experiment_id):
    intake=verify_sealed(ev.json('inputs.json'))
    check(intake['id']==intake_id and intake['CHECK_used_for_selection'] is False,'F06 TRAIN intake')
    a=ev.json('A/plan.json',intake['parent_plan'])
    plan_id=identity(a)
    commit=ev.json('A/plan-commit.json')
    check(commit==dict(sha256=intake['parent_plan'],plan_digest=plan_id) and a['experiment_id']==experiment_id
          and a['route']=='XY' and a['mode']=='FIXED_100' and a['model_engine']=='FULL_CPSAM'
          and a['only_gradient_role']=='TRAIN' and a['CHECK_used_for_selection'] is False
          and a['recipe']==RECIPE and a['recipe_sha256']==identity(RECIPE),'archived TRAIN plan')
    current={s['id']:s for s in intake['sources']}
    check(len(current)==len(intake['sources']) and all(s==current.get(s['id']) for s in a['sources']),'A pool lineage')
    old={s['biological_unit_id'] for s in a['sources']}
    specs=design(intake['sources'],old,a['targets'])
    check(set(a['targets'])==set(TARGETS) and len(old)==2 and len({s['biological_unit_id'] for s in current.values()})==4
          and len({s['provenance']['CZI_sha256'] for s in current.values()})==8,'four-animal study cohort')
    for target in TARGETS:
        check({s['id'] for s in a['sources'] if s['target']==target}
              ==next(set(b['sources']) for b in specs if b['branch']=='A' and b['target']==target),'original TRAIN roster')
    receipt=verify_sealed(ev.json('byte-inventory.json'),'compass.cumulative-byte-inventory/1')
    check(receipt['method']=='SHA256_FULL_FILE' and receipt['host'] and receipt['acquired_utc'],'byte verification method')
    scans=dict(receipt['files'])
    check(verified_bytes(scans,'inputs.json',ev.files['inputs.json']),'byte verification intake')
    ready=ev.json('inputs-ready.json')
    check(ready['id']==intake['id'] and ready['source']==intake['code'] and ready['overlap']==[]
          and ready['distinct_check_CZI']==ready['check_fields']==len(intake['check'])
          and ready['distinct_train_CZI']==ready['train_fields']==8 and _identifier(ready['dataset_sha256']),
          'frozen TRAIN dataset')
    # A server receipt may arrive after the B/C/D weights returned to the workstation.
    if (ev.directory/'A/byte-inventory.json').is_file():
        original=verify_sealed(ev.json('A/byte-inventory.json'),'compass.cumulative-byte-inventory/1')
        check(original['method']=='SHA256_FULL_FILE' and original['host'] and original['acquired_utc'],
              'original byte verification method')
        observed=original['files']
        check(verified_bytes(observed,'inputs.json',ev.files['inputs.json'])
              and verified_bytes(observed,'inputs-ready.json',ev.files['inputs-ready.json'])
              and verified_bytes(observed,'dataset/dataset.json',ready['dataset_sha256']),
              'original receipt belongs to another dataset')
        allowed={'BASE/model.pt','dataset/dataset.json'}|{'A/'+t+'/model.pt' for t in TARGETS}|{
            'A/pool/'+s['data']['file'] for s in a['sources']}
        for name in sorted(allowed):
            if name in observed:
                check(name not in scans or scans[name]==observed[name],'conflicting original byte verification')
                scans[name]=observed[name]
    complete=ev.json('A/TRAIN_COMPLETE.json')
    historical=ev.json('A/FINAL-READBACK.json')
    archived=ev.json('A/report.json',historical['report_sha256'])
    check(complete['plan_sha256']==historical['plan_sha256']==archived['train_plan_sha256']==intake['parent_plan']
          and complete['CHECK_arrays_read']==0 and complete['models_complete']==historical['model_weights_verified']==len(TARGETS)
          and historical['state']=='EXACT_READBACK' and archived['status']=='VERIFIED_COMPLETED_CHECK'
          and historical['model_paths']==intake['parents'],'original model verification')
    replay=ev.json('A/RESUME_A10_PROOF.json',complete['rebind_proof_sha256'])
    dataset=ev.json('A/dataset.json',replay['dataset_sha256'])
    check(replay['state']=='EXACT_A10_REPLAY_PASSED' and replay['plan_file_sha256']==intake['parent_plan']
          and replay['expected_sha256']==replay['replayed_sha256'] and dataset['CHECK_arrays_read']==0 and dataset['route']=='XY',
          'A optimizer and dataset')
    from .flow_targets import CELLPOSE_DYNAMICS_SHA256
    check(dataset['binding']==identity(dict(sources=a['sources'],route='XY',flow_sha256=CELLPOSE_DYNAMICS_SHA256)),
          'archive TRAIN dataset binding')
    sampler=ev.json('A/CHECK_READER_AND_DOSE_AUDIT.json')['sampler']
    pool=[]
    for s in a['sources']:
        d=s['data']
        check(d['file']=='objects/'+d['sha256'] and d['bytes']>0 and
              any(r['source']==s['id'] and r['biological_unit_id']==s['biological_unit_id']
                  for r in dataset['targets'][s['target']]),'A dataset source')
        pool.append(dict(source=s['id'],target=s['target'],animal=s['biological_unit_id'],**d,
             bytes_verified=verified_bytes(scans,'A/pool/'+d['file'],d['sha256'],d['bytes']),
             sampler_visits=sampler[s['target']]['visits_by_source'][s['id']]))
    for spec in (b for b in specs if b['branch']=='A'):
        check(all(r['sampler_visits']==spec['updates']*spec['source_shares'][r['source']] for r in pool
                  if r['target']==spec['target']),'archived A sampler replay')
    return intake,a,specs,complete,archived,pool,scans,ready


def archive_point(ev, a, spec, complete, scans, exposure):
    target=spec['target']
    prefix='A/targets/'+target+'/'
    accepted=complete['models'][target]
    card=ev.json(prefix+'model-card.json',accepted['card_sha256'])
    commit=ev.json(prefix+'model-commit.json')
    report=ev.json(prefix+'training-report.json')
    check(identity(ev.json(prefix+'inference-profile.json'))==card['inference_profile_sha256'],'A inference profile')
    step=spec['updates']
    check(accepted['card_file']=='targets/'+target+'/model-card.json' and card['target']==target and
          card['sha256']==commit['weights_sha256']==accepted['weights_sha256'] and card['plan_sha256']==
          commit['plan_sha256']==report['plan_sha256']==identity(a) and commit['card_sha256']==accepted['card_sha256']
          and card['base_root_sha256']==card['initialization_sha256']==MODEL_SHA256 and
          card['recipe_sha256']==a['recipe_sha256'] and card['experiment_id']==a['experiment_id']
          and card['updates']==accepted['updates']==card['dose']['fixed100_updates']==step and card['epochs']==accepted['epochs']==100
          and card['new_final_optimizer'] is True and card['fresh_final_from_declared_initial'] is True
          and sorted(card['source_TRAIN'])==spec['sources'] and card['dose']['source_shares']==spec['source_shares']
          and sorted(card['trained_biological_units'])==spec['animals'] and card['CHECK_used_for_selection'] is False
          and exposure['evidence_sha256']==accepted['card_sha256'],'archived A model')
    epochs=report['epoch_history']
    n=spec['updates_per_epoch']
    check(len(epochs)==card['epochs'] and report['model']==card and report['state']=='FINAL_MODEL_READY','A training report')
    for i,e in enumerate(epochs):
        check((e['epoch'],e['start_update'],e['end_update'],e['updates_observed'])==(i+1,i*n+1,(i+1)*n,n)
              and close(e['lr_min'],learning_rate(i*n,n,recipe=RECIPE))
              and close(e['lr_last'],learning_rate((i+1)*n-1,n,recipe=RECIPE)),'archived actual LR history')
    history={}
    for p in sorted((ev.directory/prefix/'checkpoint-history').glob('FINAL-*.json')):
        row=ev.json(prefix+'checkpoint-history/'+p.name)
        check(row['plan_sha256']==identity(a) and row['stage']=='FINAL' and _identifier(row['sha256'])
              and p.name==f"FINAL-{row['update']}-{row['sha256']}.json",'A checkpoint')
        history[row['update']]=row['sha256']
    check(set(range(10*n,step+1,10*n))<=set(history),'A checkpoint coverage')
    fresh=verified_bytes(scans,'A/'+target+'/model.pt',card['sha256'])
    return dict(model='A',branch='A',target=target,job=identity(a),weights=card['sha256'],initial_weights=MODEL_SHA256,
        parent_card=None,card=accepted['card_sha256'],update=step,planned=step,seed=seed(a['seed'],target,'FINAL'),
        schedule_epoch=n,history=history,lr_history=epochs,
        weight_state='BYTES_VERIFIED' if fresh else 'ARCHIVED_EXACT_READBACK',runtime=card['runtime'],
        optimizer='FRESH_FROM_BASE',recorded=report['recorded_at_utc'],terminal='ARCHIVED',stage='COMPLETE')


def subsequent(ev, spec, intake, a, parent, scans, exposure):
    branch,t=spec['branch'],spec['target']
    prefix='training/'+branch+'/'+t+'/'
    plan=ev.json(prefix+'plan.json')
    n=spec['updates_per_epoch']
    key=identity(plan)
    check(plan['branch']==branch and plan['target']==t and plan['intake_id']==intake['id']
          and sorted(plan['TRAIN'])==spec['sources'] and plan['source']==intake['code']
          and plan['initial_sha256']==(MODEL_SHA256 if branch=='B' else parent['weights'])
          and plan['recipe_sha256']==a['recipe_sha256'] and plan['seed']==seed(a['seed'],t,'FINAL')
          and plan['updates_per_epoch']==n and plan['updates']==spec['updates'] and
          plan['lr_schedule_updates_per_epoch']==spec['schedule_epoch'] and plan['optimizer_restart'] is True
          and plan['training_input']=='W' and plan['CHECK_arrays_read']==0 and _identifier(plan['article_operator']),
          'branch optimizer, dataset, parent or schedule')
    complete=ev.json(prefix+'complete.json')
    check(complete==dict(plan_sha256=key,updates=plan['updates'],milestones=spec['milestones']),'branch terminal')
    history={}
    for step in sorted(set(range(10*n,plan['updates']+1,10*n))|set(spec['milestones'])):
        r=ev.json(prefix+f'history/{step}.json')
        check(r['file']==f'state-{step}.pt' and r['update']==step and _identifier(r['sha256']),'branch checkpoint')
        history[step]=r['sha256']
    last=ev.json(prefix+'resume.json')
    terminal=ev.json(prefix+'terminal-state.json')
    check(last==terminal['released'] and last['update']==plan['updates'] and history[last['update']]==last['sha256']
          and terminal['reason']=='ALL_PRESCRIBED_UPDATES_AND_INFERENCE_WEIGHTS_VERIFIED','final optimizer disposition')
    points=[]
    for step in spec['milestones']:
        model=branch+str(step) if branch=='B' else branch
        record=exposure[model,t]
        card=ev.json(prefix+f'model-{step}.json',record['evidence_sha256'])
        name=f'model-{step}.pt'
        check(card==dict(plan,update=step,weights_file=name,weights_sha256=card['weights_sha256'])
              and _identifier(card['weights_sha256']) and verified_bytes(scans,prefix+name,card['weights_sha256']),
              'milestone weights or plan')
        points.append(dict(model=model,branch=branch,target=t,job=key,weights=card['weights_sha256'],
            initial_weights=plan['initial_sha256'],parent_card=parent['card'] if branch!='B' else None,
            card=record['evidence_sha256'],update=step,planned=spec['updates'],seed=plan['seed'],
            schedule_epoch=spec['schedule_epoch'],history={k:v for k,v in history.items() if k<=step},lr_history=[],
            weight_state='BYTES_VERIFIED',runtime=plan['runtime'],operator=plan['article_operator'],
            optimizer='FRESH_FROM_BASE' if branch=='B' else 'RESET_FROM_A',recorded=None,
            terminal='TERMINAL_OPTIMIZER_RELEASED',stage='COMPLETE'))
    return points
