"""Frozen update-matched XY research jobs. A is an accepted parent, B has two publications."""
from .analysis_contracts import sealed, verify_sealed
from .article_intake_io import check
from .article_inventory import _identifier
from .core import MODEL_SHA256, TARGETS, identity
from .learning_protocol import MULTIPROJECT_RECIPE as RECIPE, dose, seed

SCHEMA = 'compass.cumulative-study/1'
JOB = 'compass.cumulative-job/1'


def design(sources, original, targets, *, epochs=100):
    """Dose is anchored to the original phase; the enlarged B gets a full enlarged course."""
    check(type(epochs) is int and epochs > 0 and set(targets) <= set(TARGETS) and targets
          and len(set(targets)) == len(targets), 'study recipe')
    original = set(original)
    names = {s['biological_unit_id'] for s in sources}
    check(original and original <= names, 'original animals')
    check(all(s['role']=='TRAIN' for s in sources) and len({s['id'] for s in sources})==len(sources),
          'unique TRAIN inputs')
    branches = []
    for target in sorted(targets):
        rows = [s for s in sources if s['target']==target]
        prior = [s for s in rows if s['biological_unit_id'] in original]
        check({s['biological_unit_id'] for s in rows}==names and
              len({s['native_identity'] for s in rows})==len(rows), 'per-channel TRAIN cohort')
        old = dose(prior,'XY',recipe=RECIPE)
        full = dose(rows,'XY',recipe=RECIPE)
        first = old['updates_per_epoch']*epochs
        end = full['updates_per_epoch']*epochs
        for branch in 'ABCD':
            active = prior if branch in 'AD' else rows
            d = old if branch in 'AD' else full
            milestones = sorted({first,end}) if branch=='B' else [first]
            branches.append(dict(branch=branch,target=target,initial='BASE' if branch in 'AB' else 'A',
                    sources=sorted(s['id'] for s in active),animals=sorted({s['biological_unit_id'] for s in active}),
                    source_shares=d['source_shares'],updates_per_epoch=d['updates_per_epoch'],
                    schedule_epoch=old['updates_per_epoch'],milestones=milestones,updates=milestones[-1]))
    return branches


def freeze(experiment, sources, original, parents, targets, *, dataset_sha256, runtime, code,
           environment='REAL', base_seed=42, epochs=100, runtime_by_job=None):
    check(environment in ('SYNTHETIC','REAL') and _identifier(dataset_sha256) and _identifier(code),
          'dataset / operator')
    check(experiment and isinstance(runtime,dict) and bool(runtime), 'experiment / runtime')
    if environment=='REAL':
        check(epochs==RECIPE['fixed_epochs'], 'real fixed recipe')
    rows = sorted(sources,key=lambda s:s['id'])
    branches = design(rows,original,targets,epochs=epochs)
    jobs = []
    for b in branches:
        p = parents[b['target']]
        check(all(_identifier(p[k]) for k in ('BASE','A','card')) and p['A']!=p['BASE'], 'accepted weights')
        if environment=='REAL':
            check(p['BASE']==MODEL_SHA256 and all(s.get('environment')=='REAL' and s.get('reference_ready') is True
                  for s in rows),'accepted BASE and REAL TRAIN required')
        if b['branch']=='A':
            continue
        payload = dict(schema=JOB,experiment_id=experiment,environment=environment,code=code,
                dataset_sha256=dataset_sha256,runtime=(runtime_by_job or {}).get(b['branch']+'/'+b['target'],runtime),
                original_sources=sorted(s['id'] for s in rows if s['target']==b['target'] and s['biological_unit_id'] in original),
                recipe_sha256=identity(RECIPE),
                source_animals={s['id']:s['biological_unit_id'] for s in rows if s['id'] in b['sources']},
                seed=seed(base_seed,b['target'],'FINAL'),initial_sha256=p[b['initial']],parent_card=p['card'],
                checkpoint_interval=RECIPE['checkpoint_epochs']*b['updates_per_epoch'],**b)
        jobs.append(sealed(payload))
    return sealed(dict(schema=SCHEMA,experiment_id=experiment,original=sorted(original),
        source_hashes={s['id']:identity(s) for s in rows},parents=parents,branches=branches,jobs=jobs,
        only_gradient_role='TRAIN',CHECK_used_for_selection=False,production_registration=False))


def validate_job(job):
    verify_sealed(job,JOB)
    check(job['target'] in TARGETS and job['branch'] in ('B','C','D') and job['environment'] in ('REAL','SYNTHETIC')
          and job['recipe_sha256']==identity(RECIPE) and job['sources']==sorted(set(job['sources']))
          and job['sources'] and job['milestones']==sorted(set(job['milestones']))
          and all(type(n) is int and n>0 for n in (*job['milestones'],job['schedule_epoch'],job['updates_per_epoch']))
          and job['updates']==job['milestones'][-1] and job['checkpoint_interval']==RECIPE['checkpoint_epochs']*job['updates_per_epoch']
          and all(_identifier(job[k]) for k in ('initial_sha256','parent_card','dataset_sha256','code')),
          'frozen cumulative job')
    check(set(job['original_sources'])<=set(job['sources']),'original TRAIN membership')
    check(set(job['source_animals'])==set(job['sources'])==set(job['source_shares']) and
          sorted(set(job['source_animals'].values()))==job['animals'] and type(job['seed']) is int and 0<=job['seed']<2**31,
          'sample identities and seed')
    counts={a:list(job['source_animals'].values()).count(a) for a in job['animals']}
    check(all(job['source_shares'][s]==1/(len(counts)*counts[a]) for s,a in job['source_animals'].items()) and
          job['updates_per_epoch']==RECIPE['exposures_per_n']['XY']*len(counts),'animal and TRAIN shares')
    original=job['original_sources']
    check(original and original==sorted(set(original)) and
          job['schedule_epoch']==RECIPE['exposures_per_n']['XY']*len({job['source_animals'][s] for s in original})
          and (job['branch']!='D' or original==job['sources'])
          and job['initial']==('BASE' if job['branch']=='B' else 'A'),'original dose and parent')
    epochs,remainder=divmod(job['milestones'][0],job['schedule_epoch'])
    expected=sorted({epochs*job['schedule_epoch'],epochs*job['updates_per_epoch']}) if job['branch']=='B' else [epochs*job['schedule_epoch']]
    check(epochs>0 and not remainder and job['milestones']==expected and
          (job['environment']!='REAL' or epochs==RECIPE['fixed_epochs'] and
           (job['initial_sha256']==MODEL_SHA256)==(job['branch']=='B')),'prescribed branch dose')
    return job
