#!/usr/bin/env python3
"""Re-measure the frozen local and fixed-100 CHECK predictions on their GT grid."""
import argparse
from collections import Counter
from itertools import combinations
import hashlib
import json
import math
import os
from pathlib import Path
import signal
from tempfile import TemporaryDirectory
import time

import numpy as np

from czi_route import analysis_domains as domains
from czi_route import analysis_field_geometry as field_geometry
from czi_route import analysis_geometry as morphology
from czi_route import article_yx_check as check
from czi_route import xy_experiment_roster as roster
from czi_route import xy_experiment_selection as selection
from czi_route.core import MODEL_SHA256, TARGETS, atomic_json, file_hash
from czi_route.experiment_check_density import _acquired_grid
from czi_route.learning_assembly import SCHEMA, assemble
from czi_route.learning_channel_worker import writer
from czi_route.learning_check_metrics import evaluate
from czi_route.measurement_guard import point_inside, validate_reference
from czi_route.remote_contracts import digest, read_json, require
from czi_route.server.resources import admit
from czi_route.server.xy_volume_preflight import require_cpu_qualification


INTAKE = 'b4a51e110d9b1db2a02299667cd4e1e37bfb5b82ff94621461b6b787033b8a78'
PRIOR_REPORT = '7f4a4c11e9d4a244368eccf798950401bed6725989717fd6221c24c0de1a758e'
GUARD = '96a36bc23f898c9cf3f1fcc2e0d44ef4641d90d73024d83b686e75b35bd0b047'
TH, NEUN, DAPI = TARGETS
BRANCHES = ('GT', 'LOCAL', 'COMMON')
DOMAINS = ('FULL_9Z', 'P10')
DIRECTIONS = ((TH, NEUN), (NEUN, TH), (DAPI, TH), (DAPI, NEUN))


def ensure(condition, detail):
    require(bool(condition), 'BIOLOGY_CHECK', detail)


def close(a, b):
    return math.isclose(a, b, rel_tol=2e-10, abs_tol=1e-7)


def raw_hash(labels):
    return hashlib.sha256(labels.astype('<u4', copy=False).tobytes()).hexdigest()


def quotient(n, v):
    return n / v if v > 0 else None


def second(values):
    return float(np.partition(values, -2)[-2]) if len(values) > 1 else 0.0


def overlap_table(a, b):
    """Compact original IDs, retaining all nonzero instances, including isolated IDs."""
    aa, ca = np.unique(a[a > 0], return_counts=True)
    bb, cb = np.unique(b[b > 0], return_counts=True)
    hit = (a > 0) & (b > 0)
    if len(aa) and len(bb):
        code = np.searchsorted(aa, a[hit]) * len(bb) + np.searchsorted(bb, b[hit])
        table = np.bincount(code, minlength=len(aa) * len(bb)).reshape(len(aa), len(bb))
    else:
        table = np.zeros((len(aa), len(bb)), dtype=np.int64)
    ensure(np.all(table.sum(axis=1) <= ca) and np.all(table.sum(axis=0) <= cb), 'Overlap exceeds object volume.')
    return aa, bb, ca, cb, table


def soma_call(matrix, index):
    row = matrix[index]
    if not len(row) or float(row.max()) == 0:
        return 'zero', None, 0.0
    j = int(np.argmax(row))
    best = float(row[j])
    if best < .30:
        return 'weak', None, best
    if int(np.argmax(matrix[:, j])) != index or best - max(second(row), second(matrix[:, j])) < .10:
        return 'ambiguous', None, best
    return 'qualified', j, best


def nucleus_call(row, partner_ids, at_anchor):
    if not len(row) or float(row.max()) == 0:
        return 'zero', None, 0.0
    j = int(np.argmax(row))
    best = float(row[j])
    if best < .50 or int(partner_ids[j]) != at_anchor:
        return 'weak', None, best
    if best - second(row) < .10:
        return 'ambiguous', None, best
    return 'qualified', j, best


def anchor_value(point, labels, grid):
    index = field_geometry.anchor_index(grid, point)
    ensure(index is not None, 'Anchor outside the acquired CHECK grid.')
    return int(labels[index])


def relation_calls(masks, objects, grid):
    """Preserve the article's directional association and enclosure predicates."""
    pairs = {}
    for a, b in ((TH, NEUN), (DAPI, TH), (DAPI, NEUN)):
        aid, bid, av, bv, overlap = overlap_table(masks[a], masks[b])
        if a == TH:
            iou = overlap / (av[:, None] + bv[None, :] - overlap)
            inputs = ((a, b, aid, bid, iou), (b, a, bid, aid, iou.T))
        else:
            inputs = ((a, b, aid, bid, overlap / av[:, None]),)
        for target, donor, ids, partners, matrix in inputs:
            rows = []
            for i, value in enumerate(ids):
                value = int(value)
                if target == DAPI:
                    at = anchor_value(objects[target][value]['anchor_xyz_um'], masks[donor], grid)
                    state, partner, score = nucleus_call(matrix[i], partners, at)
                else:
                    state, partner, score = soma_call(matrix, i)
                rows.append(dict(anchor_id=value, state=state,
                                 partner_id=int(partners[partner]) if partner is not None else None,
                                 score=score))
            pairs[target + '|' + donor] = rows
    return pairs


def selected_calls(calls, eligible):
    result = {a + '|' + b: [r for r in calls[a + '|' + b] if r['anchor_id'] in eligible[a]]
              for a, b in DIRECTIONS}
    for a, b in DIRECTIONS:
        ensure(len(result[a + '|' + b]) == len(eligible[a]), 'Correspondence roster differs from anchor roster.')
    th = {r['anchor_id']: r['state'] for r in result[DAPI + '|' + TH]}
    neun = {r['anchor_id']: r['state'] for r in result[DAPI + '|' + NEUN]}
    zero_both = []
    categories = {}
    for label in sorted(eligible[DAPI]):
        a, b = th[label], neun[label]
        category = ('zero_both' if a == b == 'zero' else
                    'qualified_both' if a == b == 'qualified' else
                    'qualified_only_TH' if a == 'qualified' else
                    'qualified_only_NeuN' if b == 'qualified' else
                    'neither_qualified_but_overlap')
        if category == 'zero_both':
            zero_both.append(label)
        categories[str(label)] = category
    return result, zero_both, categories


def edge_scores(reference, prediction, maps):
    result = {}
    for a, b in DIRECTIONS:
        name = a + '|' + b
        gt = {(r['anchor_id'], r['partner_id']) for r in reference['associations'][name] if r['state'] == 'qualified'}
        pred = [(r['anchor_id'], r['partner_id']) for r in prediction['associations'][name] if r['state'] == 'qualified']
        mapped = {(maps[a][i], maps[b][j]) for i, j in pred if i in maps[a] and j in maps[b]}
        tp = len(gt & mapped)
        result[name] = dict(TP=tp, FP=len(pred)-tp, FN=len(gt)-tp, GT=len(gt), predicted=len(pred))
    gt = set(reference['DAPI_zero_both'])
    pred = prediction['DAPI_zero_both']
    mapped = {maps[DAPI][i] for i in pred if i in maps[DAPI]}
    tp = len(gt & mapped)
    result['DAPI_zero_both'] = dict(TP=tp, FP=len(pred)-tp, FN=len(gt)-tp, GT=len(gt), predicted=len(pred))
    return result


def objects_for(prepared, masks, support, grid, common):
    result = {}
    for t in TARGETS:
        geom, summary = morphology.measure(masks[t], support[t], grid)
        by_id = {r['id']: r for r in prepared.records[t]}
        ensure(set(by_id) == {r['id'] for r in geom}, 'Geometry object roster differs.')
        out = {}
        for r in geom:
            row = by_id[r['id']]
            c = r['context']
            ensure(r['observed_complete'] == row['observed_complete']
                   and np.allclose(c['anchor_xyz_um'], row['context']['anchor_xyz_um'], rtol=0, atol=1e-8),
                   'Morphometric anchor or completeness differs from P10.')
            full = bool(row['anchor_in_core'])
            guard = bool(row['guard']['eligible'] and full and point_inside(row['context']['anchor_xyz_um'], common))
            out[r['id']] = dict(id=r['id'], anchor_xyz_um=row['context']['anchor_xyz_um'],
                                complete=r['observed_complete'], full_anchor=full, P10=guard,
                                volume_um3=c['volume_um3'], equivalent_diameter_um=c['equivalent_diameter_um'],
                                axis_ratio_L1_L2=c['axis_ratio_L1_L2'], axis_ratio_L2_L3=c['axis_ratio_L2_L3'],
                                bbox_extent=c['bbox_extent'], occupied_Z=len(c['occupied_source_z']),
                                sphericity=r['surface']['sphericity'], surface_reason=r['surface'].get('reason'),
                                components_6=r['QC_components_6'])
        ensure(close(sum(r['volume_um3'] for r in out.values()), summary['V_mask_core_um3']),
               'Sum of individual voxel volumes differs from union volume.')
        result[t] = out
    return result


def measure_branch(masks, gt, support, grid, frame, prepared, common, domain_weights):
    objects = objects_for(prepared, masks, support, grid, common)
    calls = relation_calls(masks, objects, grid)
    out = {}
    voxel = float(np.prod(grid['spacing_zyx_um']))
    for domain, weights in domain_weights.items():
        eligible = {t: {i for i, o in objects[t].items() if o['P10' if domain == 'P10' else 'full_anchor']}
                    for t in TARGETS}
        channels = {}
        for t in TARGETS:
            mask, ref = masks[t] > 0, gt[t] > 0
            vm = float(weights[mask].sum() * voxel)
            vg = float(weights[ref].sum() * voxel)
            overlap = float(weights[mask & ref].sum() * voxel)
            ensure(overlap <= min(vm, vg) + 1e-7, 'Foreground intersection exceeds foreground volume.')
            channels[t] = dict(N=len(eligible[t]), eligible_ids=sorted(eligible[t]),
                               mask_um3=vm, mask_GT_um3=vg, mask_intersection_GT_um3=overlap,
                               foreground_dice_to_GT=quotient(2*overlap, vm+vg),
                               complete_N=sum(objects[t][i]['complete'] for i in eligible[t]))
        association, zero_both, categories = selected_calls(calls, eligible)
        directly_zero = eligible[DAPI] - set(map(int, np.unique(masks[DAPI][(masks[TH] > 0) | (masks[NEUN] > 0)])))
        ensure(set(zero_both) == directly_zero, 'DAPI zero-overlap classification failed independent binary test.')
        intersections = {}
        for a, b in combinations(TARGETS, 2):
            cut = float(weights[(masks[a] > 0) & (masks[b] > 0)].sum() * voxel)
            va, vb = channels[a]['mask_um3'], channels[b]['mask_um3']
            ensure(cut <= min(va, vb) + 1e-7, 'Cross-channel overlap exceeds donor or target volume.')
            intersections[a+'|'+b] = dict(intersection_um3=cut, union_um3=va+vb-cut,
                                           IoU=quotient(cut, va+vb-cut))
        conditional = {}
        for a, b in ((TH, NEUN), (NEUN, DAPI)):
            hits = [i for i in sorted(eligible[a])
                    if anchor_value(objects[a][i]['anchor_xyz_um'], masks[b], grid) > 0]
            v = channels[b]['mask_um3']
            ensure(v > 0 or not hits, 'Nonzero anchor count in an empty donor domain.')
            conditional[a+'|'+b] = dict(N=len(hits), target_N=len(eligible[a]), donor_um3=v,
                                         density_mm3=quotient(len(hits)*1e9, v), anchor_ids=hits)
        out[domain] = dict(channels=channels, intersections=intersections, conditional=conditional,
                           associations=association, DAPI_zero_both=zero_both, DAPI_categories=categories)
    for t in TARGETS:
        ensure(out['P10']['channels'][t]['mask_um3'] <= out['FULL_9Z']['channels'][t]['mask_um3'] + 1e-7,
               'P10 foreground volume exceeds whole window.')
    return dict(objects={t: list(o.values()) for t, o in objects.items()}, domains=out)


def make_prepared(rows, masks, support, grid, guard):
    channels = {t: field_geometry.Channel(
        dict(project_id=r['project_id'], scene_id=r['scene_id'], source_file_id=r['czi_sha256'],
             target=t, unit_key=r['check_field']+'-'+t, grid=grid,
             native=dict(registration='VERIFIED_SAME_SOURCE_SCENE_AXES',
                         spacing_zyx_um=r['native_pitch'][t], coordinate_error_xyz_um=[0.,0.,0.])),
        support[t], masks[t]) for t, r in rows.items()}
    prepared = field_geometry.prepare(channels, guard)
    ensure(prepared.registered and prepared.edges is not None, 'CHECK channels are not on a shared registered grid.')
    common = domains.intersect([prepared.guards[t]['frame'] for t in TARGETS])
    ensure(not common['empty'] and common['volume_um3'] > 0, 'Empty P10.')
    return prepared, common


def authority_for(rep, target):
    train = rep['binding']['roster']
    return dict(schema=SCHEMA, experiment_id=train['experiment_id'], allowed_project_ids=sorted(train['members']),
                profiles={target: selection.materialize(rep)},
                calibration_sources=[dict(id=f['source_id'], native_identity=f['native_identity'], target=target)
                                     for f in train['fields']],
                base_root_sha256=MODEL_SHA256, selection_sha256=rep['sha256'], CHECK_selection=False,
                scientific_qualification=False)


def parity(metric, archived, gt_p10, pred_p10, volume, full_volume):
    ensure(check.counts(metric) == archived['volume'] and metric['N_GT'] == archived['N_GT']
           and metric['N_pred'] == archived['N_pred'] and metric['split_candidates'] == archived['split']
           and metric['merge_candidates'] == archived['merge'], 'Replayed 3D AP, count or topology differs.')
    ensure(gt_p10 == archived['P10_N_GT'] and pred_p10 == archived['P10_N_pred']
           and close(volume, archived['P10_volume_um3']) and close(full_volume, archived['volume_um3']),
           'Replayed P10 count or physical volume differs.')


def self_test():
    a = np.array([0, 7, 7, 91, 0, 91], np.uint32).reshape(1, 2, 3)
    b = np.array([8, 8, 0, 13, 0, 13], np.uint32).reshape(a.shape)
    ids, other, counts, other_counts, matrix = overlap_table(a, b)
    ensure(ids.tolist() == [7, 91] and other.tolist() == [8, 13] and
           counts.tolist() == other_counts.tolist() == [2,2] and matrix.tolist() == [[1,0],[0,2]], 'Sparse-ID overlap fixture.')
    ensure(overlap_table(a, np.zeros_like(a))[-1].shape == (2,0), 'Empty donor fixture.')
    ensure(soma_call(np.array([[.45,.05],[.09,.6]]),0)[:2] == ('qualified',0), 'Soma reciprocal match fixture.')
    ensure(soma_call(np.array([[.45,.4],[.09,.6]]),0)[0] == 'ambiguous', 'Soma rival fixture.')
    ensure(soma_call(np.array([[.29]]),0)[0] == 'weak', 'Soma threshold fixture.')
    ensure(nucleus_call(np.array([.5]),np.array([8]),8)[:2] == ('qualified',0), 'Nucleus threshold fixture.')
    ensure(nucleus_call(np.array([.8]),np.array([8]),0)[0] == 'weak', 'Nucleus anchor fixture.')
    grid = _acquired_grid(dict(shape_zyx=[3,5,7], spacing_zyx_um=[2.5,.2,.3], source_z=[2,3,4]))
    labels = np.zeros((3,5,7),np.uint32)
    labels[1,2,3] = 41
    geom, s = morphology.measure(labels,np.ones_like(labels,bool),grid,max_mesh_voxels=0)
    ensure(len(geom)==1 and geom[0]['observed_complete'] and close(geom[0]['context']['volume_um3'],.15)
           and close(geom[0]['context']['bbox_extent'],1) and close(s['V_mask_core_um3'],.15), 'Anisotropic geometry fixture.')
    box = dict(lower_xyz_um=[.95,.4,7.5],upper_xyz_um=[1.10,.6,10.])
    w = domains.weights(grid,labels.shape,box)
    ensure(close(w[1,2,3],.5) and close(w.sum()*.15,.075), 'Fractional physical-volume fixture.')
    ensure(quotient(0,0) is None and quotient(0,1)==0, 'Zero and empty denominator fixture.')


def process_field(args, rows, guard, cards, reports, authorities, profile, boundary):
    first = rows[TH]
    case = first['check_field']
    ensure(set(rows) == set(TARGETS), 'Field missing a channel.')
    for k in ('check_field','field_key','scene_id','czi_sha256','project_id','week','context_Z_0based','core_Z_0based','spacing_zyx_um','native_pitch'):
        ensure(all(r[k]==first[k] for r in rows.values()), 'Channel address differs: '+k)
    ensure(all(r['files']['case']==first['files']['case'] and r['hashes']['case']==first['hashes']['case'] for r in rows.values()),
           'CHECK image container differs between channels.')
    z, core, spacing = [json.loads(first[k]) for k in ('context_Z_0based','core_Z_0based','spacing_zyx_um')]
    ensure(len(z)==13 and z[2:-2]==core and len(core)==9, 'Wrong annotated Z range.')
    ix = [z.index(k) for k in core]
    data_path = check.file(args.root, first, 'case')
    with np.load(data_path,allow_pickle=False) as d:
        images = {t:d['W_'+t] for t in TARGETS}
        gt = {t:d['GT_'+t] for t in TARGETS}
        support = {t:d['SUPPORT_'+t] for t in TARGETS}
    ensure(all(gt[t].shape==(9,512,512) and gt[t].dtype==np.uint32 and support[t].dtype==bool and support[t].all()
               and images[t].shape==(13,512,512) for t in TARGETS), 'GT or full observation support changed.')
    grid = _acquired_grid(dict(shape_zyx=list(gt[TH].shape),spacing_zyx_um=spacing,source_z=core))
    previous = {}
    masks = {'GT':gt,'LOCAL':{},'COMMON':{}}
    matches = {'LOCAL':{},'COMMON':{}}
    input_hashes = {}
    for t in TARGETS:
        boundary()
        r=rows[t]
        previous[t]=roster.verified(read_json(args.fixed/'comparison'/t/(case+'.json')))
        bind=previous[t]['binding']
        ensure(bind['intake']==INTAKE and bind['G0']==reports[t]['sha256'] and bind['field']==r['field_key']
               and bind['gt_and_W']==r['hashes']['case'] and bind['fixed_weights']==cards[t]['sha256']
               and bind['local_weights']==r['local_model_sha256'] and bind['target']==t,
               'Metric parity source does not match CHECK, W, G0 and weights.')
        with np.load(check.file(args.root,r,'local'),allow_pickle=False) as d:
            local=d['XY']
            ensure(d['source_Z'].tolist()==z and raw_hash(local)==r['LOCAL_XY_array_sha256'], 'Archived XY checksum or source Z differs.')
        pred_path=check.pred_path(args.fixed,r)
        common_xy=check.load_volume(pred_path,check.pred_binding(r,cards[t]))
        input_hashes[t]=dict(local_xy_file=r['hashes']['local'], common_xy_file=file_hash(pred_path),
                             GT_array=raw_hash(gt[t]), W_GT_container=r['hashes']['case'], G0=reports[t]['sha256'],
                             prior_pair_sha256=previous[t]['sha256'], local_weights=r['local_model_sha256'],
                             common_weights=cards[t]['sha256'])
        for branch, xy in (('LOCAL',local),('COMMON',common_xy)):
            boundary()
            ensure(xy.shape==images[t].shape and xy.dtype==np.uint32,'Wrong XY grid.')
            source=dict(id=digest(dict(field=case,target=t,branch=branch,inputs=input_hashes[t])),
                        project_id=r['project_id'],scene_id=r['scene_id'],target=t,environment='REAL',
                        geometry=dict(source_z=z,spacing_zyx_um=spacing))
            with TemporaryDirectory(dir=args.out,prefix='assemble-') as tmp:
                labels,diag=assemble(xy,images[t],np.ones(xy.shape,np.uint8),source,authorities[t],Path(tmp),
                                     python=profile['useg_python'],boundary=boundary,core_indices=ix)
            ensure(diag['state']=='COMPLETE' and np.array_equal(labels>0,xy>0),'G0 assembly changed foreground or did not finish.')
            masks[branch][t]=labels[ix]
            metric=evaluate(gt[t],masks[branch][t],support[t],spacing,'ORTHOGONAL')
            matches[branch][t]=metric['metrics']['AP50']['matches']
            stored=previous[t]['local' if branch=='LOCAL' else 'fixed']
            ensure(check.counts(metric)==stored['volume'] and metric['N_pred']==stored['N_pred'],'Archived 3D CHECK differs.')
        print(case,t,'both G0 replays',flush=True)
    core_frame = domains.core_domain(grid,gt[TH].shape)
    vol = {}
    branches = {}
    common_frame = None
    for branch in BRANCHES:
        boundary()
        prepared,frame=make_prepared(rows,masks[branch],support,grid,guard)
        if common_frame is None:
            common_frame=frame
            weights={d:domains.weights(grid,gt[TH].shape,f)*support[TH]
                     for d,f in [('FULL_9Z',core_frame),('P10',frame)]}
            voxel=float(np.prod(spacing))
            vol={d:float(w.sum()*voxel) for d,w in weights.items()}
            ensure(close(vol['FULL_9Z'],core_frame['volume_um3']) and close(vol['P10'],frame['volume_um3']), 'Physical volume integration differs from frame.')
        else:
            ensure(common_frame==frame,'P10 differs between model branches.')
        branches[branch]=measure_branch(masks[branch],gt,support,grid,core_frame,prepared,frame,weights)
    for t in TARGETS:
        actual_gt=branches['GT']['domains']['P10']['channels'][t]['N']
        for branch in ('LOCAL','COMMON'):
            actual_pred=branches[branch]['domains']['P10']['channels'][t]['N']
            metric=evaluate(gt[t],masks[branch][t],support[t],spacing,'ORTHOGONAL')
            stored=previous[t]['local' if branch=='LOCAL' else 'fixed']
            parity(metric,stored,actual_gt,actual_pred,vol['P10'],vol['FULL_9Z'])
            ensure(branches[branch]['domains']['FULL_9Z']['channels'][t]['N']==stored['N_pred']
                   and branches['GT']['domains']['FULL_9Z']['channels'][t]['N']==stored['N_GT'],
                   'Anchor count on the whole cropped GT grid differs.')
    edge_results={}
    for branch in ('LOCAL','COMMON'):
        mappings={t:{m['prediction_id']:m['GT_id'] for m in matches[branch][t]} for t in TARGETS}
        edge_results[branch]={d:edge_scores(branches['GT']['domains'][d],branches[branch]['domains'][d],mappings)
                              for d in DOMAINS}
    path=args.out/'masks'/(case+'.npz')
    path.parent.mkdir(exist_ok=True)
    from czi_route.full_route_data import save_npz
    save_npz(path,{**{b+'_'+t:masks[b][t] for b in BRANCHES for t in TARGETS},
                   'support':support[TH], 'source_Z':np.array(core,dtype=np.int32),'spacing_zyx_um':np.array(spacing)})
    field=roster.seal(dict(schema='compass.article-check-biology-field/1',state='COMPLETE',case=case,
        project=first['project'],project_id=first['project_id'],week=int(first['week']),scene=first['scene_id'],
        czi_sha256=first['czi_sha256'],grid=grid,common_P10=common_frame,geometric_um3=vol,guard_id=guard['id'],
        intake_sha256=INTAKE,program_sha256=file_hash(Path(__file__)),prior_report_file_sha256=PRIOR_REPORT,
        inputs=input_hashes,mask_file=path.relative_to(args.out).as_posix(),mask_file_sha256=file_hash(path),
        branch_results=branches,AP50_matches=matches,association_match_scores=edge_results,
        parity='ALL_3_CHANNELS_G0_AP_COUNTS_P10',scientific_qualification=False))
    atomic_json(args.out/'fields'/(case+'.json'),field)
    print(case,'COMPLETE',flush=True)


def main():
    parser=argparse.ArgumentParser()
    for key in ('root','fixed','workspace','out'):
        parser.add_argument('--'+key,type=Path,required=True)
    parser.add_argument('--deadline',required=True,type=float)
    args=parser.parse_args()
    stopped=[False]
    for sig in (signal.SIGTERM,signal.SIGINT):
        signal.signal(sig,lambda *_:stopped.__setitem__(0,True))
    def boundary():
        ensure(not stopped[0] and time.time()<args.deadline and not (args.out/'PAUSE').exists(),
               'Deadline or stop requested. Complete fields remain reusable.')
    boundary()
    self_test()
    ensure(file_hash(args.fixed/'results/report.json')==PRIOR_REPORT,'Mismatch of fixed100 comparison receipt.')
    prior=roster.verified(read_json(args.fixed/'results/report.json'))
    intake,guard=check.cases(args.root)
    validate_reference(guard)
    ensure(intake['sha256']==INTAKE and guard['id']==GUARD and not guard['fitted_from_CHECK'],'Wrong CHECK intake or P10.')
    cards={}
    reports={}
    for t in TARGETS:
        folder=args.fixed/'models'/t
        card=read_json(folder/'model-card.json')
        commit=read_json(folder/'model-commit.json')
        ensure(card['sha256']==prior['weights'][t]==commit['weights_sha256']
               and card['initialization_sha256']==MODEL_SHA256 and card['epochs']==100 and card['updates']==7200
               and not card['CHECK_used_for_selection'] and file_hash(folder/'model-card.json')==commit['card_sha256']
               and file_hash(folder/card['file'])==card['sha256'],'Wrong fixed100 weights or provenance.')
        cards[t]=card
        r=selection.validate_report(read_json(args.fixed/'selection'/t/'method-report.json'))
        ensure(r['sha256']==prior['method_reports'][t] and r['winner']=='G0' and not r['CHECK_used'],'Wrong frozen G0.')
        reports[t]=r
    authorities={t:authority_for(r,t) for t,r in reports.items()}
    groups={}
    for r in intake['frames']:
        ensure(r['role']=='CHECK','Non-CHECK field in roster.')
        groups.setdefault(r['check_field'],{})[r['target']]=r
    ensure(len(groups)==16 and Counter(int(g[TH]['week']) for g in groups.values())=={1:4,4:4,6:4,8:4}
           and all(set(g)==set(TARGETS) for g in groups.values()),'Wrong four-mouse CHECK roster.')
    profile,=[p for p in read_json(args.workspace/'profiles.json') if p['id']=='p8-assembly']
    require_cpu_qualification(args.workspace,profile,'ASSEMBLE_XY_3D')
    args.out.mkdir(parents=True,exist_ok=True)
    (args.out/'fields').mkdir(exist_ok=True)
    print('Analytical fixtures passed; CPU profile verified; 16 fields, 96 G0 replays.',flush=True)
    with writer(args.out):
        lease,_=admit(args.workspace,profile,'ASSEMBLE_XY_3D')
        try:
            for case,rows in sorted(groups.items(),key=lambda p:(int(p[1][TH]['week']),p[0])):
                boundary()
                dest=args.out/'fields'/(case+'.json')
                if dest.exists():
                    old=roster.verified(read_json(dest))
                    ensure(old['case']==case and old['state']=='COMPLETE' and old['program_sha256']==file_hash(Path(__file__))
                           and old['intake_sha256']==INTAKE and file_hash(args.out/old['mask_file'])==old['mask_file_sha256'],
                           'Existing field checkpoint has a different binding.')
                else:
                    process_field(args,rows,guard,cards,reports,authorities,profile,boundary)
            catalog={}
            for case in groups:
                p=args.out/'fields'/(case+'.json')
                r=roster.verified(read_json(p))
                m=args.out/r['mask_file']
                ensure(r['state']=='COMPLETE' and r['parity']=='ALL_3_CHANNELS_G0_AP_COUNTS_P10'
                       and file_hash(m)==r['mask_file_sha256'],'Incomplete final field.')
                for f in (p,m):
                    catalog[f.relative_to(args.out).as_posix()]=dict(sha256=file_hash(f),bytes=f.stat().st_size)
            atomic_json(args.out/'COMPLETE.json',roster.seal(dict(schema='compass.article-check-biology/1',state='COMPLETE',
                fields=16,field_channel_pairs=48,branches=list(BRANCHES),domains=list(DOMAINS),intake_sha256=INTAKE,
                prior_report_file_sha256=PRIOR_REPORT,guard_id=GUARD,program_sha256=file_hash(Path(__file__)),
                G0={t:r['sha256'] for t,r in reports.items()},weights=prior['weights'],files=catalog,self_test='PASS',
                annotation_scope='NINE_ACQUIRED_GT_PLANES',scientific_qualification=False)))
            print('COMPLETE: 16 fields, 48 paired comparisons, all masks and receipts sealed.',flush=True)
        finally:
            lease.close()


if __name__=='__main__':
    main()
