"""Addressed model lineage and independence of physical CHECK observations."""
from pathlib import Path

from . import experiment_manager as E
from .learning_collections import _linked_sources, _physical, _same_region
from .remote_contracts import read_json, require, RemoteError
from .core import RouteError


def describe(root, value, model_id):
    require(model_id in value['models'], 'LEARNING_MODEL_MISSING', 'Выберите модель из каталога.')
    rows = []
    sources = value['sources']
    for model in E.lineage(value, model_id):
        card = read_json(E.checked(root, model['card']))
        E.checked(root, model['weights'])
        require(card['target'] == model['target'] and card['sha256'] == model['weights']['sha256'],
                'LEARNING_MODEL_CHANGED', 'Карта указывает другие веса или канал.')
        ids = set(card.get('source_TRAIN', []))
        exact = [sources[sid] for sid in sorted(ids & sources.keys())
                 if sources[sid]['role'] == 'TRAIN' and sources[sid]['target'] == model['target']]
        complete = bool(ids) and len(exact) == len(ids)
        if not complete:
            # Legacy cards name scenes, not immutable source revisions. Use
            # archived exact data hashes where they exist. A later GT for
            # that native field cannot serve as evidence of the older fit.
            from .learning_catalog_contracts import read_evidence_header
            evidence = read_evidence_header(root, model) or {}
            declared = evidence.get('verified_facts', {}).get('current_TRAIN', [])
            for fact in declared:
                ref = fact.get('registered_source_id') or fact.get('source_id')
                matches = [s for s in sources.values() if s['role']=='TRAIN' and s['target']==model['target']
                           and s['data']['sha256']==fact.get('data_sha256') and
                           (s['id']==ref or (fact.get('project_id') in value['projects'] and
                            E.scene_key(value,s['project_id'],s['scene_id'])==
                            E.scene_key(value,fact['project_id'],fact['scene_id'])))]
                if matches:
                    exact.append(min(matches,key=lambda s:s['id']))
            # Old D03 model rows can prove a physical exposure but lack a
            # per-revision address. Only an unambiguous registered revision
            # is an exact observed TRAIN, never all later W/GT revisions.
            # The original legacy importer must already have proved this
            # immutable exposure. An unknown exposure or absent modern
            # source revision cannot gain an exact binding by uniqueness.
            legacy_native=(model['exposure']['source_identities']
                           if model['exposure']['history_known'] and card.get('schema')!='compass.experiment-model/1' else [])
            for native in legacy_native:
                if any(s['native_identity']==native for s in exact):continue
                matches = [s for s in sources.values() if s['role']=='TRAIN' and
                           s['target']==model['target'] and s['native_identity']==native]
                if len({s['data']['sha256'] for s in matches})==1 and matches:
                    exact.append(min(matches,key=lambda s:s['id']))
            complete = bool(exact) and set(model['exposure']['source_identities']) <= {s['native_identity'] for s in exact}
        exact = list({s['id']:s for s in exact}.values())
        for source in exact:
            try:
                E.checked(root,source['data'])
                if source.get('catalog_evidence'):
                    from .learning_catalog_contracts import read_evidence
                    read_evidence(root,source)
            except (OSError,ValueError,KeyError,RemoteError,RouteError):
                complete=False
        parents = [p for p in dict.fromkeys([model.get('parent_model_id'), *model.get('selection_model_ids', [])]) if p]
        require(all(value['models'][p]['target'] == model['target']
                    and value['models'][p]['route'] == model['route']
                    and value['models'][p]['data_environment'] == model['data_environment']
                    and value['models'][p]['model_engine'] == model['model_engine'] for p in parents),
                'LEARNING_MODEL_PARENT', 'Канал, маршрут или среда предшественника не совпали.')
        run = value['runs'].get(model['run_id'])
        parent = model.get('parent_model_id')
        inherited = E.exposures(value, parent) if parent else dict(source_identities=[], biological_units=[],history_known=True)
        current_n = sorted({s['biological_unit_id'] for s in exact}) or model['exposure']['biological_units']
        replay = sorted(s['id'] for s in exact if s['native_identity'] in inherited['source_identities'])
        check_history = []
        if run:
            folder = Path(run['path'])
            from .analysis_contracts import verify_sealed
            from .learning_workflow import CHECK
            for path in sorted((folder / 'check-plan-history').glob('*.json')) + [folder / 'check-plan.json']:
                if not path.is_file():
                    continue
                plan = read_json(path)
                if plan.get('schema') == CHECK:
                    verify_sealed(plan, CHECK)
                if plan.get('run_id') not in (None, model['run_id']) or plan.get('experiment_id') != value['experiment_id']:
                    continue
                check_history.append(dict(generation=plan.get('generation_id'),
                    source_ids=sorted(s['id'] for s in plan.get('sources', []) if s['target'] == model['target'])))
        rows.append(dict(id=model['id'], weights=model['weights'], card=model['card'], target=model['target'],
            route=model['route'], parent=model.get('parent_model_id'), selection_parents=model.get('selection_model_ids', []),
            parent_weights={p: value['models'][p]['weights']['sha256'] for p in parents},
            base_sha256=card.get('base_root_sha256', card.get('base_sha256', card.get('base_model_sha256',card.get('base_checkpoint_sha256')))),
            declared_TRAIN=sorted(ids), TRAIN=sorted(s['id'] for s in exact),
            exposure=sorted(model['exposure']['source_identities']),
            inference_sha256=model['profile_sha256'], training_recipe=card.get('recipe_sha256'),
            initialization_sha256=card.get('initialization_sha256'), mode=card.get('mode'),
            runtime=model.get('runtime'), check_generations=check_history,
            epochs=card.get('epochs'), updates=card.get('updates'), model_schema=card.get('schema'),
            gradient_n=current_n, inherited_n=inherited['biological_units'],
            trained_n=model['trained_biological_units'], replay_TRAIN=replay,
            CHECK_algorithm_selection=card.get('CHECK_used_for_selection',card.get('CHECK_used')),
            CHECK_human_use='UNKNOWN', exact_TRAIN_revisions=complete,
            children=sorted(mid for mid, child in value['models'].items()
                if model['id'] == child.get('parent_model_id') or model['id'] in child.get('selection_model_ids', [])),
            history_known=model['exposure']['history_known']))
    source_ids = sorted({s for row in rows for s in row['TRAIN']})
    # D04 stores TRAIN/selection identities even when it carries a legacy card.
    known = all(row['history_known'] and row['exact_TRAIN_revisions'] and row['TRAIN'] and set(row['exposure']) <= {
        sources[s]['native_identity'] for s in row['TRAIN']} for row in rows)
    return dict(model_id=model_id, ancestry=rows, TRAIN=source_ids,
                history_state='KNOWN' if known else 'ANCESTRY_UNKNOWN')


def independent(value, history, checks, *, training=()):
    pool = value['sources']
    exposed = [pool[sid] for sid in history['TRAIN']] + list(training)
    linked = _linked_sources(value, exposed)
    active = set()
    rows = []
    for source in checks:
        state = 'ELIGIBLE'
        conflict = sorted({s['id'] for s in linked if _same_region(value, s, source)})
        repeats = any(_same_region(value, s, source) for s in _linked_sources(value, [pool[sid] for sid in active]))
        if conflict:
            state = 'TRAIN_OVERLAP'
        elif repeats:
            state = 'REPEAT_CHECK_REGION'
        elif history['history_state'] != 'KNOWN':
            state = 'ANCESTRY_UNKNOWN'
        elif source['environment'] == 'REAL' and (not _physical(source) or any(not _physical(s) for s in exposed)):
            state = 'ACQUISITION_UNKNOWN'
        elif not source.get('reference_ready'):
            state = 'WAIT_GT'
        if state == 'ELIGIBLE':
            active.add(source['id'])
        rows.append(dict(source_id=source['id'], project_id=source['project_id'], scene_id=source['scene_id'],
                         target=source['target'], state=state, TRAIN_overlap=conflict))
    return rows


def check_preview(root, value, model_id, revision_id):
    from .learning_collections import current_sources

    history = describe(root, value, model_id)
    model = value['models'][model_id]
    checks = current_sources(root, value, revision_id, role='CHECK', target=model['target'])
    require(all(s['environment'] == model['data_environment'] for s in checks),
            'LEARNING_CHECK_SCOPE', 'Набор CHECK из другой среды.')
    return independent(value, history, checks)


def training_selection(root, value, train_id, *, check_id=None, preferred=None, targets=None, initializations=None):
    from .learning_collections import current_sources

    preferred = preferred or {}
    all_train = current_sources(root, value, train_id, role='TRAIN')
    targets = {s['target'] for s in all_train} if targets is None else set(targets)
    train = [s for s in all_train if s['target'] in targets]
    require(train and set(preferred) <= targets and all(value['models'].get(mid, {}).get('target') == target
            for target, mid in preferred.items()), 'LEARNING_COLLECTION_SCOPE', 'TRAIN должен содержать канал каждого родителя.')
    checks = current_sources(root, value, check_id, role='CHECK') if check_id else []
    require(all(s['environment'] == train[0]['environment'] for s in checks),
            'LEARNING_CHECK_SCOPE', 'Наборы TRAIN и CHECK должны быть из одной среды.')
    check_rows = []
    for target in sorted(targets):
        choices = (initializations or {}).get(target, [preferred.get(target)])
        histories = [describe(root, value, mid) for mid in choices if mid]
        history = dict(TRAIN=sorted({sid for parent in histories for sid in parent['TRAIN']}),
                       history_state='KNOWN' if all(p['history_state'] == 'KNOWN' for p in histories) else 'ANCESTRY_UNKNOWN')
        check_rows.extend(independent(value, history, [s for s in checks if s['target'] == target], training=train))
    return dict(TRAIN=sorted(s['id'] for s in train), CHECK=sorted(r['source_id'] for r in check_rows if r['state'] == 'ELIGIBLE'),
                check_rows=check_rows, expected_revision=value['revision'])
