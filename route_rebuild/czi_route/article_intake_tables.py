"""Adapters for the registered biology_tables return and the archival pair of projects."""
from collections import Counter
import csv
import gzip
from math import isclose, isfinite
from pathlib import Path

from .article_intake_io import check, document, loads, member
from .article_inventory import _identifier
from .core import TARGETS

LEGACY = dict(catalog='caa1a43cd3b675c8333136362bbdb6dbb5565201d5756662b9bdf5ac1ed3e528',
              receipt='2d7500f941a3a33ac49f7ce9ee089bb7eb7aed2b8cffd2c8ec644e4cc6ea9f46',
              program='61cff4c74a37baa13471925c2f0e03e2a166ab453ac3de45fec946af3e0c86db')
CHANNEL = dict(TH='488_soma', NeuN='647_soma', DAPI='DAPI_nucleus')
COLUMNS = {
    'field-sha256.csv': 'animal scene sha256',
    'field-domains.csv.gz': 'animal week scene czi channel domain donor zone min_z qc donor_qc N V_um3 unknown_objects complete_objects density_mm3 factor40 N40 V40_um3 independent_frame_factor40 independent_frame_N40 independent_frame_V40_um3 state',
    'animal-domains.csv': 'animal week channel domain donor min_z qc donor_qc zone fields_observed fields_expected N V_um3 density_mm3 N40 V40_um3 independent_frame_N40 independent_frame_V40_um3 unknown_objects complete_objects state',
    'raw-fields.csv': 'animal scene czi channel qc V_window_um3 J_window V_masks_um3 J_masks window_ADU masks_ADU mask_contribution_ADU',
    'overlap-fields.csv': 'animal scene czi zone qc donor_qc nuclei no_common_core_voxel volume_um3',
    'qc-intersections.csv': 'animal channel zone true_flags unknown_flags N',
}


def table_rows(path, name):
    opener = gzip.open if name.endswith('.gz') else open
    with opener(path, 'rt', encoding='utf-8', newline='') as stream:
        rows = csv.DictReader(stream)
        check(rows.fieldnames == COLUMNS[name].split(), name + ' · columns')
        for row in rows:
            check(None not in row and None not in row.values(), name + ' · CSV')
            yield row


def quantitative(root, store, fields, catalog_sha):
    prefix = 'article-tables/'
    if not member(root, prefix + 'receipt.json').exists():
        check(not member(root, 'article-tables').exists(), 'article-tables/receipt.json')
        return None, {}
    receipt = store.add(root, prefix + 'receipt.json')
    v = document(store.path(prefix + 'receipt.json'))
    check(v.get('state') in ('OBSERVED_REGISTERED_ROSTER', 'PARTIAL') and
          set(v['files']) == set(COLUMNS) and _identifier(v['common_guard']), 'biology_tables receipt')
    if receipt['sha256'] == LEGACY['receipt'] and catalog_sha == LEGACY['catalog']:
        program = LEGACY['program']
    else:
        proof = prefix + 'producer.json'
        store.add(root, proof)
        producer = document(store.path(proof))
        check(producer['schema'] == 'compass.article-table-producer/1'
              and producer['receipt_sha256'] == receipt['sha256'] and producer['catalog_sha256'] == catalog_sha
              and _identifier(producer['program_sha256']), 'biology_tables producer / roster')
        program = producer['program_sha256']
    check(v['roster'] == len(fields), 'biology_tables expected fields')
    for name, sha in v['files'].items():
        store.add(root, prefix + name, sha)
    field_sha = {}
    for row in table_rows(store.path(prefix + 'field-sha256.csv'), 'field-sha256.csv'):
        key = row['animal'], row['scene']
        check(key in fields and key not in field_sha and _identifier(row['sha256']), 'field-sha256.csv')
        field_sha[key] = row['sha256']
    check(0 <= len(field_sha) == v['fields'] <= len(fields) and
          (set(field_sha) == set(fields)) == (v['state'] == 'OBSERVED_REGISTERED_ROSTER'), 'biology_tables coverage')
    observed = {k[0] for k in field_sha}
    counts = {}
    for name in COLUMNS.keys() - {'field-sha256.csv'}:
        count = 0
        states = Counter()
        seen = set()
        for row in table_rows(store.path(prefix + name), name):
            count += 1
            check(count <= max(65536,len(fields)*4096), name+' · row limit')
            if count % 2048 == 0:
                store.boundary()
            a = row['animal']
            check(a in observed and ('channel' not in row or row['channel'] in CHANNEL), name)
            if 'scene' in row:
                address = a, row['scene']
                check(address in field_sha and next(iter(fields[address].values()))['source_sha'] == row['czi'], name)
            dims = tuple(row[k] for k in ('animal','scene','channel','domain','donor','zone','min_z','qc',
                                          'donor_qc','true_flags','unknown_flags') if k in row)
            check(dims not in seen, name + ' · duplicate row')
            seen.add(dims)
            if 'state' in row:
                states[row['state']] += 1
                if row['density_mm3']:
                    density, n, vol = (float(row[k]) for k in ('density_mm3','N','V_um3'))
                    check(vol > 0 and n >= 0 and isfinite(vol) and isclose(density, 1e9*n/vol,
                          rel_tol=1e-10, abs_tol=1e-10), name + ' · N/V')
                if name == 'animal-domains.csv':
                    k, total = int(row['fields_observed']), int(row['fields_expected'])
                    check(0 <= k <= total and (k != 0 or (not row['N'] and not row['density_mm3'])), name)
        counts[name] = dict(rows=count, states=dict(states))
    sums = {}
    for animal, target, key, n in v['objects']:
        check(animal in observed and target in TARGETS and type(n) is int and n >= 0, 'background denominator')
        metrics = sums.setdefault(animal + '/' + target, {})
        check(key not in metrics, 'duplicate object coverage')
        metrics[key] = n
    for part in sums.values():
        check(all(n <= part['objects'] for n in part.values()), 'object coverage')
    return dict(producer='biology_tables', program_sha256=program, guard=v['common_guard'],
                receipt=receipt['sha256'], fields=len(field_sha), expected=len(fields),
                state=v['state'], tables=counts, object_coverage=sums), field_sha


def old_pair(root, store, fields):
    prefix = 'catalog/old-pair/'
    name = prefix + 'sources.json'
    if not member(root, name).exists():
        check(not member(root, 'catalog/old-pair').exists(), name)
        return None, set()
    ref = store.add(root, name)
    v = document(store.path(name))
    record = v['record']
    check(set(v) == {'record','files'} and record['biological_n'] == 2 and
          {'fields.json','objects.jsonl.gz'} <= record['files'].keys(), 'old-pair source format')
    projects = set(record['source_pins'])
    expected = {(a,s,t): u for (a,s), part in fields.items() if a in projects for t,u in part.items()}
    labels = {u['label']['sha256']:u for u in expected.values()}
    present = set()
    obs = set()
    for filename, sha in v['files'].items():
        check(Path(filename).name == filename and _identifier(sha), 'old-pair filename')
        check(filename in record['files'] or filename.endswith('.tif') or
              filename in {a+'-raw.jsonl.gz' for a in projects}, filename)
        if filename in record['files']:
            check(record['files'][filename] == sha, filename)
        file = prefix + filename
        store.add(root, file, sha)
        if filename.endswith('.tif'):
            check(filename == sha + '.tif' and sha in labels, file)
            from .article_intake_check import label_grid
            u = labels[sha]
            store.validated('article_intake_check', [sha,u['grid']], lambda:label_grid(store.path(file),u))
            present.add(sha)
        elif filename.endswith('.jsonl.gz'):
            with gzip.open(store.path(file), 'rt') as stream:
                for i,line in enumerate(stream):
                    if i % 512 == 0:
                        store.boundary()
                    row = loads(line)
                    if filename == 'objects.jsonl.gz':
                        u = expected.get((row['animal'], row['scene'], row['target']))
                        check(u and row['native_S'] == u['selector']['S'] and row['native_source_sha'] == u['source_sha']
                              and _identifier(row['key']) and row['key'] not in obs
                              and type(row['object_id']) is int and row['object_id'] > 0, file)
                        obs.add(row['key'])
                        bg = u.setdefault('object_background', dict(numeric=0,total=0,source=file))
                        bg['total'] += 1
                        if row['values'].get('background_ADU') is not None:
                            check(isfinite(row['values']['background_ADU']),file)
                            bg['numeric'] += 1
                    elif filename.endswith('-raw.jsonl.gz'):
                        check(len(row) == 2 and _identifier(row[0]), file)
    seen = set()
    for row in document(store.path(prefix + 'fields.json')):
        key = row['animal'],row['scene'],row['target']
        u = expected.get(key)
        check(u and key not in seen and u['source_sha'] == row['source_sha']
              and u['selector']['S'] == row['native_S'], 'old-pair address')
        seen.add(key)
    check(set(expected) == seen and len({k[:2] for k in seen}) == record['expected_fields']
          and 'objects.jsonl.gz' in v['files'], 'old-pair field coverage')
    return dict(receipt=ref['sha256'], projects=sorted(projects), units=len(seen),
                missing=sorted(set(record['files']) - v['files'].keys())), present
