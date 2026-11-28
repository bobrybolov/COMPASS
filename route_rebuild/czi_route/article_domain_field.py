"""Merge measured field geometry with compatible, positively identified producer contributions."""
from math import isclose, prod

import numpy as np

from . import analysis_domains as D, analysis_field_geometry as F
from .analysis_contracts import require
from .article_domain_geometry import acquisition_frame, core_box, depth, measure, member, pair_result, regions
from .article_domain_math import DONORS, check_partition, key, row
from .article_domain_sources import archived_rows, tissue_map
from .core import TARGETS
from .experiment_measurement_math import remainder


def _same(v,w):
    return isclose(v,w,rel_tol=2e-9,abs_tol=2e-5)


def _frame(box,core):
    if box is None:
        return None
    a,b=np.asarray(box['lower_xyz_um']),np.asarray(box['upper_xyz_um'])
    require(a.shape==b.shape==(3,) and np.isfinite([a,b]).all(),'ARTICLE_FRAME')
    return D.intersect([core,box])


def _shared_core(a,b,units,channels,archive,record,grid):
    """Per-channel margins can be combined only on one confirmed observation support."""
    if b not in units:
        return False
    sa,sb=units[a].get('support'),units[b].get('support')
    if sa and sa==sb:
        return True
    full=depth(grid)*prod(grid['shape_yx'])*prod(grid['spacing_zyx_um'][1:])
    def observed(t):
        if record:
            return record['channels'][t]['volumes']['whole']['volume_um3']
        return archive.get((t,'D','GEOMETRY'),{}).get('V')
    if all(v is not None and _same(v,full) for v in (observed(a),observed(b))):
        return True
    x,y=channels[a].observed,channels[b].observed
    return x is not None and y is not None and all(np.array_equal(x[i],y[i])
        for i,z in enumerate(grid['context_source_z']) if z in grid['core_source_z'])


def _record_rows(record,grid,t,frames,depth_model,*,shared_donor):
    """A producer field may arrive with object IDs and volumes even without label bytes."""
    saved=record['channels'][t]
    h=depth(grid)
    boxes=regions(grid,frames,t)
    out={}
    d=DONORS.get(t)
    def val(c,z,mask):
        volumes=c['volumes']
        def get(k):
            v=volumes[k]
            return sum(v['mask_um3'].values()) if mask else v['volume_um3']
        return get('whole') if z=='D' else get('inner') if z in ('I','I_FRAME') else get('whole')-get('inner')
    for z,box in boxes.items():
        if box is None:
            continue
        inside=[o for o in saved['objects'] if o['core'] and member(dict(anchor=o['point']),box,z)]
        def add(domain,chosen,v,h_used):
            ids=[o['id'] for o in chosen] if chosen is not None else None
            full=[o['id'] for o in chosen if o['complete']] if chosen is not None and all(
                o['complete'] is not None for o in chosen) else None
            r=row(t,z,domain,len(ids) if ids is not None else None,v,len(full) if full is not None else None,
                  h_used,ids=ids,complete_ids=full,source='F02_FIELD_IDS',reason='FIELD_IDS_MISSING',depth_model=depth_model)
            out[key(r)]=r
        own=z in ('IC','EC','IC_FRAME')
        standalone=z.endswith('_FRAME')
        hz=depth(grid,box) if standalone else h
        if own:
            # A complete measured CORE equals its maximal rectangular volume.
            # Nonrectangular coverage cannot be inferred inside an unmeasured channel frame.
            core_vol=record['frames']['whole']['volume_um3']
            if not _same(saved['volumes']['whole']['volume_um3'],core_vol):
                continue
            v=core_vol-box['volume_um3'] if z=='EC' else box['volume_um3']
        else:
            v=val(saved,z,False)
        add('GEOMETRY',inside,max(0.,v),hz)
        if not own:
            if d and shared_donor:
                donor_v=val(record['channels'][d],z,True)
                bindings=[o.get('at_anchor') for o in inside]
                require(all(b is None or isinstance(b,dict) for b in bindings),'ARTICLE_FIELD_RECORD')
                memberships=[b.get(d) if b is not None else None for b in bindings]
                chosen=[o for o,mask_id in zip(inside,memberships) if mask_id>0] if all(
                    type(mask_id) is int and mask_id>=0 for mask_id in memberships) else None
                add('DONOR_UNION',chosen,max(0.,donor_v),hz)
                add('HISTORICAL_RESIDUAL',inside,max(0.,v-donor_v),hz)
            if saved.get('tissue') is not None:
                tissue={'volumes':saved['tissue']}
                chosen=[o for o in inside if o['tissue']] if all(type(o.get('tissue')) is bool for o in inside) else None
                add('TISSUE',chosen,max(0.,val(tissue,z,False)),hz)
                if chosen is not None:
                    add('TISSUE_MATCHED_GEOMETRY',inside,max(0.,v),hz)
    return out


def field(inputs,address,guard,tissues,depth_model=True):
    units=inputs.units[address]
    record,old,saved=inputs.evidence(address)
    first=next(iter(units.values()))
    grid=first['grid']
    channels={t:inputs.channel(units[t]) for t in TARGETS if t in units}
    core=core_box(grid)
    frames={}
    for t,c in channels.items():
        computed=acquisition_frame(units[t],guard)
        archived=record['frames']['channel'][t] if record else None
        if archived and computed:
            require(all(np.allclose(archived[k],computed[k],rtol=0,atol=1e-7)
                        for k in ('lower_xyz_um','upper_xyz_um')),'ARTICLE_GUARD_CHANGED')
        frames[t]=_frame(computed or archived,core)
    tissue=tissue_map(tissues.get((first['project_id'],first['scene'])),first)
    archive=archived_rows(inputs.tables.get(address,()),grid,depth_model)
    for t,u in units.items():
        native=inputs.native_core.get(u['unit'])
        if native and native.get('V') is not None and native.get('N_anchor') is not None:
            n=native['N_anchor']
            require(int(n)==n and n>=0,'ARTICLE_COUNT')
            r=row(t,'D','GEOMETRY',int(n),native['V'],None,depth(grid),source='DATASET_CORE_ANCHORS')
            archive.setdefault(key(r),r)
    if tissue is not None:
        # An independently recorded maximal CORE exposure can provide exactly those planes.
        # For absent labels, completeness still comes from the recorded object evidence.
        full=depth(grid)*prod(grid['shape_yx'])*prod(grid['spacing_zyx_um'][1:])
        for t,c in channels.items():
            proof=archive.get((t,'D','GEOMETRY'))
            if c.observed is None and c.labels is None and proof and proof['V'] is not None and _same(proof['V'],full):
                core_mask=np.zeros((len(grid['context_source_z']),*grid['shape_yx']),bool)
                core_mask[np.isin(grid['context_source_z'],grid['core_source_z'])]=True
                c.observed=core_mask
    rows,objects,pairs=measure(channels,frames,saved,tissue=tissue,depth_model=depth_model)
    same_support={}
    def shared(a,b):
        if (a,b) not in same_support:
            same_support[a,b]=_shared_core(a,b,units,channels,archive,record,grid)
        return same_support[a,b]
    if record:
        for t in channels:
            archive.update(_record_rows(record,grid,t,frames,depth_model,shared_donor=shared(t,DONORS.get(t))))
        for i,p in enumerate(pairs):
            if p['region']!='D' or p['rows'] is not None:
                continue
            a,b=p['a'],p['b']
            overlap=record['overlaps'].get(a+'|'+b)
            if overlap is not None and shared(a,b):
                def margin(t):
                    return {int(k):v for k,v in record['channels'][t]['volumes']['whole']['mask_um3'].items() if v>0}
                pairs[i]=pair_result(a,b,'D',margin(a),margin(b),
                                     [(x,y,n*prod(grid['spacing_zyx_um'])) for x,y,n in overlap])
    compared=0
    differences=[]
    for k,known in archive.items():
        current=rows[k]
        if current['V'] is not None and current['N'] is not None:
            if known['N'] is not None and known['V'] is not None:
                compared+=1
                if current['N']!=known['N'] or not _same(current['V'],known['V']) or (known['complete'] is not None and current['complete']!=known['complete']):
                    differences.append(dict(key=list(k),observed=[current['N'],current['V'],current['complete']],
                        archived=[known['N'],known['V'],known['complete']]))
        elif known['V'] is not None and (known['N'] is not None or current['V'] is None):
            rows[k]=known
    # Reconstitute archive ID lists only where their count, frame and source prove the same selection.
    # An authenticated full CORE exposure equal to its physical maximum establishes
    # the observed CORE of this field. It supplies no assertion about the halo.
    core_volume=depth(grid)*prod(grid['shape_yx'])*prod(grid['spacing_zyx_um'][1:])
    for t in channels:
        whole=rows[t,'D','GEOMETRY']
        if whole['V'] is None or not _same(whole['V'],core_volume):
            continue
        for z,box in regions(grid,frames,t).items():
            r=rows[t,z,'GEOMETRY']
            if not box or r['N'] is not None:
                continue
            hz=depth(grid,box) if z.endswith('_FRAME') else depth(grid)
            vol=(depth(grid,box) or 0.)*prod(max(0.,hi-lo) for lo,hi in zip(box['lower_xyz_um'][:2],box['upper_xyz_um'][:2]))
            if z in ('E','EC'):
                vol=max(0.,core_volume-vol)
            obs=saved.get(t)
            chosen=None if obs is None else [o for o in obs if F.anchor_index(grid,o['anchor']) is not None
                                                and member(o,box,z)]
            ids=None if chosen is None else [o['id'] for o in chosen]
            full=[o['id'] for o in chosen if o['complete']] if chosen is not None and all(
                o['complete'] is not None for o in chosen) else None
            r=row(t,z,'GEOMETRY',None if ids is None else len(ids),vol,None if full is None else len(full),hz,
                  ids=ids,complete_ids=full,reason='FIELD_IDS_MISSING',source='VERIFIED_CORE_EXPOSURE')
            rows[key(r)]=r
    # The historical denominator is V minus donor occupancy; its numerator is all
    # target anchors on the shared observation. The archived producer verified joint support.
    for k,m in archive.items():
        t,z,d=k
        if (d!='DONOR_UNION' or m['V'] is None or rows[t,z,'HISTORICAL_RESIDUAL']['N'] is not None
                or not shared(t,DONORS.get(t))):
            continue
        geo=archive.get((t,z,'GEOMETRY'))
        if geo is not None and geo['V'] is not None:
            remaining,reason=remainder(geo['V'],m['V'])
            require(remaining is not None,'ARTICLE_PAIR_VOLUME',reason=reason)
            residual=row(t,z,'HISTORICAL_RESIDUAL',geo['N'],remaining,geo['complete'],
                         geo['h_um'],source='F02_PAIRED_RESIDUAL',depth_model=depth_model)
            rows[key(residual)]=residual
    previous=[]
    for t,entry in old.items():
        if entry is None:
            continue
        pin=inputs.old_pins[first['animal']]['p10']
        require(not inputs.result['tables'] or pin==inputs.result['tables']['guard'],'ARTICLE_GUARD_CHANGED')
        historic=_frame(entry['frame'],core)
        common=rows[t,'I','GEOMETRY']
        if common['V'] is not None:
            require(_same(common['V'],entry['volume_um3']),'ARTICLE_ARCHIVE_FRAME')
        own=rows[t,'IC_FRAME','GEOMETRY']
        if own['V'] is not None:
            require(_same(own['V'],entry['channel_frame_um3']),'ARTICLE_ARCHIVE_FRAME')
        previous.append(dict(target=t,source='ARCHIVED_CHANNEL_GUARD_COMPLETE_IDS',guard=pin,
            frame_um3=entry['channel_frame_um3'],common_um3=entry['volume_um3'],core_um3=entry['CORE_um3'],
            channel_guard_ids=entry['recorded_p10_ids'],scalar_ids=entry['recorded_scalar_ids']))
        for z in ('D','I','E','I_FRAME'):
            r=rows[t,z,'GEOMETRY']
            if r['N'] is None:
                continue
            selected=[o for o in saved[t] if F.anchor_index(grid,o['anchor']) is not None and
                      member(o,core if z=='D' else historic,z)]
            ids=[o['id'] for o in selected]
            complete=[o['id'] for o in selected if o['complete']]
            compared+=1
            if len(ids)!=r['N'] or len(complete)!=r['complete']:
                differences.append(dict(key=[t,z,'ARCHIVED_BBOX_IDS'],observed=[r['N'],r['complete']],
                                        archived=[len(ids),len(complete)]))
            elif r['ids'] is None:
                r.update(ids=ids,complete_ids=complete,source='F02_TABLE_AND_ARCHIVED_IDS')
    if tissue is not None and np.all(tissue):
        for geo in list(rows.values()):
            if geo['domain']=='GEOMETRY':
                replacement=row(geo['target'],geo['region'],'TISSUE',geo['N'],geo['V'],geo['complete'],geo['h_um'],
                                ids=geo['ids'],complete_ids=geo['complete_ids'],source='REGISTERED_WHOLE_TISSUE',
                                reason=geo['status'],depth_model=depth_model)
                rows[key(replacement)]=replacement
    for k,m in list(rows.items()):
        t,z,d=k
        if d=='TISSUE' and m['V'] is not None and m['N'] is not None:
            rows[t,z,'TISSUE_MATCHED_GEOMETRY']={**rows[t,z,'GEOMETRY'],'domain':'TISSUE_MATCHED_GEOMETRY'}
    check_partition(rows)
    return dict(animal=first['animal'],project=first['project_id'],scene=first['scene'],source=first['source_sha'],
        selectors=first['selector'],units={t:u['unit'] for t,u in units.items()},grid=grid,
        acquired_source_z=first['capture']['source_z'],context_source_z=grid['context_source_z'],core_source_z=grid['core_source_z'],
        centre_span_um=(grid['core_source_z'][-1]-grid['core_source_z'][0])*grid['spacing_zyx_um'][0],
        h_um=depth(grid),frames=frames,objects=objects,pairs=pairs,rows=list(rows.values()),legacy=previous,
        source_field=first.get('table_field_sha256'),guard=guard['id'] if guard else record['guard'] if record else
        (inputs.result['tables'] or {}).get('guard'),tissue=(tissues.get((first['project_id'],first['scene'])) or {}).get('sha256'),
        mask_targets=[t for t,c in channels.items() if c.labels is not None],compared=compared,differences=differences,
        overlap_policy='FIELD_EXPOSURES_UNKNOWN_SPATIAL_OVERLAP')
