"""Register immutable, offline article evidence in the experiment comparison history."""
from collections import Counter, defaultdict
from pathlib import Path

from . import experiment_comparison as E
from .analysis_contracts import require, sealed, verify_sealed
from .article_inventory import read_catalog, _identifier
from .article_intake_io import Store, check, document, member, disk_plan, RESERVE
from .article_intake_sources import locate, project_rows, selection, unit, stage_keys, reuse
from .ui_text import ui
from .experiment_portable import safe
from .article_intake_tables import quantitative, old_pair, LEGACY
from .article_intake_evidence import field_records, extra_fields
from .article_intake_check import intake as check_intake
from .article_intake_artifacts import attachments, ROLES
from .core import TARGETS, atomic_json, file_hash, identity

SCHEMA = 'compass.article-supplement/1'
FOLDER = 'article-supplements'
RC3 = 'dc9c07cb446830cfbae3c4a66dcbbfdc2afd9a7330fee30cdb3e05a6ac340ef8'


def staging(root):
    return member(E.root_path(root), 'article-staging')


def status(root):
    path = member(staging(root), 'progress.json')
    return document(path) if path.is_file() else {}


def open_result(root, ref, *, files=True, boundary=lambda:None, comparison=None):
    check(ref['file'] == FOLDER+'/'+ref['id']+'.json', 'article supplement reference')
    value = E.load(root, ref, SCHEMA)
    if comparison is None:
        _, comparison = E.inspection_context(root)
    check(value['experiment_id'] == comparison['experiment_id'] and
          comparison.get('article_supplements',{}).get(ref['id']) == ref,'article experiment / revision')
    for project in value['projects'].values():
        rows = comparison['bindings'].get(project['project_id'],[])
        check(any(all(r.get(k) == project[k] for k in ('id','numeric_id','source_project_id','alias_id'))
                  for r in rows), 'article project / numerical revision')
    if files:
        seen = set()
        for name, r in value['files'].items():
            boundary()
            check(safe(name) not in seen and _identifier(r['sha256']) and
                  r['file'] == 'objects/'+r['sha256'], name)
            seen.add(safe(name))
            path = member(root, r['file'])
            check(path.is_file() and path.stat().st_size == r['bytes'] and file_hash(path) == r['sha256'], name)
    return value


def received_transport(incoming, store, project_ids, roster_sha, fields):
    """Consume the existing receiver's local manifest; never dispatch or resume a server job."""
    name = 'export-receipt.json'
    if not member(incoming, name).exists():
        return None
    from .remote_receive import SCHEMA as RECEIVE
    from .operation_return import checked
    store.add(incoming, name)
    pointer = document(store.path(name))
    check(pointer.get('schema') == RECEIVE, name)
    file = pointer['file']
    store.add(incoming, file, pointer['sha256'])
    receipt = document(store.path(file))
    check(receipt.get('schema') == RECEIVE and pointer['state'] == receipt['state']
          and receipt['state'] in ('RECEIVED','PARTIAL','PAUSED'), 'receive manifest')
    binding = receipt['binding']
    check(binding['schema'] == RECEIVE and binding['batch_id'] == receipt['batch_id']
          and binding['project_id'] in project_ids and binding['source_hash'] == binding['batch_source_hash']
          and _identifier(binding['source_hash']) and _identifier(binding['input_snapshot_sha256'])
          and binding['workspace_id'] and binding['server_id'], 'receive project / batch / source')
    private = incoming/'.compass-receive'
    check(not private.is_symlink(),'receiver folder')
    if (private/'batch.json').exists():
        check(document(member(private,'batch.json')) == binding, 'receiver batch changed')
    accepted_hashes = {roster_sha}
    table_receipt = member(incoming,'article-tables/receipt.json')
    if table_receipt.is_file():
        accepted_hashes.add(file_hash(table_receipt))
    addresses = {(s,t,u['label']['sha256']) for (_,s),part in fields.items() for t,u in part.items()}
    anchored = False
    units = receipt['units']
    check(len({u['key'] for u in units}) == len(units) <= receipt['expected_units'] and
          sum(u['received'] is True for u in units) == receipt['received_units'], 'receive roster')
    locations = {}
    pending = []
    for u in units:
        if u['received']:
            check(u['requested'] and u['server_state'] == 'DONE','incomplete received unit')
        for a in u['requested']:
            name = a['export_path']
            sha = a['sha256']
            check(locations.setdefault(safe(name),(name,sha)) == (name,sha),'conflicting result path')
            p = member(incoming, name)
            if u['received'] or p.exists():
                checked(incoming, a)
                anchored |= sha in accepted_hashes or (u.get('scene_id'),u.get('target'),sha) in addresses
            else:
                pending.append(a['size_bytes'])
    check(anchored, 'receive result / selected roster')
    workers = receipt['transfer'].get('workers',1)
    check(type(workers) is int and 0 < workers <= 64,'receiver workers')
    incoming_parts = incoming/'.compass-receive'
    parts = 0
    if incoming_parts.exists():
        check(not incoming_parts.is_symlink(), 'receiver folder')
        for p in incoming_parts.rglob('*.part'):
            check(not p.is_symlink() and p.is_file(), 'receiver part')
            parts += p.stat().st_size
    return dict(receipt=pointer['sha256'], state=receipt['state'], batch=receipt['batch_id'],binding=binding,
                received=receipt['received_units'], expected=receipt['expected_units'],
                worker_bytes=sorted(pending,reverse=True)[:workers], incoming_bytes=parts)


def register(root, catalog, incoming, preview, selected, *, expected, boundary=lambda:None,
             progress=lambda done,total,field:None):
    from .experiment_full_run import owner
    root, incoming, catalog = Path(root), Path(incoming), Path(catalog)
    check(incoming.is_dir() and not incoming.is_symlink() and catalog.is_file() and not catalog.is_symlink(),
          'return / roster')
    require(not (root/'PORTABLE.json').exists(), 'EXPERIMENT_READ_ONLY_REPLICA',
            'Новые редакции не записываются в переносимый снимок.')
    base, state = E.inspection_context(root)
    check(tuple(expected) == E.revisions(base,state), 'experiment revision')
    refs = selection(root, state, preview, selected)
    bindings = [p['binding'] for p in preview['projects']]
    job = identity(dict(roster=preview['sha256'], selected=selected))
    folder = staging(root)
    folder.mkdir(parents=True, exist_ok=True)
    with owner(folder):
        checkpoint = dict(job=job, stage='VERIFY', last_field=None, completed=0, total=preview['fields'])
        def save(stage, field=None, done=None):
            checkpoint['stage'] = stage
            if field is not None:
                checkpoint['last_field'] = list(field)
                if stage == 'MODEL_PROVENANCE':
                    checkpoint['completed'] = done
                else:
                    checkpoint['verified_field_files'] = done
            atomic_json(folder/'progress.json', checkpoint)
            progress(checkpoint['completed'], checkpoint['total'], ' / '.join(field) if field else stage)
        previous = status(root)
        if previous.get('job') == job:
            for k in ('last_field','completed'):
                checkpoint[k] = previous.get(k,checkpoint[k])
        save('VERIFY')
        try:
            store = Store(root, boundary)
            with catalog.open('rb') as stream:
                store.put('catalog/catalog.json', stream, catalog.stat().st_size, preview['sha256'])
            frozen = store.path('catalog/catalog.json')
            check(read_catalog(frozen, bindings)['sha256'] == preview['sha256'], 'F01 preview')
            rows = document(frozen)
            by_unit = {r['unit']:r for r in rows}
            fields = defaultdict(dict)
            units = {}
            has_tables = member(incoming, 'article-tables/receipt.json').is_file()
            source_code = RC3 if preview['sha256'] == LEGACY['catalog'] else None
            if member(incoming,'inputs.json').is_file():
                manifest_code = verify_sealed(document(member(incoming,'inputs.json')))['code']
                check(_identifier(manifest_code) and (not source_code or source_code==manifest_code), 'article code')
                source_code = manifest_code
            if member(incoming,'receipts/inputs-ready.json').is_file():
                declared = document(member(incoming,'receipts/inputs-ready.json'))['source']
                check(not source_code or declared == source_code, 'source code / registered roster')
                source_code = declared
            absent = [a+' · '+r['numeric_id'] for a,r in refs.items() if locate(incoming,r) is None]
            require(not absent,'ARTICLE_SOURCE_MISSING',ui('Нет доступной численной сводки для следующих проектов: {0}',
                                                            ', '.join(absent)))
            addresses_done = 0
            for animal, ref in refs.items():
                for parent, source_plan, native_measurements in project_rows(incoming, ref, store, include_tables=not has_tables):
                    key = parent['unit_key']
                    record = by_unit.get(key)
                    check(record and record['animal'] == animal and key not in units, 'MODEL_PROVENANCE '+key)
                    u = unit(record, parent, ref)
                    u.update(source_plan=source_plan, code=source_code,native_measurements=native_measurements)
                    address = animal,u['scene']
                    part = fields[address]
                    part[u['target']] = units[key] = u
                    if len(part) == len(TARGETS):
                        addresses_done += 1
                        save('MODEL_PROVENANCE',address,addresses_done)
                check(any(a == animal for a,_ in fields), 'empty numerical project')
            check(set(units) == set(by_unit), 'numerical field roster')
            project_ids = {base['experiment_id'],*(r['project_id'] for r in refs.values()),
                           *(r['source_project_id'] for r in refs.values())}
            transport = received_transport(incoming, store, project_ids, preview['sha256'], fields)
            save('VERIFY_TABLES')
            tables, field_sha = quantitative(incoming, store, fields, preview['sha256'])
            save('VERIFY_MASKS')
            archive, masks = old_pair(incoming, store, fields)
            if archive and preview['sha256'] == LEGACY['catalog']:
                check(archive['receipt'] == '5fe7521bfe78b7985adfdd617e095716a9a47c2cc4ca4ed2fe1cd3681a2ea31f',
                      'historical pair / catalog')
            guards = field_records(incoming, store, fields, tables, field_sha, archive, preview['sha256'],
                                   lambda key,n:save('FIELD',key,n))
            save('VERIFY_CHECK')
            checks, gt = check_intake(incoming, store, fields)
            extra = extra_fields(incoming, store, fields, preview['sha256'])
            extras = store.data('derived/extra-fields.json', extra)
            candidate = [r for r in extra if r['eligible']]
            extra_roster = sealed(dict(schema='compass.article-candidate-roster/1', parent=preview['sha256'],
                                       additional=candidate)) if candidate and all(r['overlap'] or r['state']=='WINDOW_VERIFIED' for r in extra) else None
            if extra_roster:
                store.data('derived/candidate-roster.json', extra_roster)
            artifacts = attachments(incoming, store, units, preview['sha256'], gt)
            coverage = Counter()
            decisions = Counter()
            ledger = []
            for (animal, scene), part in sorted(fields.items()):
                for t,u in sorted(part.items()):
                    a = dict(artifacts[u['unit']])
                    if u['label']['sha256'] in masks:
                        a['3D'] = u['label']['sha256']
                    bg = u.get('object_background') or {}
                    if bg.get('numeric'):
                        a['BACKGROUND'] = store.files[bg['source']]['sha256']
                    g = gt.get(u['unit'], {})
                    if g:
                        a['W_CHECK'] = g['arrays']
                        if g['GT']:
                            a['GT'] = g['GT']
                    coverage.update(a.keys())
                    k = stage_keys(u, xy=a.get('XY'), volume=u['label']['sha256'], gt=g.get('GT'), metric=g.get('metric'))
                    if (animal,scene) in field_sha:
                        decision = 'REUSE_TABLE'
                    elif u['native_measurements']:
                        decision = 'REUSE_TABLE'
                    elif '3D' in a:
                        decision = 'REMEASURE_MASK'
                    elif a.get('XY') and u['profile']:
                        decision = 'REASSEMBLE_XY'
                    else:
                        decision = reuse({}, k, inputs=bool(a.get('W') and a.get('WEIGHTS')))
                    decisions[decision] += 1
                    ledger.append(dict(**u, available=a, keys=k, action=decision,
                                       table_field_sha256=field_sha.get((animal,scene)), check=g))
            store.data('derived/unit-ledger.json', ledger)
            projects = {a:{k:r[k] for k in ('id','project_id','numeric_id','source_project_id','generation',
                                               'cohort_id','alias_id','scenes')} for a,r in sorted(refs.items())}
            files = store.files
            payload = sealed(dict(schema=SCHEMA, experiment_id=base['experiment_id'], projects=projects,
                catalog_sha256=preview['sha256'], fields=len(fields), units=len(units),
                producer='SERVER_RETURN' if has_tables else 'DATASET', tables=tables, archive=archive, guards=guards,
                check=checks, transport=transport, coverage={r:dict(available=coverage[r], expected=len(units))
                       for r in (*ROLES,'W_CHECK')}, actions=dict(decisions), extras=dict(file=extras['file'],
                       fields=len(extra), eligible=len(candidate), candidate_id=extra_roster['id'] if extra_roster else None),
                ledger='derived/unit-ledger.json', files=files, scientific_qualification=False, server_dispatch=0,
                disk=disk_plan(sum({r['sha256']:r['bytes'] for r in files.values()}.values()),
                               [max(r['bytes'] for r in files.values()), *((transport or {}).get('worker_bytes',[]))],
                               (transport or {}).get('incoming_bytes',0),RESERVE)))
            boundary()
            def attach(current, draft):
                check(current['experiment_id'] == payload['experiment_id'], 'experiment')
                existing = draft.setdefault('article_supplements', {})
                ref = E.store(root, FOLDER, payload)
                ref.update(fields=payload['fields'],units=payload['units'])
                if payload['id'] not in existing:
                    draft['article_supplement_head'] = payload['id']
                existing[payload['id']] = ref
            updated = E.update(root, expected, attach)
            save('ACCEPTED')
            return updated['article_supplements'][payload['id']],payload
        except Exception:
            save('INTERRUPTED')
            raise
