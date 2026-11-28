"""Read only addressed F02/F03 field evidence. No masks or photons are regenerated."""
import csv
import gzip
import hashlib
from io import BytesIO, TextIOWrapper
from collections import defaultdict
from math import fsum, prod

from .analysis_contracts import require, verify_sealed
from .analysis_field_geometry import anchor_index
from .article_domain_field import _record_rows
from .article_domain_geometry import member as in_region, regions, weights
from .article_domain_math import DONORS, key
from .article_intake_io import JSON_LIMIT, document, loads, member
from .article_qc_native import enrich
from .article_qc_math import RULES, STATES, close, finite
from .core import file_hash, identity
from .experiment_raw_metadata import acquisition_fingerprint


def checked_bytes(path,digest):
    with path.open('rb') as stream:
        data=stream.read(JSON_LIMIT+1)
    require(len(data)<=JSON_LIMIT and hashlib.sha256(data).hexdigest()==digest,'ARTICLE_FIELD_CHECKSUM',
            'Контрольная сумма полевого результата изменилась.',file=path.name)
    return data


def field_document(path,digest):
    with gzip.GzipFile(fileobj=BytesIO(checked_bytes(path,digest))) as stream:
        body=stream.read(JSON_LIMIT+1)
    require(len(body)<=JSON_LIMIT,'ARTICLE_FIELD_RECORD')
    return loads(body)


def cohorts(root, source, index):
    out = {}
    for animal, project in source['projects'].items():
        ref = source['files']['datasets/'+project['numeric_id']+'/snapshot.json']
        path = member(root,ref['file'])
        snap = verify_sealed(loads(checked_bytes(path,ref['sha256'])))
        group = snap['summary']['cohorts']
        all_ids = set(group['ALL_EXPECTED']['scene_ids'])
        selected_ids = group.get('QC_SELECTED',{}).get('scene_ids',[])
        excluded_ids = group.get('EXPLICIT_EXCLUDE',{}).get('scene_ids',[])
        selected,excluded = set(selected_ids),set(excluded_ids)
        owner = snap.get('confirmed_QC') or {}
        require(all_ids=={k['scene'] for k in index if k['animal']==animal}
                and len(all_ids)==len(group['ALL_EXPECTED']['scene_ids']) and snap['id']==project['numeric_id']
                and snap['cohort_id']==project['cohort_id'], 'ARTICLE_COHORT')
        confirmed = snap.get('owner_acceptance') is True and bool(owner.get('actor') and owner.get('confirmed_at'))
        if confirmed:
            require(len(selected)==len(selected_ids) and len(excluded)==len(excluded_ids) and
                    selected<=all_ids and all_ids-selected==excluded and
                    owner.get('plan_id')==snap['source_plan_id'] and owner.get('roster_sha256')==identity(sorted(all_ids))
                    and (selected or owner.get('valid_empty') is True),'ARTICLE_COHORT')
        out[animal] = dict(all=sorted(all_ids),selected=sorted(selected) if confirmed else None,
                           cohort_id=snap['cohort_id'],plan_id=snap['source_plan_id'],environment=snap['environment'],
                           evidence=owner,snapshot=snap['id'])
    return out


def acquisition(directory, source, index):
    modes, hashes = {}, {}
    for animal, czi in sorted({(f['animal'],f['source']) for f in index}):
        name = f'window-evidence/{animal}/{czi}.json'
        path = member(directory,name)
        if not path.is_file():
            continue
        receipt = document(member(directory,name[:-5]+'.receipt.json'))
        digest = receipt['sha256']
        require(receipt['binding']['source']==czi and
                receipt['binding']['roster']==source['catalog_sha256'], 'ARTICLE_PHOTOMETRY_BINDING')
        window = loads(checked_bytes(path,digest))
        require((window['animal'],window['source'])==(animal,czi),'ARTICLE_PHOTOMETRY_BINDING')
        hashes[name] = digest
        for item in window['rows']:
            if item['status']!='OBSERVED':
                continue
            for target, info in item['photometry'].items():
                require(info.get('mode')==acquisition_fingerprint(info['family'],info['settings']),
                        'ARTICLE_ACQUISITION_FINGERPRINT')
                address = animal,item['scene'],target
                require(address not in modes,'ARTICLE_PHOTOMETRY_BINDING')
                modes[address] = dict(source=czi,selectors=item['selectors'],fingerprint=info.get('mode'),
                                      family=info.get('family'),settings=info.get('settings'),receipt=digest,
                                      core_z=item['window']['chosen'],producer=receipt['binding']['program'])
    return modes,hashes


def check_sources(directory, source, index):
    path = member(directory,'inputs.json')
    if not path.is_file():
        return None
    data = verify_sealed(document(path))
    require(data['id']==source['check']['intake'] and data.get('CHECK_used_for_selection') is False,
            'ARTICLE_CHECK_BINDING')
    roster = {(r['animal'],r['scene']):r['source'] for r in index}
    require(all(roster.get((r['animal'],r['scene']))==r['source_sha256'] for r in data['check']),
            'ARTICLE_CHECK_BINDING')
    return sorted({r['source_sha256'] for r in data['check']})


def margins(directory,source):
    rows = defaultdict(dict)
    path = member(directory,'margin-sensitivity/receipt.json')
    if not path.is_file():
        return rows,None
    rec = document(path)
    data = member(directory,'margin-sensitivity/objects.csv.gz')
    require(rec.get('state')=='COMPLETE' and rec.get('operator')=='2ad1b4bf7cb690d3c9d509d5e1546dd469757567a59b68c63fdd829ad7b30b45'
            and rec['input_domains']==source['files']['article-tables/field-domains.csv.gz']['sha256'], 'ARTICLE_MARGIN_BINDING')
    raw=BytesIO(checked_bytes(data,rec['files']['objects.csv.gz']))
    with TextIOWrapper(gzip.GzipFile(fileobj=raw),encoding='utf8',newline='') as stream:
        for row in csv.DictReader(stream):
            group = rows[row['animal'],row['scene'],row['target']]
            i = int(row['mask_id'])
            state = row['direct_LOW_MARGIN']
            require(i > 0 and i not in group and state in STATES and row['archived_LOW_MARGIN'] in STATES
                    and row['complete'] in ('True','False'), 'ARTICLE_MARGIN_BINDING')
            raw_value = row['logit_minus_threshold_median']
            try:
                value = float(raw_value) if raw_value else None
            except ValueError:
                require(False,'ARTICLE_MARGIN_BINDING')
            complete = row['complete']=='True'
            require(value is None or finite(value),'ARTICLE_MARGIN_BINDING')
            expected = 'UNKNOWN' if value is None or not complete else ('TRUE' if value < 0 else 'FALSE')
            require(state==expected,'ARTICLE_MARGIN_BINDING')
            group[i] = dict(key=row['key'], archived=row['archived_LOW_MARGIN'], state=state,
                            value=value, complete=complete, origin=row['origin'])
    return rows,dict(sha256=file_hash(path),data=rec['files']['objects.csv.gz'],definition=rec['definition'],
                     operator=rec['operator'],profile=rec['canonical_p16_train_readback'])


def donor_parts(record, geometry, target, rows, loader):
    """Integer labels are disjoint. Verify each partition against its F03 union."""
    import numpy as np
    donor = DONORS.get(target)
    out = {}
    if not donor:
        return out
    volumes = record['channels'][donor]['volumes']
    whole, inner = (volumes[k]['mask_um3'] for k in ('whole','inner'))
    outer = {i:max(0.,v-inner.get(i,0.)) for i,v in whole.items()}
    boxes = regions(geometry['grid'],geometry['frames'],target)
    common = {'D':whole}
    if common_box_matches(record,geometry,target):
        common.update(I=inner,E=outer,I_FRAME=inner)
    source = None
    for region,box in boxes.items():
        base = rows.get((target,region,'DONOR_UNION'),{}).get('V')
        if base is None:
            continue
        parts = common.get(region)
        if region=='IC_FRAME' and 'IC' in out:
            parts=out['IC']
        if parts is None and box and loader:
            if source is None:
                source = loader(target,donor)
            if source:
                labels,joint = source
                grid = geometry['grid']
                w = weights(grid,labels.shape,box,region)
                use = joint & (labels!=0) & (w>0)
                ids,inv = np.unique(labels[use],return_inverse=True)
                parts = dict(zip(map(str,ids),np.bincount(inv,weights=w[use])*prod(grid['spacing_zyx_um'])))
        if parts is not None and close(fsum(parts.values()),base):
            out[region] = {str(i):float(v) for i,v in parts.items()}
    return out


def common_box_matches(record,geometry,target):
    box=regions(geometry['grid'],geometry['frames'],target)['I']
    original=record['frames'].get('inner')
    return bool(box and original and all(all(abs(x-y)<1e-7 for x,y in zip(box[k],original[k]))
                                         for k in ('lower_xyz_um','upper_xyz_um')))


def verify_donor_anchors(objects, donor, donor_ids, grid, data, address):
    """Bind CORE anchor labels to acquired, jointly observed voxels when available."""
    if data is None:
        return
    labels, shared = data
    require(labels.shape == shared.shape == (len(grid['context_source_z']), *grid['shape_yx']),
            'ARTICLE_DONOR_ANCHOR_BINDING', 'Размер маски не совпадает с зарегистрированной опорой поля.', address=address)
    for obj in objects:
        if not obj['core']:
            continue
        idx = anchor_index(grid, obj['point'])
        if idx is None or not shared[idx]:
            obj['donor_evidence'] = 'OUTSIDE_SHARED_SUPPORT'
            continue
        value = int(labels[idx])
        saved = obj.get('at_anchor') or {}
        prior = saved.get(donor)
        require((value == 0 or value in donor_ids) and
                (prior is None or type(prior) is int and prior == value),
                'ARTICLE_DONOR_ANCHOR_BINDING', 'ID донорской маски в точке якоря расходится с полевой записью.',
                address=address, target_id=obj['id'],
                archived=prior, measured=value)
        if prior is None:
            obj['at_anchor'] = {**saved, donor:value}
        obj['donor_evidence'] = 'REGISTERED_MASK' if prior is not None else 'RECOVERED_FROM_MASK'


def normalize(record, geo, modes, margin_rows, loader=None, legacy=None, native=None):
    addr = geo['animal'],geo['scene']
    require(record['schema']=='compass.article-local-field/1' and
            (record['animal'],record['scene'],record['source_sha256'],record['selectors'],record['grid'])
            ==(*addr,geo['source'],geo['selectors'],geo['grid']) and set(record['channels'])==set(geo['units']),
            'ARTICLE_PHOTOMETRY_BINDING')
    rows = {key(r):r for r in geo['rows']}
    field = dict(mask_targets=geo['mask_targets'],animal=addr[0],scene=addr[1],project=geo['project'],source=geo['source'],
                 name=record.get('source_file'),selectors=geo['selectors'],channels={})
    for t,c in record['channels'].items():
        require(not c.get('native_verification') or c['native_verification'].get('sha256')==geo['source'],
                'ARTICLE_PHOTOMETRY_BINDING')
        require(c['unit']==geo['units'][t] and c['raw'].get('source_identity',geo['source'])==geo['source']
                and all(c['raw'].get(k) is None or c['raw'][k] is False for k in
                        ('raw_interpolated','source_Z_interpolated')),'ARTICLE_PHOTOMETRY_BINDING')
        vfull = record['frames']['whole']['volume_um3']
        donor = DONORS.get(t)
        shared = bool(donor and all(close(record['channels'][k]['volumes']['whole']['volume_um3'],vfull)
                                    for k in (t,donor)))
        supplied = _record_rows(record,geo['grid'],t,geo['frames'],False,shared_donor=shared)
        common_geometry=common_box_matches(record,geo,t)
        for k,r in supplied.items():
            if k[1] in ('I','E','I_FRAME') and not common_geometry:
                continue
            if geo.get('tissue') and k[2] in ('TISSUE','TISSUE_MATCHED_GEOMETRY'):
                continue
            orig = rows[k]
            if orig['V'] is not None and r['V'] is not None:
                require(close(orig['V'],r['V']) and
                        (orig['N'] is None or r['N'] is None or orig['N']==r['N']), 'ARTICLE_QC_DOMAIN')
            if orig['ids'] is None and r['ids'] is not None:
                rows[k] = r
        if shared and geo['frames'].get(donor):
            k=t,'D','DONOR_FRAME'
            historic=rows.get(k,{})
            if historic.get('ids') is None and historic.get('N') is not None:
                ids=[o['id'] for o in c['objects'] if o['core'] and in_region({'anchor':o['point']},geo['frames'][donor],'D')]
                require(len(ids)==historic['N'],'ARTICLE_QC_DOMAIN')
                rows[k]=dict(historic,ids=ids)
        mode = modes.get((*addr,t))
        if mode:
            require(mode['source']==geo['source'] and mode['selectors']==geo['selectors'] and
                    mode['core_z']==geo['core_source_z'],'ARTICLE_PHOTOMETRY_BINDING')
        direct = margin_rows.get((*addr,t),{})
        objects = []
        for o in c['objects']:
            require(type(o['id']) is int and o['id']>0 and set(o['rules'])>=set(RULES) and
                    all(o['rules'][r] in STATES for r in RULES), 'ARTICLE_QC_STATE')
            require(o.get('at_anchor') is None or isinstance(o['at_anchor'],dict),'ARTICLE_FIELD_RECORD')
            z = o.get('z')
            require(z is None or all(type(i) is int and i in geo['context_source_z'] for i in z),'ARTICLE_QC_Z')
            obj = {k:o.get(k) for k in ('id','key','point','core','complete','z','rules','at_anchor','q_raw','q_net',
                                         'contrast','digital_endpoint_fraction','background','original_background',
                                         'core_raw','q_raw_common','detector_saturation_fraction','endpoint_reason')}
            obj['morphology'] = {k:o.get(k) for k in ('volume_um3','axis_ratio_L1_L2','axis_ratio_L2_L3',
                                                      'bbox_extent','sphericity','surface_method','axis_definition')}
            old=(legacy or {}).get((*addr,t,o['id']))
            if old:
                require(old['key']==o['key'] and old['source']==geo['source'],'ARTICLE_PHOTOMETRY_BINDING')
                require(obj['q_raw_common'] in (None,old['value']),'ARTICLE_PHOTOMETRY_BINDING')
                obj['q_raw_common']=old['value']
                obj['q_raw_common_evidence']=old['receipt']
            obj['background'] = obj['background'] or {}
            enrich(obj,(native or {}).get((*addr,t,o['id'])))
            bg = obj['background']
            if finite(obj['q_net']):
                require(bg.get('state')=='OBSERVED' and finite(obj['q_raw']) and finite(bg.get('median')) and
                        close(obj['q_net'],obj['q_raw']-bg['median']), 'ARTICLE_BACKGROUND_BINDING')
            if o['id'] in direct:
                m = direct[o['id']]
                require(m['key']==o['key'] and m['archived']==o['rules']['LOW_MARGIN'] and
                        m['complete']==(o.get('complete') is True),'ARTICLE_MARGIN_BINDING')
                obj['direct_margin'] = m
            objects.append(obj)
        ids = {o['id'] for o in objects}
        require(len(ids)==len(objects) and set(direct)<=ids, 'ARTICLE_QC_IDS')
        domains = {}
        for (target,z,d),r in rows.items():
            if target==t:
                require(r['ids'] is None or set(r['ids'])<=ids, 'ARTICLE_QC_IDS')
                domains[z+'|'+d] = {k:r[k] for k in ('ids','V','status')}
        w = c['raw'].get('whole_core') or {}
        if donor and loader:
            donor_ids = {o['id'] for o in record['channels'][donor]['objects']}
            verify_donor_anchors(objects,donor,donor_ids,geo['grid'],loader(t,donor),(*addr,t))
        field['channels'][t] = dict(objects=objects,domains=domains, donor_volumes=donor_parts(record,geo,t,rows,loader),
             window=w,raw_state=c['raw'].get('state'),raw_reason=c['raw'].get('reason'),weights=c['weights'],labels=c['labels'],unit=c['unit'],
             acquisition=mode, archived_mode=c.get('acquisition_mode'),source_identity=geo['source'])
    return field

def legacy_common(root,source,boundary):
    name='catalog/old-pair/objects.jsonl.gz'
    ref=source['files'].get(name)
    out={}
    if ref:
        from .article_intake_io import loads
        with gzip.open(member(root,ref['file']),'rt') as stream:
            for i,line in enumerate(stream):
                if i%1024==0:
                    boundary()
                r=loads(line)
                value=r.get('values',{}).get('q_raw_common')
                if finite(value):
                    address=r['animal'],r['scene'],r['target'],r['object_id']
                    require(address not in out,'ARTICLE_QC_IDS')
                    out[address]=dict(value=value,key=r['key'],source=r['native_source_sha'],receipt=ref['sha256'])
    return out
