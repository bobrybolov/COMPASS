"""L01: declared, current and historical TRAIN/CHECK seats, without inference.

A role-specific resolver never reads payloads of the opposite role.  Readiness
from registry metadata is distinguished from verified file closure.  Frozen
snapshots are observations, not new authorizations to train on stale inputs.
"""
from collections import defaultdict
from pathlib import Path
import sqlite3

from . import experiment_manager as E
from .analysis_contracts import sealed, verify_sealed
from .core import TARGETS, RouteError, atomic_json
from .remote_contracts import RemoteError, digest, read_json, require

SCHEMA = 'compass.learning-roster/1'
SAMPLE = 'compass.catalog-sample-binding/1'
ROLES = ('TRAIN', 'CHECK')
RECORDS = ('sample', 'scene', 'window', 'annotation_task', 'prepared',
           'owner_data_bundle', 'check_data_bundle')
ERRORS = (OSError, sqlite3.Error, ValueError, KeyError, TypeError, RemoteError, RouteError)


def _role(value):
    return {'TRAIN': 'TRAIN', 'TRAIN_DEVELOPMENT': 'TRAIN',
            'CHECK': 'CHECK', 'CHECK_DEVELOPMENT': 'CHECK'}.get(value)


def _observations(value, projects):
    # SAME_ACQUISITION is an alias of a seat, not a new n. Distinct
    # observations retain their own scope and share the canonical n.
    scopes = set(projects)
    scopes.update(a for a, row in (value.get('_identities') or {}).get('aliases', {}).items()
                  if row['relationship'] == 'DIFFERENT_OBSERVATION'
                  and row['canonical_project_id'] in projects)
    return sorted(scopes)


def _sample_from_proof(root, value, scope, rows):
    """Recover an addressed, previously captured sample without scanning arrays.

    Older supplements lack the direct binding pointer. They remain readable
    as history, but their registered rows alone do not prove a complete roster.
    """
    if root is None:
        return None
    from .learning_catalog_contracts import read_evidence_header
    candidates = {}
    old_bindings = None
    for source in rows:
        provenance = source.get('provenance') or {}
        sha = provenance.get('project_sample_sha256')
        if not sha or not source.get('catalog_evidence'):
            continue
        try:
            proof = read_evidence_header(root, source)
            ref = proof['verified_facts'].get('sample_binding')
            if ref is None:
                # Older D03 has a sealed sample sidecar but no explicit
                # pointer in facts. Only a JSON under catalogue/evidence
                # and the exact addressed file in this closure can supply it.
                if old_bindings is None:
                    old_bindings = {}
                    for path in sorted((Path(root)/'catalog/evidence').glob('*.json')):
                        try:
                            if path.is_symlink() or path.stat().st_size > 2*1024**2:
                                continue
                            doc = read_json(path)
                            if doc.get('schema') == SAMPLE:
                                verify_sealed(doc, SAMPLE)
                                from .core import file_hash
                                old_bindings[(doc['project_id'], digest(doc['sample']))] = file_hash(path)
                        except ERRORS:
                            continue
                h = old_bindings.get((provenance.get('project_sample_project_id'), sha))
                ref = next((r for r in proof['files'] if r['sha256'] == h), None)
            if not ref or ref not in proof['files']:
                continue
            sample = verify_sealed(read_json(E.checked(root, ref)), SAMPLE)
            owner = sample['project_id']
            require(E.scene_scope(value, owner) == scope and
                    owner == provenance.get('project_sample_project_id') and
                    digest(sample['sample']) == sha and sample['sample'].get('frozen') and not sample['sample'].get('stale'),
                    'CATALOG_SAMPLE_CHANGED', 'Замороженная выборка другого источника.')
            candidates[sha] = (sample['sample'], owner, ref)
        except ERRORS:
            continue
    # Several frozen sample revisions without a current authority cannot be
    # ordered by hash, file mtime, or the readiness of individual channels.
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def _project_records(value, scope):
    try:
        snap, _ = E.project_snapshot(value['projects'][scope]['directory'],
                                     record_kinds=RECORDS)
        require(E.scene_scope(value, snap['project_id']) == scope,
                'EXPERIMENT_WRONG_PROJECT', 'Открыта база другого проекта.')
        records = {(r['kind'], r['id']): r['value'] for r in snap['records']}
        return records, snap['project_id'], snap['source_revision'], None
    except ERRORS as error:
        exists = (Path(value['projects'][scope]['directory'])/'project.sqlite3').is_file()
        return {}, scope, None, (getattr(error, 'code', 'PROJECT_METADATA_CONFLICT') if exists
                                 else 'PROJECT_METADATA_UNAVAILABLE')


def capture_project_metadata(value, project_ids, *, captured=None):
    # Reuse only snapshots captured during this same operation. An ancestor
    # or an application-only project may be absent from the TRAIN roster.
    known=captured if captured is not None else {}
    return {scope: known[scope] if scope in known else _project_records(value, scope)
            for scope in _observations(value, {E.canonical(value, p) for p in project_ids})}


def _declaration(value, owner, sample, role):
    selected = sample.get('selected', [])
    require(isinstance(selected, list), 'CATALOG_ROSTER', 'Неверная объявленная выборка.')
    # Sample metadata can carry both roles. Only the requested role is
    # resolved; the opposite role's IDs are consulted for conflict detection.
    by_seat = defaultdict(list)
    for row in selected:
        kind = _role(row.get('role'))
        if kind:
            seat = E.scene_key(value, owner, row['scene_key'])
            by_seat[seat].append(kind)
    return {key: kinds for key, kinds in by_seat.items() if role in kinds}


def declared_stacks(value, project_id, role):
    """Compatibility projection for the existing CHECK planner (metadata only)."""
    require(role in ROLES, 'CATALOG_ROLE', 'Выберите TRAIN или CHECK.')
    scope = E.scene_scope(value, project_id)
    records, owner, _, error = _project_records(value, scope)
    sample = records.get(('sample', 'current')) or {}
    if error and error!='PROJECT_METADATA_UNAVAILABLE':
        require(False,error,'Открыта база другого проекта.' if error=='EXPERIMENT_WRONG_PROJECT' else 'Недоступна корректная база проекта')
    if error or not sample.get('frozen') or sample.get('stale'):
        return []
    return sorted(scene for obs, scene in _declaration(value, owner, sample, role)
                  if obs == scope)


def _scientific_binding(source):
    # A duplicate import of the same immutable scientific content through an
    # alias is harmless. Different W/GT/geometry at the same registry revision
    # is ambiguous and must not be resolved by lexicographic SHA order.
    return digest({k: source.get(k) for k in ('native_identity', 'data', 'geometry',
                    'acquisition', 'provenance', 'reference_ready', 'positive_reference')})


def _latest(rows):
    if not rows:
        return None, False
    revision = max(r.get('registered_revision', 0) for r in rows)
    candidates = [r for r in rows if r.get('registered_revision', 0) == revision]
    return min(candidates, key=lambda r: r['id']), len({_scientific_binding(r) for r in candidates}) > 1


def _source_issues(root, value, source, records, sample, scope, owner, verify):
    from .learning_collections import _metadata_problems
    from .learning_catalog_contracts import read_evidence, read_evidence_header
    problems = _metadata_problems(value, source, records, current_sample=sample,
                                  record_scope=scope, record_owner=owner)
    proof = None
    if source['environment'] == 'REAL':
        acquisition = source.get('acquisition') or {}
        if not acquisition.get('source_sha256') or not acquisition.get('selectors'):
            problems.append('ACQUISITION_UNKNOWN')
        # Current native metadata is independently checked, without CZI IO.
        # Records from SAME_ACQUISITION aliases may identify scenes by the old
        # ID, so resolve their canonical address before looking up the record.
        scene = next((r for (kind, sid), r in records.items()
                      if kind == 'scene' and E.scene_key(value, owner, sid) ==
                         E.scene_key(value, source['project_id'], source['scene_id'])), {})
        if scene and acquisition:
            if (scene.get('source_sha256') and scene['source_sha256'] != acquisition.get('source_sha256')) or any(
                    acquisition.get('selectors', {}).get(k) != v for k, v in scene.get('selectors', {}).items()):
                problems.append('CATALOG_ACQUISITION_CONFLICT')
        if records and source.get('provenance', {}).get('annotation_task_id'):
            task = records.get(('annotation_task', source['provenance']['annotation_task_id']))
            if task and _role(task.get('role')) not in (None, source['role']):
                problems.append('REFERENCE_ROLE_CHANGED')
            if task and task.get('target') not in (None, source['target']):
                problems.append('CATALOG_TARGET_ROLE')
    if root is not None:
        try:
            if verify:
                from .learning_data import fresh
                E.checked(root, source['data'])
                proof = read_evidence(root, source)
                fresh(source)
                # Detect changed stored GT on closed D03 inputs as well.
                # Only the current role's annotation can be decoded.
                task_id = source.get('provenance', {}).get('annotation_task_id')
                task = records.get(('annotation_task', task_id))
                if task and source['reference_ready']:
                    from .learning_data import draft_state, arrays
                    from .annotation import decode_array
                    from numpy import array_equal
                    directory = value['projects'][scope]['directory']
                    state = draft_state(directory, task_id)
                    if state is not None:
                        _, gt, support = arrays(root, source)
                        if (not array_equal(decode_array(state['labels']), gt)
                                or not array_equal(decode_array(state['support']), support)):
                            problems.append('REFERENCE_GT_CHANGED')
                        original = (proof or {}).get('verified_facts', {}).get('original_reviewed')
                        review = decode_array(state['review'])
                        if original is not None and review.reshape(-1).tolist() != original and not review.all():
                            problems.append('REFERENCE_GT_CHANGED')
                        elif original is None and not review.all() and source['environment'] == 'REAL':
                            problems.append('WAIT_GT_REVIEW')
            else:
                # Existence/size of the addressed payload is a metadata check;
                # no E.checked or array load of it on the fast path.
                from .remote_contracts import relative
                path = Path(root) / relative(source['data']['file'])
                if (not path.is_file() or path.is_symlink() or
                        not path.resolve().is_relative_to(Path(root).resolve()) or
                        path.stat().st_size != source['data']['bytes']):
                    problems.append('SOURCE_DATA_UNAVAILABLE')
                proof = read_evidence_header(root, source)
        except ERRORS as error:
            problems.append(getattr(error, 'code', 'SOURCE_DATA_UNAVAILABLE'))
    if proof and proof['verified_facts'].get('complete_core') is not True:
        problems.append('WAIT_GT')
    return list(dict.fromkeys(problems))


def resolve(root, value, role, *, project_ids=None, targets=TARGETS, verify=False, project_snapshots=None):
    """Resolve a role from a pinned manager view and coherent sample metadata.

    All active biological members are represented, including unknown rosters.
    Row states and declared counts never silently drop a missing channel.
    Registered but undeclared history is retained with an explicit reason.
    """
    require(role in ROLES and targets and len(set(targets)) == len(targets)
            and set(targets) <= set(TARGETS), 'CATALOG_ROLE', 'Выберите роль и уникальные каналы.')
    require(not verify or root is not None, 'CATALOG_PROJECT', 'Укажите каталог проверки файлов.')
    targets = [t for t in TARGETS if t in targets]
    requested = list(value['projects'] if project_ids is None else project_ids)
    require(all(p in value['projects'] for p in requested), 'CATALOG_PROJECT', 'Чужой проект.')
    projects = sorted({E.canonical(value, p) for p in requested})
    require(len({value['projects'][p]['biological_unit_id'] for p in projects}) == len(projects),
            'EXPERIMENT_DUPLICATE_N', 'Повторный биологический образец.')
    if project_ids is None:
        projects = [p for p in projects if not value['projects'][p]['archived']]
    scopes = _observations(value, projects)
    selected = defaultdict(list)
    role_sources = []
    scene_candidates = defaultdict(set)
    for source in value['sources'].values():
        if source['role'] == role:
            scope, scene = E.scene_key(value, source['project_id'], source['scene_id'])
            if scope in scopes:
                scene_candidates[scope].add(scene)
                role_sources.append(source)
                if source['target'] in targets:
                    selected[scope, scene, source['target']].append(source)
    rows, declarations = [], []
    for scope in scopes:
        pid = E.canonical(value, scope)
        project = value['projects'][pid]
        records, owner, revision, metadata_error = (
            project_snapshots[scope] if project_snapshots is not None
            else _project_records(value, scope))
        sample = records.get(('sample', 'current'))
        basis = 'REGISTERED_HISTORY'
        archived_ref = None
        if sample is not None:
            basis = 'CURRENT_SAMPLE' if sample.get('frozen') and not sample.get('stale') else 'STALE_SAMPLE'
        elif metadata_error == 'PROJECT_METADATA_UNAVAILABLE':
            frozen = _sample_from_proof(root, value, scope,
                          [s for s in role_sources if E.scene_scope(value, s['project_id']) == scope])
            if frozen:
                sample, owner, archived_ref = frozen
                basis = 'FROZEN_SAMPLE'
        if metadata_error and metadata_error != 'PROJECT_METADATA_UNAVAILABLE':
            basis = 'STALE_SAMPLE'
        elif sample is None and project['environment'] == 'SYNTHETIC':
            basis = 'SYNTHETIC'
        scope_candidates = scene_candidates[scope]
        declared = {}
        declaration_error = None
        if sample is not None:
            try:
                declared = _declaration(value, owner, sample, role)
            except ERRORS as error:
                declaration_error = getattr(error, 'code', 'CATALOG_ROSTER')
                basis = 'STALE_SAMPLE'
        elif basis == 'SYNTHETIC':
            # Explicit synthetic fixture roster is the registered synthetic
            # acquisitions, not two/four fabricated missing scene names.
            declared = {(scope, scene): [role] for scene in scope_candidates}
        declared_scenes = {scene for obs, scene in declared if obs == scope}
        complete = basis in ('CURRENT_SAMPLE', 'FROZEN_SAMPLE', 'SYNTHETIC') and not declaration_error and bool(declared_scenes)
        declarations.append(dict(project_id=pid, observation_id=scope, biological_unit_id=project['biological_unit_id'],
            basis=basis, declaration_complete=complete, sample_sha256=digest(sample) if sample is not None else None,
            project_revision=revision, sample_binding=archived_ref, metadata_error=metadata_error,
            declaration_error=declaration_error, expected_stacks=len(declared_scenes) if complete else None,
            declared_scenes=sorted(declared_scenes), archived=project['archived']))
        for scene in sorted(declared_scenes | scope_candidates):
            is_declared = scene in declared_scenes
            for target in targets:
                source, ambiguous = _latest(selected.get((scope, scene, target), []))
                reasons = []
                if basis == 'STALE_SAMPLE':
                    reasons.append('WAIT_SAMPLE')
                    if metadata_error and metadata_error != 'PROJECT_METADATA_UNAVAILABLE':
                        reasons.append(metadata_error)
                elif complete and not is_declared:
                    reasons.append('OUTSIDE_DECLARED_ROSTER')
                if ambiguous or len(declared.get((scope, scene), [])) > 1:
                    reasons.append('CATALOG_ROSTER_CONFLICT')
                if source:
                    reasons += _source_issues(root, value, source, records, sample, scope, owner, verify)
                else:
                    task = next((r for (kind, sid), r in records.items() if kind == 'annotation_task'
                                 and _role(r.get('role')) in (role, None) and r.get('target') == target
                                 and r.get('scene_key') == scene), {})
                    reasons.append('WAIT_SOURCE_REGISTRATION' if task.get('owner_snapshot') else 'WAIT_GT')
                state = ('VALID_EMPTY' if not source['positive_reference'] else 'READY') if source and not reasons else None
                scene_label = records.get(('scene', scene), {}).get('name') or scene
                rows.append(dict(project_id=pid, observation_id=scope, biological_unit_id=project['biological_unit_id'],
                    role=role, scene_id=scene, label=scene_label, target=target, declared=is_declared, basis=basis,
                    source_id=source['id'] if source else None, native_identity=source['native_identity'] if source else None,
                    data_sha256=source['data']['sha256'] if source else None,
                    W_sha256=source.get('provenance', {}).get('W_sha256') if source else None,
                    GT_sha256=source.get('provenance', {}).get('GT_sha256') if source else None,
                    reference_z=source['geometry']['source_z'] if source else None,
                    volume_IDs_confirmed=bool(source and source.get('provenance', {}).get('volume_IDs_confirmed')),
                    reference_state=state, reasons=list(dict.fromkeys(reasons)), closure='VERIFIED' if verify and state else 'NOT_VERIFIED'))
    # Physical links across channel/role/revision: role conflict is based on
    # the acquired field, even if the other role uses another channel.
    from .learning_collections import _linked_sources, _same_region
    pool = value['sources']
    opposite = [s for s in pool.values() if s['role'] in ROLES and s['role'] != role]
    seen = []
    for row in rows:
        if not row['source_id']:
            continue
        source = pool[row['source_id']]
        family = _linked_sources(value, [source])
        if any(_same_region(value, a, b) for a in family for b in opposite):
            row['reasons'].append('TRAIN_CHECK_OVERLAP')
        for previous, other in seen:
            if (row['declared'] and previous['declared'] and row['target'] == previous['target']
                    and any(_same_region(value, a, b) for a in family for b in other)):
                row['reasons'].append('DUPLICATE_ACQUISITION')
                previous['reasons'].append('DUPLICATE_ACQUISITION')
        seen.append((row, family))
    for row in rows:
        row['reasons'] = list(dict.fromkeys(row['reasons']))
        if row['reasons']:
            row.update(reference_state=None, closure='NOT_VERIFIED')
    candidate = sorted(r['source_id'] for r in rows if r['declared'] and not r['reasons'] and r['source_id'])
    available = sorted(r['source_id'] for r in rows if not r['reasons'] and r['source_id'])
    complete = bool(declarations) and all(d['declaration_complete'] for d in declarations)
    expected = sum(d['expected_stacks'] for d in declarations) * len(targets) if complete else None
    return sealed(dict(schema=SCHEMA, experiment_id=value['experiment_id'], manager_revision=value['revision'],
        manager_commit=value.get('_composite_commit'), role=role, project_ids=projects, targets=targets,
        declarations=declarations, rows=rows, expected_units=expected, declaration_complete=complete,
        candidate_source_ids=candidate, available_source_ids=available,
        verified_source_ids=candidate if verify else [],
        complete_metadata=complete and len(candidate) == expected,
        complete_verified=verify and complete and len(candidate) == expected,
        verification='ROLE_CLOSURE' if verify else 'METADATA_ONLY', scientific_qualification=False))


def read_snapshot(path):
    return verify_sealed(read_json(path), SCHEMA)


def save_snapshot(root, roster):
    roster = verify_sealed(roster, SCHEMA)
    root = Path(root)
    require(not (root/'PORTABLE.json').exists() and E.read(root)['experiment_id'] == roster['experiment_id'],
            'CATALOG_PROJECT', 'Чужой или только читаемый эксперимент.')
    path = root/'catalog/rosters'/(roster['id']+'.json')
    if path.exists():
        require(read_json(path) == roster, 'CATALOG_EVIDENCE_CONFLICT', 'Конфликт снимка состава.')
    else:
        atomic_json(path, roster)
    return path
