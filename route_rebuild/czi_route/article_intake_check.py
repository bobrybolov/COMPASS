"""Offline CHECK receipt and array validation. A status counter never supplies a GT."""
from collections import defaultdict
import csv
from pathlib import Path

import numpy as np
import tifffile

from .analysis_contracts import verify_sealed
from .article_intake_io import archive, check, document, member
from .article_inventory import _identifier, _indices
from .core import TARGETS


def label_grid(path, unit):
    with tifffile.TiffFile(path) as tif:
        series = tif.series[0]
        g = unit['grid']
        shape = (len(g['context_source_z']), *g['shape_yx'])
        check(len(tif.series) == 1 and series.axes == 'ZYX' and series.shape == shape
              and series.dtype.kind == 'u', 'labels · ZYX / dtype / registered shape')
        # Decode all planes so a valid header alone cannot accept a truncated mask.
        for page in series.pages:
            check(page.asarray().shape == tuple(g['shape_yx']), 'labels · plane')


def _saved(root, store, name, schema=None):
    store.add(root, name)
    value = document(store.path(name))
    return verify_sealed(value, schema) if schema else value


def _arrays(path, case, grid):
    shape = tuple(grid['shape_yx'])
    roles = {'W','RAW','GT','SUPPORT'}
    names = {role+'_'+t for role in roles for t in TARGETS}
    expected = {r+'_'+t: ((len(case['core_z']) if r in ('GT','SUPPORT') else len(case['source_z'])), *shape)
                for r in roles for t in TARGETS}
    # Bound decompression before numpy uses sizes from the NPY header.
    from numpy.lib import format
    with archive(path) as z:
        check(set(z.namelist()) == {n+'.npy' for n in names}, 'CHECK arrays')
        for name, dims in expected.items():
            info = z.getinfo(name+'.npy')
            with z.open(info) as stream:
                version = format.read_magic(stream)
                check(version in ((1,0),(2,0)), 'NPY version')
                reader = format.read_array_header_1_0 if version == (1,0) else format.read_array_header_2_0
                sh, _, dtype = reader(stream)
                role = name.split('_',1)[0]
                kind = {'GT':'u','SUPPORT':'b','W':'f','RAW':'f'}[role]
                check(sh == dims and dtype.kind == kind and dtype.itemsize <= 8 and
                      info.file_size == stream.tell()+int(np.prod(dims))*dtype.itemsize, name)
        with np.load(path, allow_pickle=False) as data:
            for t in TARGETS:
                gt, support = data['GT_'+t], data['SUPPORT_'+t]
                check(not np.any(gt[~support]), 'GT outside registered support')
                for role in ('W','RAW'):
                    # The producer exports normalized inference inputs for both arms.
                    check(np.isfinite(data[role+'_'+t]).all(), 'CHECK nonfinite tensor')


def _report(root, store, cases, inputs_id):
    if not member(root, 'check/report-commit.json').exists():
        check(not member(root, 'check/report.json').exists(), 'CHECK report commit missing')
        return None
    plan = _saved(root, store, 'check/plan.json', 'article.check-plan/1')
    rc = _saved(root, store, 'check/report-commit.json')
    check(plan['inputs_id'] == inputs_id and plan['CHECK_used_for_selection'] is False
          and all(_identifier(plan[k]) for k in ('operator_sha256','assembly_recipe_sha256')), 'CHECK plan')
    for name,key in [('report.json','sha256'),('fields.csv','fields_sha256'),('summary.csv','summary_sha256')]:
        if key == 'summary_sha256' and rc.get(key) is None:
            continue
        store.add(root, 'check/'+name, rc[key])
    report = document(store.path('check/report.json'))
    check(report['schema'] == 'article.check-report/1' and report['plan_id'] == plan['id']
          and report['CHECK_used_for_selection'] is False and report['scientific_qualification'] is False, 'CHECK report')
    logical = ('case','animal','target','input','model')
    expected = set()
    for row in plan['roster']:
        key = tuple(row[k] for k in logical)
        check(cases[row['case']]['animal'] == row['animal'] and row['input'] in ('RAW','W')
              and row['target'] in TARGETS and key not in expected, 'CHECK logical roster')
        expected.add(key)
    seen, completed = set(), 0
    for row in report['rows']:
        key = tuple(row[k] for k in logical)
        check(key in expected and key not in seen, 'CHECK unexpected / duplicate result')
        seen.add(key)
        if row['state'] == 'COMPLETE':
            check(row['CZI_SHA256'] == cases[row['case']]['CZI_SHA256'] and _identifier(row['weights_sha256']),
                  'CHECK completed field / weights')
            completed += 1
        else:
            check(row['state'] == 'NOT_RUN_OR_WAIT_MODEL', 'CHECK result state')
    check(seen == expected and completed == report['completed'] == rc['completed']
          and len(seen) == report['expected'] == rc['expected'] and report['missing'] == len(seen)-completed
          and report['state'] == ('COMPLETE' if completed == len(seen) else 'PARTIAL'), 'CHECK counts')
    for name, rows in [('fields.csv',report['rows']),('summary.csv',report['summaries'])]:
        check(name != 'summary.csv' or bool(rows) == bool(rc['summary_sha256']), 'CHECK summary coverage')
        if not rows:
            continue
        with store.path('check/'+name).open(encoding='utf-8', newline='') as f:
            output = list(csv.DictReader(f))
        keys = {k for row in rows for k in row}
        check(output == [{k: '' if row.get(k) is None else str(row[k]) for k in keys} for row in rows],
              'CHECK CSV differs from report')
    return dict(completed=completed, expected=len(seen), state=report['state'], plan_id=plan['id'])


def _gt_links(root, store, cases):
    """Read the separate frozen source ledger, when the operator repacked annotation snapshots."""
    historical = {}
    name = 'check-intake/CHECK.json'
    if member(root,name).is_file():
        doc = _saved(root,store,name)
        for r in doc['rows']:
            key = r['animal'],r['scene']
            check(key not in historical and key in cases and cases[key]['source_sha256'] == r['source_sha256']
                  and _identifier(r['GT_file_sha256']), 'historical GT source')
            historical[key] = r
    references = {}
    for animal in sorted({a for a,_ in cases}):
        name = 'check/volume-references/'+animal+'.json'
        if member(root,name).is_file():
            proof = _saved(root,store,name)
            references[animal] = proof['references']
    return historical,references


def _gt_linked(case, held, old, references):
    key = case['animal'],case['scene']
    sources = case['GT_source_sha256']
    if isinstance(sources,dict):
        snapshots = (held or {}).get('gt') or {}
        for target in TARGETS:
            snapshot = snapshots.get(target)
            if not snapshot:
                return False
            if snapshot != sources[target]:
                entry = references.get(case['animal'],{}).get('check/'+case['scene']+'/'+target)
                if not entry:
                    return False
                check(entry['sha256'] == sources[target] and entry['snapshot_sha256'] == snapshot,
                      'CHECK GT snapshot / volume reference')
        return True
    if key not in old:
        return False
    source = old[key]
    check(source['case'] == case['case'] and source['core_z'] == case['core_z']
          and source['GT_file_sha256'] == sources, 'historical GT volume / source')
    return True


def intake(root, store, fields):
    cases, evidence = {}, {}
    roles = defaultdict(lambda: defaultdict(set))
    inputs_id = None
    announced = {}
    origin = 'UNKNOWN'
    verified_arrays = 0
    evidence_id = None
    held_sources = {}
    declared_cases = set()
    if member(root, 'receipts/inputs-ready.json').exists():
        short = _saved(root, store, 'receipts/inputs-ready.json')
        check(_identifier(short['id']) and _identifier(short['source']) and short['overlap'] == [], 'inputs-ready')
        for key in ('train_fields','check_fields','distinct_train_CZI','distinct_check_CZI'):
            check(type(short[key]) is int and short[key] >= 0, 'inputs-ready denominator')
            announced[key] = short[key]
        evidence_id = short['id']
    if member(root, 'inputs.json').exists():
        full = verify_sealed(_saved(root, store, 'inputs.json'))
        check({'parents','sources','check','code','parent_plan'} <= full.keys() and
              full['CHECK_used_for_selection'] is False and _identifier(full['code'])
              and (not evidence_id or full['id'] == evidence_id), 'TRAIN / CHECK intake')
        evidence_id = full['id']
        trains, held = set(), set()
        train_fields = defaultdict(set)
        for s in full['sources']:
            key = s['biological_unit_id'],s['scene_id']
            t = s['target']
            czi = s['provenance']['CZI_sha256']
            check(s['role'] == 'TRAIN' and key in fields and t in fields[key] and fields[key][t]['source_sha'] == czi
                  and s['provenance']['physical_selector'] == fields[key][t]['selector']
                  and s['provenance']['volume_IDs_confirmed'] is True and t not in train_fields[key], 'TRAIN origin')
            train_fields[key].add(t)
            trains.add(czi)
            roles[key[0]]['TRAIN'].add(key)
        for s in full['check']:
            key = s['animal'],s['scene']
            check(key in fields and s['source_sha256'] == next(iter(fields[key].values()))['source_sha']
                  and key not in roles[key[0]]['CHECK'], 'CHECK origin')
            held_sources[key] = s
            held.add(s['source_sha256'])
            roles[key[0]]['CHECK'].add(key)
        if announced:
            check(announced == dict(train_fields=len(train_fields),check_fields=len(held_sources),
                  distinct_train_CZI=len(trains),distinct_check_CZI=len(held)), 'inputs-ready / concrete split')
        check(not trains & held and all(v == set(TARGETS) for v in train_fields.values()) and
              set(roles) == {a for a,_ in fields} and
              all(len(r['TRAIN']) == 2 and len(r['CHECK']) == 4 for r in roles.values()), 'TRAIN / CHECK split')
    old_gt, volume_refs = _gt_links(root,store,held_sources) if held_sources else ({},{})
    snapshot_sources = defaultdict(set)
    for held_key, row in held_sources.items():
        for target, sha in (row.get('gt') or {}).items():
            snapshot_sources[target,sha].add(held_key)
    if member(root, 'check/inputs.json').exists():
        inputs = _saved(root, store, 'check/inputs.json', 'article.check-inputs/1')
        check(inputs['CHECK_used_for_selection'] is False and _identifier(inputs['operator_sha256'])
              and (not evidence_id or inputs['article_intake_id'] == evidence_id), 'CHECK inputs')
        inputs_id = inputs['id']
        if inputs.get('reference_bias') == 'ARCHIVAL_MODEL_ASSISTED_NOT_BLIND_V03':
            origin = 'ARCHIVAL_MODEL_ASSISTED'
        seen = set()
        for c in inputs['cases']:
            case = c['case']
            check(isinstance(case,str) and Path(case).name == case and case not in cases, 'CHECK case')
            key = c['animal'],c['scene']
            part = fields.get(key)
            check(part and key not in seen and (not roles or key in roles[key[0]]['CHECK']), 'CHECK field')
            seen.add(key)
            u = next(iter(part.values()))
            g = u['grid']
            check(u['source_sha'] == c['CZI_SHA256'] and _indices(c['core_z']) and _indices(c['source_z'])
                  and set(c['core_z']) <= set(c['source_z']) <= set(u['capture']['source_z'])
                  and c['spacing'] == g['spacing_zyx_um'] and _identifier(c['arrays_sha256'])
                  and _identifier(c['W_source_sha256']) and _identifier(c['RAW_source_sha256'])
                  and c['authority'] in ('HISTORICAL_OWNER_VOLUME_REFERENCE','VERIFIED_PERSISTENT_3D_REFERENCE_MATCHING_INTAKE'),
                  'CHECK native Z / GT authority')
            for t in TARGETS:
                hashes = c['GT_source_sha256']
                check(_identifier(hashes[t] if isinstance(hashes,dict) else hashes)
                      and c['native_pitch'][t] == part[t]['native_pitch'], 'CHECK GT / native pitch')
            if key in held_sources and isinstance(c['GT_source_sha256'],dict):
                check(set(c['GT_source_sha256']) == set(TARGETS),'CHECK GT channels')
                for target, sha in c['GT_source_sha256'].items():
                    known = snapshot_sources.get((target,sha))
                    check(not known or key in known,'CHECK GT belongs to a different field')
            fingerprint = c['arrays_sha256']
            check(fingerprint not in declared_cases, 'CHECK array reused for two fields')
            declared_cases.add(fingerprint)
            cases[case] = c
            name = 'check/inputs/'+case+'/arrays.npz'
            if member(root,name).exists():
                ready = _saved(root, store, 'check/inputs/'+case+'/ready.json')
                check(ready == c, 'CHECK array authority')
                store.add(root, name, c['arrays_sha256'])
                _arrays(store.path(name), c, g)
                verified_arrays += 1
                linked = bool(roles) and _gt_linked(c,held_sources.get(key),old_gt,volume_refs)
                for t in TARGETS:
                    source_gt = c['GT_source_sha256'][t] if isinstance(c['GT_source_sha256'],dict) else c['GT_source_sha256']
                    evidence[part[t]['unit']] = dict(arrays=c['arrays_sha256'], GT=source_gt if linked else None,
                            origin=c['authority'], reference_bias=origin,
                            scope='VOLUME_ID' if linked else 'WAIT_GT_PROVENANCE', normalized_inputs=True)
        if roles:
            check(seen == set.union(*(p['CHECK'] for p in roles.values())), 'CHECK declared roster')
    report = _report(root, store, cases, inputs_id)
    return dict(intake=evidence_id, announced=announced, inputs=inputs_id, report=report, cases=len(cases), verified_arrays=verified_arrays,
                split='VERIFIED' if roles else 'UNKNOWN', origin=origin,
                roles={a:{k:len(v) for k,v in rr.items()} for a,rr in roles.items()}), evidence
