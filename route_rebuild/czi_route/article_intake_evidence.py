"""Addressed evidence returned alongside numerical tables."""
from math import isfinite

from .article_intake_io import check, document, member
from .article_inventory import _identifier, _indices
from .core import TARGETS, identity
from .analysis_contracts import verify_sealed
from .article_intake_tables import LEGACY


def field_records(root, store, fields, tables, hashes, old, catalog, on_field):
    programs = {}
    if catalog == LEGACY['catalog']:
        programs = dict(plan='20052246bde7432665a84ab9a3f175cd75ef615866aa4dac7bbd520a4ccd0554',
                        catalog='a6c040b3f6af13d796729b3385b425af318e700c678db751951aa82554b22b43')
    name = 'article-field-producers.json'
    if member(root,name).exists():
        store.add(root,name)
        proof = verify_sealed(document(store.path(name)),'compass.article-field-producers/1')
        check(proof['catalog_sha256'] == catalog and set(proof['programs']) <= {'plan','catalog'}
              and all(_identifier(v) for v in proof['programs'].values()),name)
        programs = proof['programs']
    expected_guard = tables['guard'] if tables else None
    if member(root,'common-profile-verified.json').exists():
        p = 'common-profile-verified.json'
        store.add(root,p)
        registered = verify_sealed(document(store.path(p)))['id']
        check(expected_guard is None or registered == expected_guard, 'article table / TRAIN P10')
        expected_guard = registered
    if catalog == LEGACY['catalog']:
        legacy_guard = '96a36bc23f898c9cf3f1fcc2e0d44ef4641d90d73024d83b686e75b35bd0b047'
        check(expected_guard in (None,legacy_guard), 'historical catalog / TRAIN P10')
        expected_guard = legacy_guard

    received = set()
    guards = set()
    for dirname in ('biology','biology-pair'):
        directory = member(root, dirname)
        if not directory.exists():
            continue
        for f in sorted(directory.glob('*/*')):
            if f.name.startswith('.') or f.name.endswith('.receipt.json'):
                continue
            check(f.name.endswith('.json.gz'), f.name)
            name = f.relative_to(root).as_posix()
            receipt_name = f.with_suffix('.receipt.json').relative_to(root).as_posix()
            store.add(root, receipt_name)
            rc = document(store.path(receipt_name))
            key = rc['animal'],rc['scene']
            check(key in fields and key not in received and f.parent.name == key[0]
                  and f.name == key[1]+'.json.gz', name)
            b = rc['binding']
            units = fields[key]
            first = next(iter(units.values()))
            check(b['units'] == {t:u['unit'] for t,u in units.items()} and
                  _identifier(b['program']) and _identifier(b['guard']), name)
            if set(b) == {'plan','source','program','guard','units'}:
                check(b['plan'] == first['source_plan'] and b['source'] == first['code'], 'field plan / code')
            elif set(b) == {'catalog','program','guard','units'}:
                check(old and b['catalog'] == old['receipt'] and key[0] in old['projects'], 'old-pair binding')
            else:
                check(False, 'unknown field binding')
            adapter = 'plan' if 'plan' in b else 'catalog'
            check(programs.get(adapter) == b['program'] and _identifier(expected_guard)
                  and b['guard'] == expected_guard, 'field program / guard')
            if key in hashes:
                check(rc['sha256'] == hashes[key] and b['guard'] == tables['guard'], 'field / table ancestry')
            store.add(root, name, rc['sha256'])
            d = document(store.path(name), compressed=True)
            check(d['schema'] == 'compass.article-local-field/1' and (d['animal'],d['scene']) == key
                  and d['source_sha256'] == first['source_sha'] and d['selectors'] == first['selector']
                  and d['grid'] == first['grid'] and d['guard'] == b['guard']
                  and set(d['channels']) == set(units), name)
            for t, ch in d['channels'].items():
                u = units[t]
                check((ch['unit'],ch['labels'],ch['weights'],ch['method'],ch['mode']) ==
                      (u['unit'],u['label']['sha256'],u['model'],u['method'],u['mode']), name)
                ids = [o['id'] for o in ch['objects']]
                check(all(type(i) is int and i > 0 for i in ids) and len(ids) == len(set(ids))
                      and len(ids) == rc['counts'][t], name)
                u['field_record'] = name
                u['object_background'] = dict(numeric=sum((o.get('background') or {}).get('median') is not None
                                                           for o in ch['objects']),total=len(ids),source=name)
            guards.add(b['guard'])
            received.add(key)
            on_field(key, len(received))
        for f in directory.glob('*/*.receipt.json'):
            check(member(root, f.relative_to(root).as_posix()).is_file() and
                  f.with_name(f.name.removesuffix('.receipt.json')+'.gz').is_file(), 'incomplete field')
    return sorted(guards)


def extra_fields(root, store, fields, catalog_sha):
    directory = member(root,'extra-czi')
    addresses = {(u['source_sha'],identity(u['selector'])) for part in fields.values() for u in part.values()}
    rows = []
    seen = set()
    for f in sorted(directory.glob('*.intake.json')):
        name = f.relative_to(root).as_posix()
        store.add(root, name)
        czi = document(store.path(name))
        sha = czi['file']['content_sha256']
        check(czi['schema'] == 'czi-route.czi-import/1' and _identifier(sha), name)
        matches = list(member(root,'window-evidence').glob('*/'+sha+'.receipt.json'))
        check(len(matches)<=1, 'ambiguous extra CZI')
        wrows, animal = {}, None
        if matches:
            marker = matches[0].relative_to(root).as_posix()
            store.add(root, marker)
            rc = document(store.path(marker))
            b = rc['binding']
            check(b['source'] == sha and b['roster'] == catalog_sha and _identifier(b['program']), marker)
            name = marker.removesuffix('.receipt.json')+'.json'
            store.add(root, name, rc['sha256'])
            windows = document(store.path(name))
            animal = windows['animal']
            check(animal == matches[0].parent.name and animal in {a for a,_ in fields}
                  and windows['source'] == sha, name)
            wrows = {w['scene']:w for w in windows['rows']}
            check(len(wrows) == len(windows['rows']) == rc['scenes']
                  and set(wrows) == {s['scene_key'] for s in czi['scenes']}, 'windows roster')
        for s in czi['scenes']:
            sel = s['selectors']
            address = sha,identity(sel)
            check(s['source_sha256'] == sha and set(sel) >= {'H','S','T'} and
                  all(type(v) is int and v >= 0 for v in sel.values()) and address not in seen, 'extra address')
            seen.add(address)
            wr = wrows.get(s['scene_key'])
            state = 'WAIT_WINDOW'
            chosen, scores = [], {}
            if wr:
                check(wr['selectors'] == sel, 'extra selectors')
                window = wr.get('window') or {}
                if window.get('chosen') and wr['status'] == 'OBSERVED':
                    chosen = window['chosen']
                    check(window.get('method') == 'P03/0.7' and window['acquired_z'] == s['source_z']
                          and _indices(chosen) and len(chosen) == chosen[-1]-chosen[0]+1
                          and set(chosen) <= set(s['source_z']), 'extra window grid')
                    scores = {t:window['channels'][t]['chosen'] for t in TARGETS}
                    check(all(type(v) in (int,float) and isfinite(v) for v in scores.values()), 'extra suitability')
                    agrees = chosen == window.get('p03')
                    check(window.get('chosen_matches_p03') is agrees, 'P03 window conflict')
                    state = 'WINDOW_VERIFIED' if agrees else 'WINDOW_DISAGREES'
            overlap = address in addresses
            rows.append(dict(animal=animal, source=sha, scene=s['scene_key'], selectors=sel, overlap=overlap,
                             window=chosen, suitability=scores, state=state,
                             eligible=state == 'WINDOW_VERIFIED' and not overlap and s['state']=='METADATA_READY'))
    return rows
