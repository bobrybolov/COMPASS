"""Count frozen profile labels inside measured donor masks using the original native anchors."""
import csv
import gzip
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from sys import argv

from biology_tables import DONOR, MARK, eligible, quantity
from czi_route.core import atomic_json, file_hash


def read(path):
    return json.loads(path.read_bytes())


def records(path):
    with (gzip.open(path, 'rt') if path.suffix == '.gz' else path.open()) as f:
        yield from csv.DictReader(f)


def calculate(returns, domain, output):
    branch, size = output.name.removeprefix('four_profile_mask_').split('-')
    source = returns / 'profiles-four' / f'{branch}-{size}'
    receipt = read(source / 'receipt.json')
    assignments = source / 'assignments.csv.gz'
    components = source / 'components.csv'
    coverage = source / 'coverage.csv'
    assert not receipt['CHECK_used_for_selection'] and receipt['fields'] == int(size)
    for p in (assignments, components, coverage):
        assert file_hash(p) == receipt['artifacts'][p.name]
    labels = defaultdict(dict)
    for r in records(assignments):
        if r['target'] not in DONOR:
            continue
        ix = r['animal'], r['field'], r['target'], r['space']
        key = r['key']
        assert key not in labels[ix]
        labels[ix][key] = (r['eligible'] == 'True', int(r['component']) if r['component'] else None)
    models = defaultdict(set)
    fit_states = {}
    for row in records(coverage):
        if row['target'] not in DONOR:
            continue
        key = row['target'], row['space'], row['model']
        assert fit_states.setdefault(key, row['fit_state']) == row['fit_state']
        models.setdefault(key, set())
    for x in records(components):
        if x['target'] in DONOR:
            key = x['target'], x['space'], x['model']
            assert key in fit_states
            models[key].add(int(x['component']))
    assert all(bool(ids) == (fit_states[key] == 'FITTED') for key, ids in models.items())
    output.mkdir(parents=True, exist_ok=True)
    summary = defaultdict(Counter)
    volumes = defaultdict(list)
    field_path = output / 'fields.csv.gz'
    pending_fields = field_path.with_suffix('.partial')
    field_columns = ['animal','field','source_sha256','target','donor','space','model','zone',
                     'target_qc','donor_qc','all_anchors','eligible','assigned','component','count','V_um3']
    seen = set()
    with gzip.open(pending_fields, 'wt', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(field_columns)
        for item in receipt['field_files']:
            a, sid = item['animal'], item['scene']
            assert (a,sid) not in seen
            seen.add((a,sid))
            root = returns / ('biology' if branch == 'LOCAL' else 'common/biology')
            path = root / a / (sid+'.json.gz')
            if not path.exists():
                path = returns / 'extra-biology' / branch / a / (sid+'.json.gz')
            assert file_hash(path) == item['sha256']
            with gzip.open(path, 'rt') as inp:
                field = json.load(inp)
            assert field['animal'] == a and field['scene'] == sid
            for (target, space, model), ids in models.items():
                ch = field['channels'][target]
                donor = DONOR[target]
                partner = field['channels'][donor]
                strict_targets = eligible(ch['objects'], 'UNION_4', 3)
                bits = labels.pop((a, sid, target, space), {})
                assert bits.keys() == {o['key'] for o in ch['objects'] if o['core']}
                for tq, dq in [('ALL_IDS','ALL_IDS'),('UNION_4','ALL_IDS'),('UNION_4','UNION_4')]:
                    donors = eligible(partner['objects'], dq, 3)
                    pool = [o for o in ch['objects'] if o['core'] and o['at_anchor'].get(donor) in donors
                            and (tq == 'ALL_IDS' or o['id'] in strict_targets)]
                    for zone in ('whole','inner','edge'):
                        members = [bits[o['key']] for o in pool if zone == 'whole' or o['inner'] == (zone == 'inner')]
                        counts = Counter(k for ok,k in members if k is not None)
                        assert set(counts) <= ids and all(ok for ok,k in members if k is not None)
                        key = a,target,donor,space,model,zone,tq,dq
                        v = quantity(partner['volumes'], zone, donors)
                        volumes[key].append(v)
                        c = summary[key]
                        totals = dict(all_anchors=len(members), eligible=sum(ok for ok,k in members),
                                      assigned=sum(counts.values()), fields=1)
                        c.update(totals)
                        c.update(counts)
                        for k in sorted(ids) or [None]:
                            writer.writerow([a,sid,field['source_sha256'],target,donor,space,model,zone,tq,dq,
                                             totals['all_anchors'],totals['eligible'],totals['assigned'],k,counts[k] if k is not None else None,v])
    assert len(seen) == int(size) and not labels
    totals = {(r['animal'],r['channel'],r['zone'],r['qc'],r['donor_qc']):r for r in records(domain/'animal-domains.csv')
              if r['domain']=='DONOR_MASK' and r['min_z']=='3'}
    out = []
    for key,c in sorted(summary.items()):
        a,t,d,space,model,zone,tq,dq = key
        v = math.fsum(volumes[key])
        reference = totals[a, MARK[t], zone,tq,dq]
        assert c['all_anchors'] == int(reference['N'])
        assert math.isclose(v, float(reference['V_um3']), rel_tol=2e-9, abs_tol=2e-5)
        assert c['assigned'] <= c['eligible'] <= c['all_anchors']
        ids = sorted(models[t,space,model])
        assert sum(c[k] for k in ids) == c['assigned']
        field_n = len(volumes[key])
        for k in ids or [None]:
            n = c[k] if k is not None else None
            status = ('MODEL_'+fit_states[t,space,model] if k is None else 'EMPTY_DONOR_VOLUME' if not v else 'NO_ELIGIBLE_FEATURES' if not c['eligible']
                      else 'NO_CONFIDENT_ASSIGNMENTS' if not c['assigned'] else 'OBSERVED')
            out.append(dict(animal=a,target=MARK[t],donor=MARK[d],space=space,model=model,zone=zone,
                            target_qc=tq,donor_qc=dq,min_z=3,component=k,assigned_count=n,
                            density_per_mm3_mask=n*1e9/v if status=='OBSERVED' else None,status=status,
                            V_um3=v,fields=field_n,all_anchors=c['all_anchors'],eligible=c['eligible'],assigned=c['assigned'],
                            fraction_among_assigned=n/c['assigned'] if n is not None and c['assigned'] else None,
                            fraction_among_eligible=n/c['eligible'] if n is not None and c['eligible'] else None))
    dst = output / 'animal-components.csv'
    pending_summary = dst.with_suffix('.partial')
    with pending_summary.open('w',newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(out[0]))
        writer.writeheader()
        writer.writerows(out)
    pending_fields.replace(field_path)
    pending_summary.replace(dst)
    atomic_json(output/'receipt.json',dict(branch=branch,fields=int(size),rows=len(out),
                profile_receipt_sha256=file_hash(source/'receipt.json'),domain_receipt_sha256=file_hash(domain/'receipt.json'),
                unfitted_models=[dict(target=t,space=s,model=m,state=state) for (t,s,m),state in fit_states.items() if not models[t,s,m]],
                files={p.name:file_hash(p) for p in (field_path,dst)},threshold='FROZEN_PROFILE_ASSIGNMENTS_MINIMUM_THREE_Z',
                verification='ALL_ANCHORS_AND_DONOR_VOLUMES_MATCH_SIGNED_GENERAL_DENSITY_TABLE'))


if __name__ == '__main__':
    calculate(*map(Path, argv[1:]))
