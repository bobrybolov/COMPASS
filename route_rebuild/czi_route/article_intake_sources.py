"""Bind the article roster to the selected, sealed numerical Dataset projections."""
from contextlib import ExitStack

from . import experiment_analysis_binding as B, experiment_comparison as E
from .analysis_contracts import identity, verify_sealed
from .article_intake_io import JSON_LIMIT, archive, check, document, loads, member
from .experiment_read_process import local_hint


def selection(root, state, preview, selected):
    check(not preview['missing'] and preview['projects'], 'selected projects / roster')
    refs = {}
    for p in preview['projects']:
        b = p['binding']
        check(b and p['fields'] == b['scenes'] and p['complete'] == p['fields'], p['animal'])
        pid = b['project_id']
        ref = next((r for r in state['bindings'].get(pid, [])
                    if r['id'] == selected.get(pid) and r['numeric_id'] == p['snapshot']), None)
        check(ref, 'selected numerical revision · ' + p['animal'])
        if pid != ref['source_project_id']:
            alias = state['aliases'].get(ref['source_project_id'])
            check(alias and alias['id'] == ref['alias_id'], 'project alias')
            proof = E.load(root, alias, B.ALIAS)
            check((proof['registered_project_id'], proof['source_project_id'], proof['numeric_id']) ==
                  (pid, ref['source_project_id'], ref['numeric_id']), 'project alias / snapshot')
        refs[p['animal']] = dict(ref, project_id=pid)
    check(set(selected) == {r['project_id'] for r in refs.values()}, 'selected UUIDs')
    return refs


def locate(incoming, ref):
    numeric = ref['numeric_id']
    for name in ('datasets/' + numeric, 'datasets/' + numeric + '.zip'):
        path = member(incoming, name)
        if path.exists():
            return path
    for name in ('snapshot.json','snapshot/snapshot.json'):
        manifest = member(incoming,name)
        if manifest.is_file() and document(manifest).get('id') == numeric:
            return manifest.parent
    package = member(incoming,'compass-numerical-tables.zip')
    if package.is_file():
        with archive(package) as z:
            info = z.getinfo('snapshot.json')
            check(info.file_size <= JSON_LIMIT, 'snapshot.json')
            if loads(z.read(info)).get('id') == numeric:
                return package
    locator = (ref.get('sources') or {}).get('dataset')
    if locator:
        path = local_hint(locator)
        if path.exists():
            return path
    return None


def project_rows(incoming, ref, store, *, include_tables=False):
    numeric = ref['numeric_id']
    path = locate(incoming, ref)
    check(path is not None, 'MODEL_PROVENANCE · ' + numeric)
    dest = 'datasets/' + numeric + '/'
    with ExitStack() as stack:
        if path.is_dir():
            if not member(path, 'snapshot.json').exists():
                path = member(path, 'snapshot')
            def read_member(name, limit):
                p = member(path, name)
                check(p.is_file() and p.stat().st_size <= limit, name)
                return p.read_bytes()
        else:
            z = stack.enter_context(archive(path))
            def read_member(name, limit):
                info = z.getinfo(name)
                check(info.file_size <= limit, name)
                return z.read(info)
        import hashlib
        from io import BytesIO
        def capture(name, expected=None):
            data = read_member(name, JSON_LIMIT)
            sha = expected or hashlib.sha256(data).hexdigest()
            store.put(dest + name, BytesIO(data), len(data), sha)
            return data
        commit = verify_sealed(loads(capture('commit.json')), 'compass.analysis-commit/1')
        check(commit['kind'] == 'DATASET_NUMERIC', 'Dataset commit')
        snap = verify_sealed(loads(capture('snapshot.json', commit['files']['snapshot.json'])),
                             'compass.dataset-analysis-snapshot/1')
        check(snap['id'] == numeric and snap['project_id'] == ref['source_project_id']
              and snap['generation_id'] == ref['generation'] and snap['cohort_id'] == ref['cohort_id']
              and commit['binding']['snapshot_id'] == snap['snapshot_id'], 'Dataset revision')
        subjects = set()
        if include_tables:
            for table_name, desc in snap['tables'].items():
                if table_name == 'MODEL_PROVENANCE':
                    continue
                count = 0
                for shard in desc['shards']:
                    name = 'tables/' + shard['file']
                    check(commit['files'][name] == shard['sha256'], name)
                    data = capture(name, shard['sha256'])
                    lines = data.splitlines()
                    check(len(data) == shard['bytes'] and len(lines) == shard['rows'], name)
                    for line in lines:
                        record = loads(line)
                        check(isinstance(record, dict), name)
                        if table_name in ('OBJECTS','SUPPORTS') and record.get('unit_key'):
                            subjects.add(record['unit_key'])
                    count += len(lines)
                check(count == desc['rows'], table_name)
        table = snap['tables']['MODEL_PROVENANCE']
        count = 0
        for shard in table['shards']:
            name = 'tables/' + shard['file']
            check(commit['files'][name] == shard['sha256'], name)
            data = capture(name, shard['sha256'])
            lines = data.splitlines()
            check(len(data) == shard['bytes'] and len(lines) == shard['rows'], name)
            for line in lines:
                row = loads(line)
                check(row['project_id'] == snap['project_id'] and row['generation_id'] == ref['generation'],
                      'MODEL_PROVENANCE project / generation')
                yield row, snap['source_plan_id'], row['unit_key'] in subjects
            count += len(lines)
        check(count == table['rows'], 'MODEL_PROVENANCE rows')


def artifact(ref):
    return {k: ref[k] for k in ('sha256', 'bytes')} if ref else None


def unit(row, p, ref):
    n = p['native']
    address = dict(scene=p['scene_id'], target=p['target'], source_sha=n['file']['sha256'],
                   selector=n['scene']['selectors'], grid=p['grid'], capture=n['scene'], unit=p['unit_key'],
                   label=artifact(p['labels']), support=artifact(p['support']),
                   authority=p['observed_support_authority'], registration=n['registration'],
                   native_pitch=n['spacing_zyx_um'], uncertainty=n['coordinate_error_xyz_um'],
                   method=p['method'], model=p['model_sha256'], mode=p['mode'])
    for key, expected in address.items():
        actual = artifact(row[key]) if key in ('label', 'support') else row[key]
        check(actual == expected, f"{row['animal']} / {row['scene']} / {row['target']} / {key}")
    support = artifact(p['support'])
    domain = identity(dict(grid=p['grid'], support=support, authority=p['observed_support_authority'],
                           source=row['source_sha'], selector=row['selector']))
    return dict(animal=row['animal'], project_id=ref['project_id'], snapshot=ref['numeric_id'], **address,
                domain=domain, raw_bytes=n['file']['bytes'], W=p.get('prepared_input_sha256'),
                normalization=p.get('inference_profile_sha256'), recipe=p.get('preparation_sha256'),
                **({'preparation_policy':p['preparation_policy_sha256']} if p.get('preparation_policy_sha256') else {}),
                profile=p.get('profile_sha256'), runtime=identity(p['runtime']) if p.get('runtime') else None)


def stage_keys(u, *, xy=None, volume=None, gt=None, metric=None):
    def stamp(*parts):
        return identity(list(parts)) if all(x is not None and x != '' for x in parts) else None
    return dict(inference=stamp(u['source_sha'], u['W'], u['grid'], u['capture'], u['normalization'],
                                u['model'], u['runtime']),
                assembly=stamp(xy, u['method'], u['profile'], u['domain']),
                evaluation=stamp(volume, gt, metric))


def reuse(previous, current, *, table=False, mask=False, xy=False, inputs=False):
    """Only byte-backed, lineage-matching results can skip a dependent stage."""
    def same(stage):
        return bool(current.get(stage)) and current[stage] == previous.get(stage)
    if same('inference'):
        if same('assembly'):
            if same('evaluation') and table:
                return 'REUSE_TABLE'
            if mask:
                return 'REMEASURE_MASK'
        if xy:
            return 'REASSEMBLE_XY'
    if inputs and current.get('inference'):
        return 'INFER'
    return 'WAIT_INPUT'
