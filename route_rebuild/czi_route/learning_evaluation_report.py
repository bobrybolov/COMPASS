"""Independent, versioned L05 comparison of committed CHECK results.

Numerical measures are evaluated against accepted masks/GT, never used for
training, choice of weights, Z selection or threshold fitting.
"""
import csv
import html
import math
from pathlib import Path
from io import StringIO

import numpy as np

from .analysis_contracts import sealed, verify_sealed
from .core import atomic_bytes, atomic_json, file_hash, RouteError
from .remote_contracts import read_json, relative, require, digest, sha256, RemoteError
from . import learning_evaluation as V, experiment_manager as E
from .learning_check_metrics import evaluate, paired_summary
from .learning_reports import publish as publish_head

SCHEMA='compass.learning-paired-check-report/1'
MEASUREMENT='compass.learning-check-endpoints/1'


def _mask_volume(gt, pred, support, geometry):
    vox=math.prod(geometry['spacing_zyx_um'])
    fg=gt>0;det=pred>0
    ng=int(np.count_nonzero(fg&support));npred=int(np.count_nonzero(det&support))
    intersection=int(np.count_nonzero(fg&det&support))
    total=int(np.count_nonzero(support))
    return dict(state='READY' if total else 'WAIT_SUPPORT',V_um3=total*vox,
                GT_voxels=ng,predicted_voxels=npred,intersection_voxels=intersection,
                GT_um3=ng*vox,predicted_um3=npred*vox,
                mask_volume_error_um3=(npred-ng)*vox if total else None,
                dice=2*intersection/(ng+npred) if ng+npred else None,
                unit='um3',domain='ACQUIRED_CORE')


def _native_signal(experiment, source, gt, pred, support, boundary):
    if source['environment']!='REAL':
        return dict(state='NOT_APPLICABLE',reason='SYNTHETIC_NO_NATIVE_RAW')
    try:
        from . import experiment_check_signal as Raw
        from .experiment_check_density import _acquired_grid
        v=E.read(experiment);pid,sid=E.scene_key(v,source['project_id'],source['scene_id'])
        member=v['projects'][pid]
        records={(r['kind'],r['id']):r['value'] for r in E.project_snapshot(member['directory'])[0]['records']}
        native=Raw.source(member,records,sid,source['target'],(source.get('acquisition') or {}).get('source_sha256'))
        g=_acquired_grid(source['geometry']);volume=float(np.count_nonzero(support)*math.prod(g['spacing_zyx_um']))
        require(volume>0,'WAIT_SUPPORT','Нет положительного наблюдаемого объёма.')
        domain=digest(dict(source=source['id'],support=volume,grid=g))
        row=dict(frame=None,domain_id=domain,V=volume,target=source['target'])
        a,meta=Raw.observed(native,g,support,gt,row,{},'RAW_MASK_SIGNAL',boundary=boundary)
        b,_=Raw.observed(native,g,support,pred,row,{},'RAW_MASK_SIGNAL',boundary=boundary)
        require(not a['raw_reason'] and not b['raw_reason'] and a['V_RAW']==b['V_RAW']
                and a['native_support_id']==b['native_support_id'] and a['Jm'] is not None and b['Jm'] is not None,
                'PARTIAL_RAW_COVERAGE','Нужна одинаковая наблюдаемая native RAW опора.')
        return dict(state='READY',basis=dict(file_sha256=meta['file_sha256'],support_id=a['native_support_id'],
                    V_um3=a['V_RAW']),J_GT=a['Jm'],J_pred=b['Jm'],V_GT_um3=a['Vm_RAW'],V_pred_um3=b['Vm_RAW'],
                    delta_J=b['Jm']-a['Jm'],unit=meta['native_unit']+'·um3',comparative_scale='WAIT_COMMON_PHOTOMETRY')
    except (RouteError,RemoteError,OSError,ValueError,KeyError,TypeError) as error:
        if getattr(error,'code',None) in ('CANCELLED','D08_CANCELLED'):raise
        return dict(state='WAIT_INPUT',reason=getattr(error,'code','WAIT_LOCAL_NATIVE_RAW'))


def _measure(root, selection, row, unit, path, level, boundary):
    from .learning_data import arrays,require_volume_reference
    from .learning_af488_check import numbers
    from .learning_density_check import count_ready
    ev=selection['evaluation'];source=unit['source']
    # Metrics are locally reproducible from the accepted CHECK closure.
    _,truth,support=arrays(root/'pool',source);support=support.astype(bool)
    with np.load(path.parent/'labels.npz',allow_pickle=False) as data:pred=data['labels']
    require(pred.dtype==np.uint32 and truth.shape==pred.shape==support.shape,
            'LEARNING_CHECK_GRID','Маска не совпадает с оценочной опорой.')
    if level=='3D':require_volume_reference(source)
    score=evaluate(truth,pred,support,source['geometry']['spacing_zyx_um'],'XY' if level=='XY' else 'ORTHOGONAL')
    require(score==unit['metrics'],'LEARNING_CHECK_CHANGED','CHECK-метрики не воспроизводятся.')
    b=unit['binding'];guard=ev['guard'];native=ev['native'].get(source['id'],{})
    # Raw signal is an optional, address-based native measurement. A missing
    # raw source never pays for itself with normalized W or a zero.
    endpoints=dict(mask_volume=dict(state='NOT_APPLICABLE',reason='XY_IDS_NOT_VOLUME'),
                   P10=dict(state='NOT_APPLICABLE',reason='XY_IDS_NOT_VOLUME'),
                   RAW_MASK_J=dict(state='NOT_APPLICABLE',reason='XY_IDS_NOT_VOLUME'))
    if level=='3D':
        endpoints['mask_volume']=_mask_volume(truth,pred,support,source['geometry'])
        if row.get('p10_TRAIN_overlap'):
            endpoints['P10']=dict(state='WAIT_INPUT',reason='P10_TRAIN_OVERLAP')
        elif not guard or native.get('state')!='READY':
            endpoints['P10']=dict(state='WAIT_INPUT',reason=native.get('reason','WAIT_COMMON_P10'))
        else:
            try:
                n=numbers(truth,pred,support,source['geometry'],native['geometry']['native_spacing_zyx_um'],
                          guard,target=source['target'],diagnostics=True)
                vals={k:n[k] for k in ('N_pred','N_GT','V_um3')}
                endpoints['P10']=dict(vals,state='READY' if count_ready(vals) else 'WAIT_INPUT',
                    reason=None if count_ready(vals) else n['count_support']['reason'] or 'WAIT_POSITIVE_P10_SUPPORT',
                    frame=n['count_support']['frame'],reference_id=n['count_support']['reference_id'],
                    GT_ids=n['count_support']['GT_ids'],predicted_ids=n['count_support']['predicted_ids'],
                    unit='objects/mm3',count_rule='N_P10',support='INNER_P10')
            except (RemoteError,RouteError,ValueError,KeyError) as error:
                endpoints['P10']=dict(state='WAIT_INPUT',reason=getattr(error,'code','WAIT_P10_SUPPORT'))
        endpoints['RAW_MASK_J']=_native_signal(selection['reference_root'],source,truth,pred,support,boundary)
    return endpoints


def _conditions(selection,row,unit,level,xy_unit):
    ev=selection['evaluation'];b=xy_unit['binding'];source=unit['source']
    return dict(source_id=source['id'],data_sha256=source['data']['sha256'],geometry=source['geometry'],
                normalization=source.get('provenance',{}).get('normalization'),route=ev['route'],level=level,
                inference_profile_sha256=b['inference_profile_sha256'],runtime_sha256=b['runtime_sha256'],
                observed_inputs={k:xy_unit.get('xy_observed',{}).get('binding',{}).get(k)
                                 for k in ('image_sha256','support_sha256','grid','preparation_sha256')},
                extent=ev['extent'],assembly_sha256=ev['assembly_sha256'] if level=='3D' else None,
                guard_reference=ev['guard']['id'] if ev['guard'] and level=='3D' else None,
                metric_policy='COMPASS_OBJECT_MATCHING_V2')


def _binding(row, code):
    return dict(unit_sha256=row['unit_sha256'], conditions=row['conditions'], level=row['level'],
                p10_overlap=row.get('p10_TRAIN_overlap', False), code=code)


def _measurement(base, proof):
    return base/'measurements'/(digest(proof)+'.json')


def _inside(root, path):
    require(not path.is_symlink() and path.resolve().is_relative_to(root.resolve()),
            'LEARNING_EVALUATION_CHANGED','Чужая единица CHECK.')
    return path


def _check_endpoints(base, row, code):
    """The report seal is not evidence that the measurements were made."""
    proof=_binding(row, code)
    path=_inside(base, _measurement(base, proof))
    receipt=verify_sealed(read_json(path), MEASUREMENT)
    expected=receipt['endpoints']
    actual=row['endpoints']
    # A retry may add native RAW to the measurement cache. Old, immutable
    # reports still document the original gap. Never inherit its replacement.
    raw=actual.get('RAW_MASK_J', {})
    if raw.get('state')=='WAIT_INPUT' and set(raw)=={'state','reason'} and expected['RAW_MASK_J']['state']=='READY':
        expected=dict(expected, RAW_MASK_J=raw)
    require(receipt['binding']==proof and actual==expected,
            'LEARNING_EVALUATION_CHANGED','Изменены парные метрики или покрытие.')


def _relation(ev, slot):
    n=slot['biological_unit_id']
    t=slot['target']
    return 'PREVIOUS' if n in ev['previous_n'][t] else 'NEW' if n in ev['current_n'][t] else 'OTHER'


def _verify_prediction(p, selection, row, prediction, unit, runtime, original_sha):
    """Tie both the direct prediction and any 3D assembly to the same field."""
    from .learning_check import binding
    from .learning_check3d_v2 import _binding as assembled_binding
    ev=selection['evaluation']
    expected=binding(p, selection, prediction['source'], row, row['weights_sha256'], runtime)
    if row['level']=='3D' and p['route']=='XY':
        assembled=assembled_binding(dict(unit_sha256=original_sha, weights_sha256=row['weights_sha256']),
                                    prediction['source'], ev['assembly_sha256'])
        require(unit['binding']==assembled and unit['source']==prediction['source'],
                'LEARNING_EVALUATION_CHANGED','Чужая единица CHECK 3D.')
    require(runtime is not None and prediction['binding']==expected and unit['metrics']==row['metrics']
            and prediction['source']['id']==row['source_id'] and prediction['source']['target']==row['target'],
            'LEARNING_EVALUATION_CHANGED','Чужая оценка/веса.')


def _rows(root,p,selection,xy,vol,boundary,progress,*,retry_missing_raw=False):
    from .learning_results import read_unit
    from .learning_check3d import read_unit as volume_unit
    ev=selection['evaluation'];levels=[('3D',xy)] if p['route']=='ORTHOGONAL' else [('XY',xy)]
    if p['route']=='XY' and ev['assembly_mode']!='XY_ONLY':levels.append(('3D',vol))
    from .learning_check import roster
    expected,_=roster(root,p,selection)
    key=lambda r:tuple(r.get(k) for k in ('project_id','scene_id','target','variant','source_id'))
    xy_rows={key(r):r for r in (xy or {}).get('rows',[])}
    from .learning_results import check_runtime
    runtimes={}
    rows=[];total=len(expected)*len(levels)
    direct_ok=set()
    here=root/'evaluations'/digest(selection)
    for level,result in levels:
        ready={key(r):r for r in (result or {}).get('rows',[])}
        missing={key(r):r for r in (result or {}).get('missing',[]) if r.get('variant')}
        for slot in expected:
            boundary();arm=V.arm(selection,slot['target'],slot['variant'])
            seat=digest({k:slot[k] for k in ('project_id','scene_id','target','source_id','biological_unit_id')})
            row=dict(slot,seat=seat,level=level,model_id=arm['model_id'],model_kind=arm['kind'],
                     weights_sha256=(arm['weights'] or {}).get('sha256'),inference_profile_sha256=arm['profile_sha256'],
                     **V.claim(selection,slot))
            row.setdefault('relation',_relation(ev,slot))
            row.update(state='HELD',reason='WAIT_CHECK_RESULT',metrics={},endpoints={},conditions=None,
                       unit_file=None,unit_sha256=None)
            issue=V.issue(selection,slot) or missing.get(key(slot))
            if issue:row['reason']=issue.get('state') or issue.get('reason')
            # A previous volume may still be on disk after loss of its direct XY
            # prediction. Keep the requested cell but never publish an orphan.
            available=level!='3D' or p['route']!='XY' or key(slot) in direct_ok
            if available and not issue and (prior:=ready.get(key(slot))):
                try:
                    path=_inside(root,root/relative(prior['unit_file']))
                    require(file_hash(path)==prior['unit_sha256'],
                            'LEARNING_CHECK_CHANGED','Изменён committed CHECK.')
                    u=(volume_unit(path) if level=='3D' and p['route']=='XY' else read_unit(path))
                    xy_row=xy_rows[key(slot)]
                    original=_inside(root,root/relative(xy_row['unit_file']))
                    x=u if original==path else read_unit(original)
                    t=slot['target']
                    if t not in runtimes:runtimes[t]=check_runtime(root,selection,t)
                    _verify_prediction(p, selection, dict(row,metrics=prior['metrics']), x, u,
                                       runtimes[t], xy_row['unit_sha256'])
                    conditions=_conditions(selection,row,u,level,x)
                    proof=_binding(dict(row,unit_sha256=prior['unit_sha256'],conditions=conditions),
                                   selection['executor']['source_hash'])
                    cache=_inside(here, _measurement(here, proof))
                    if cache.is_file():
                        receipt=verify_sealed(read_json(cache),MEASUREMENT)
                        require(receipt['binding']==proof,'LEARNING_CHECK_CHANGED','Чужие измерения CHECK.')
                        endpoints=receipt['endpoints']
                        if retry_missing_raw and endpoints['RAW_MASK_J']['state']=='WAIT_INPUT':
                            # Retry only an unavailable native measurement;
                            # preserve already accepted numerical results.
                            updated=_measure(root,selection,row,u,path,level,boundary)
                            if updated['RAW_MASK_J']['state']=='READY':
                                endpoints=dict(endpoints, RAW_MASK_J=updated['RAW_MASK_J'])
                                atomic_json(cache,sealed(dict(schema=MEASUREMENT,binding=proof,endpoints=endpoints)))
                    else:
                        endpoints=_measure(root,selection,row,u,path,level,boundary)
                        atomic_json(cache,sealed(dict(schema=MEASUREMENT,binding=proof,endpoints=endpoints)))
                    row.update(state='MEASURED',reason=None,metrics=prior['metrics'],endpoints=endpoints,
                               conditions=conditions,unit_file=prior['unit_file'],unit_sha256=prior['unit_sha256'])
                    if level=='XY':direct_ok.add(key(slot))
                except V.ERRORS as exc:
                    row.update(reason=getattr(exc,'code','CHECK_MEASUREMENT_ERROR'),reason_detail=str(exc))
            rows.append(row)
            progress(stage='CHECK_ENDPOINTS',target=slot['target'],completed=len(rows),total=total)
    return rows


def _html(value):
    def e(x):return html.escape('—' if x is None else str(x))
    def table(headers,rows):
        return '<table><tr>'+''.join('<th>'+e(x)+'</th>' for x in headers)+'</tr>'+''.join(
            '<tr>'+''.join('<td>'+e(x)+'</td>' for x in r)+'</tr>' for r in rows)+'</table>'
    parts=['<!doctype html><html><meta charset="utf-8"><style>body{font:14px sans-serif;margin:2em}table{border-collapse:collapse}td,th{padding:6px;border:1px solid #ccc}th{background:#eef4f6}</style>',
           '<h1>COMPASS · Multi-project CHECK</h1><p>Fixed arms; CHECK never selects weights, epochs, Z or limits. Descriptive evaluation, not independent biological qualification.</p>',
           '<p>'+e(value['state'])+' · '+str(value['completed'])+' / '+str(value['expected'])+' logical cells</p>']
    ev=value['evaluation']
    parts.append('<p>Support: '+e(ev['assembly_mode'])+' · '+e(ev['extent'])+
        ' · AP numeric completeness: '+e(value['numeric_complete'])+' · endpoint coverage: '+e(value['endpoint_coverage'])+'</p>')
    parts.append('<h2>Frozen arm identities and dose</h2>')
    parts.append(table(('Target','Arm','Model','Weights SHA-256','Inference profile','Dose','TRAIN ancestry','State'),
        ((t,a['variant'],a['model_id'],(a['weights'] or {}).get('sha256'),a['profile_sha256'],a['dose'],
          a['biological_units'],a['reason'] or a['state']) for t,arms in ev['arms'].items() for a in arms)))
    def count(r):
        q=r['endpoints'].get('P10',{})
        if q.get('state')!='READY':return q.get('reason') or '—'
        return str(q['N_GT'])+' / '+str(q['N_pred'])+' / '+str(q['V_um3'])
    parts.append('<h2>Declared cells (AP = TP/(TP+FP+FN); XY and 3D are separate)</h2>')
    parts.append(table(('n','Scene','Target','Level','Arm','AP50','AP75','GT / pred ID','ΔN','Split / merge','P10 GT / pred / µm³',
                        'Volume / overlap','Raw signal','Status','Independence / look'),
        ((r['biological_unit_id'],r['scene_id'],r['target'],r['level'],r['variant'],r['metrics'].get('AP50'),r['metrics'].get('AP75'),
          (r['metrics'].get('positive_instances'),r['metrics'].get('predicted_instances')),r['metrics'].get('count_error'),
          (r['metrics'].get('split_candidates'),r['metrics'].get('merge_candidates')),count(r),
          {k:v for k,v in r['endpoints'].get('mask_volume',{}).items() if k in ('GT_um3','predicted_um3','mask_volume_error_um3','dice','reason')},
          r['endpoints'].get('RAW_MASK_J'),r['reason'] or r['state'],(r.get('independence'),r.get('check_look'))) for r in value['rows'])))
    parts.append('<h2>Matched fields within animal → equal animal weight</h2>')
    parts.append(table(('Channel','Level','Before','After','Scope','ΔAP50 full','ΔAP50 available','n','Δ density bias (objects/mm³)','Δ MAE count'),
        ((r['target'],r['level'],r['before'],r['after'],scope,data['metrics']['AP50']['full_mean'],
          data['metrics']['AP50']['available_mean'],data['metrics']['AP50']['expected_n'],
          (data['P10']['full'] or {}).get('delta_bias_mm3'),(data['P10']['full'] or {}).get('delta_MAE_N'))
          for r in value['statistics']['pairs'] for scope,data in r['macro'].items())))
    parts.append('<h2>Per-animal absolute endpoint errors</h2>')
    parts.append(table(('Target','Level','Arm','Animal','Previous/new','Full P10','Available P10','Numeric fields','Expected fields'),
        ((r['target'],r['level'],r['variant'],a['n'],a['relation'],a['P10']['full'],a['P10']['available'],
          a['P10']['numeric_fields'],a['P10']['expected_fields']) for r in value['statistics']['absolute'] for a in r['animals'])))
    parts.append('<p>Raw intensities are descriptive native measurements. Cross-animal fluorescence requires a compatible photometric reference.</p>')
    return ''.join(parts)+'</html>'


def publish(root,*,boundary=lambda:None,progress=lambda **kw:None,retry_missing_raw=False):
    from .learning_run import plan
    from .learning_workflow import read_check
    from .learning_results import latest_check
    from .learning_check3d import latest as latest_volume
    root=Path(root);p=plan(root);selection=read_check(root);ev=V.validate(p,selection,full=True)
    from .server.qualification import code_identity
    require(selection['executor']['source_hash']==code_identity(),
            'LEARNING_SOURCE_CHANGED','Нужна закреплённая сборка CHECK.')
    xy=latest_check(root)
    require(xy and xy.get('evaluation_plan_sha256')==ev['id'],
            'LEARNING_CHECK_CHANGED','Нет отчёта закреплённой CHECK-редакции.')
    vol=latest_volume(root) if p['route']=='XY' and ev['assembly_mode']!='XY_ONLY' else None
    if vol:require(vol['selection_sha256']==digest(selection) and vol.get('evaluation_plan_sha256')==ev['id'],
                   'LEARNING_CHECK_CHANGED','Объёмная оценка другой редакции.')
    rows=_rows(root,p,selection,xy,vol,boundary,progress,retry_missing_raw=retry_missing_raw)
    completed=sum(r['state']=='MEASURED' for r in rows)
    numerical=paired_summary(rows,ev)
    full=bool(rows) and completed==len(rows) and not ev['unknown_rosters']
    value=sealed(dict(schema=SCHEMA,selection_sha256=digest(selection),evaluation=ev,experiment_id=p['experiment_id'],
        run_id=p['run_id'],training_plan_sha256=digest(p),rows=rows,statistics=numerical,
        completed=completed,expected=len(rows) if not ev['unknown_rosters'] else None,known_expected=len(rows),
        numeric_complete=full and all(r['metrics'].get(k) is not None for r in rows for k in ('AP50','AP75')),
        endpoint_coverage={key:{'ready':sum(r['endpoints'].get(key,{}).get('state')=='READY' for r in rows if r['level']=='3D'),
                                  'expected':sum(r['level']=='3D' for r in rows)} for key in ('P10','mask_volume','RAW_MASK_J')},
        state='COMPLETE' if full else 'PARTIAL' if completed else 'WAIT_RESULT',admission='SEPARATE_CHANNEL_PROTOCOL_REQUIRED',
        CHECK_selection=False,scientific_qualification=False))
    here=root/'evaluations'/digest(selection)
    path=here/'reports'/(digest(value)+'.json')
    atomic_bytes(path.with_suffix('.html'),_html(value).encode())
    stream=StringIO(newline='');fields=('project_id','biological_unit_id','scene_id','target','level','variant','model_id','weights_sha256',
        'state','reason','independence','check_look','metrics','endpoints','conditions','unit_file','unit_sha256')
    writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore');writer.writeheader()
    import json
    for row in rows:writer.writerow({k:json.dumps(v,ensure_ascii=False,sort_keys=True) if isinstance(v,(dict,list)) else v for k,v in row.items()})
    atomic_bytes(path.with_suffix('.csv'),stream.getvalue().encode())
    publish_head(root,here,'EVALUATION_HEAD.json',value)
    return value


def read(root, *, path=None, metadata_only=False):
    root=Path(root)
    if path is None:
        head=root/'EVALUATION_HEAD.json'
        if not head.is_file():return None
        ref=read_json(head);path=root/relative(ref['file'])
        require(file_hash(_inside(root,path))==ref['sha256'],
                'LEARNING_EVALUATION_CHANGED','Изменён отчёт сравнения.')
    path=Path(path)
    require(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to((root/'evaluations').resolve()),
            'LEARNING_EVALUATION_CHANGED','Отчёт за пределами сохранённой оценки.')
    value=verify_sealed(read_json(_inside(root,path)),SCHEMA)
    ev=verify_sealed(value['evaluation'],V.SCHEMA)
    from .learning_run import plan
    p=plan(root)
    selection_sha=sha256(value['selection_sha256'])
    base=root/'evaluations'/selection_sha
    require(_inside(root,path)==base/'reports'/(digest(value)+'.json') and value['run_id']==p['run_id']
            and value['experiment_id']==p['experiment_id'] and value['CHECK_selection'] is False
            and value['scientific_qualification'] is False and value['admission']=='SEPARATE_CHANNEL_PROTOCOL_REQUIRED',
            'LEARNING_EVALUATION_CHANGED','Чужая редакция CHECK.')
    selection=read_json(_inside(root,root/'checks'/selection_sha/'selection.json'))
    require(digest(selection)==value['selection_sha256'] and V.validate(p,selection,full=True)==ev
            and value['training_plan_sha256']==digest(p),'LEARNING_EVALUATION_CHANGED','Чужая редакция CHECK.')
    levels=['3D'] if p['route']=='ORTHOGONAL' else ['XY'] if ev['assembly_mode']=='XY_ONLY' else ['XY','3D']
    slots={digest(slot):slot for slot in ev['slots']}
    expected={(digest(slot),a['variant'],level) for slot in ev['slots'] for a in ev['arms'][slot['target']] for level in levels}
    got={(r['seat'],r['variant'],r['level']) for r in value['rows']}
    require(expected==got and len(got)==len(value['rows']) and value['known_expected']==len(expected)
            and value['expected']==(None if ev['unknown_rosters'] else len(expected)),
            'LEARNING_EVALUATION_CHANGED','Потеряны объявленные позиции CHECK.')
    require(all(all(row.get(k)==v for k,v in slots[row['seat']].items()) for row in value['rows']),
            'LEARNING_EVALUATION_CHANGED','Чужая адресация результата CHECK.')
    rows=value['rows'];full=bool(rows) and all(r['state']=='MEASURED' for r in rows) and not ev['unknown_rosters']
    state='COMPLETE' if full else 'PARTIAL' if any(r['state']=='MEASURED' for r in rows) else 'WAIT_RESULT'
    require(value['state']==state and value['numeric_complete']==(full and all(r['metrics'].get(k) is not None for r in rows for k in ('AP50','AP75')))
            and value['endpoint_coverage']=={k:{'ready':sum(r['endpoints'].get(k,{}).get('state')=='READY' for r in rows if r['level']=='3D'),
                                         'expected':sum(r['level']=='3D' for r in rows)} for k in ('P10','mask_volume','RAW_MASK_J')},
            'LEARNING_EVALUATION_CHANGED','Изменены парные метрики или покрытие.')
    require(value['statistics']==paired_summary(value['rows'],ev)
            and value['completed']==sum(r['state']=='MEASURED' for r in value['rows']),
            'LEARNING_EVALUATION_CHANGED','Изменены парные метрики или покрытие.')
    from .learning_results import read_unit,check_runtime
    from .learning_check3d import read_unit as volume_unit
    verified_units={};verified_sources=set();runtimes={}
    source_rows={r['id']:r for r in selection['sources']}
    xy={(r['seat'],r['variant']):r for r in rows if r['level']=='XY'}
    def load(row):
        unit=_inside(root,root/relative(row['unit_file']))
        if unit not in verified_units:
            loader=volume_unit if row['level']=='3D' and p['route']=='XY' else read_unit
            item=(read_json if metadata_only else loader)(unit)
            if not metadata_only and item['source']['id'] not in verified_sources:
                E.checked(root/'pool',item['source']['data'])
                verified_sources.add(item['source']['id'])
            verified_units[unit]=(file_hash(unit),item)
        sha,item=verified_units[unit]
        require(sha==row['unit_sha256'],'LEARNING_EVALUATION_CHANGED','Изменилась единица CHECK.')
        return item
    for row in rows:
        t=row['target']
        arm=V.arm(selection,t,row['variant'])
        claim=V.claim(selection,row)
        require(row['model_id']==arm['model_id'] and row['model_kind']==arm['kind']
                and row['weights_sha256']==(arm['weights'] or {}).get('sha256')
                and row['inference_profile_sha256']==arm['profile_sha256']
                and row['relation']==_relation(ev,row) and all(row.get(k)==v for k,v in claim.items())
                and row['state'] in ('MEASURED','HELD') and (row['state']=='MEASURED')==bool(row['unit_file']),
                'LEARNING_EVALUATION_CHANGED','Чужая адресация результата CHECK.')
        if row['state']=='HELD':
            require(row['reason'] and not row['metrics'] and not row['endpoints']
                    and row['conditions'] is None and row['unit_sha256'] is None,
                    'LEARNING_EVALUATION_CHANGED','Изменены парные метрики или покрытие.')
            continue
        direct=xy.get((row['seat'],row['variant']),row)
        require(direct['state']=='MEASURED' and row['reason'] is None and not V.issue(selection,row),
                'LEARNING_EVALUATION_CHANGED','Чужая адресация результата CHECK.')
        item=load(row)
        original=item if direct is row else load(direct)
        if t not in runtimes:runtimes[t]=check_runtime(root,selection,t)
        _verify_prediction(p,selection,row,original,item,runtimes[t],direct['unit_sha256'])
        require(item['source']==source_rows.get(row['source_id'])
                and row['conditions']==_conditions(selection,row,item,row['level'],original),
                'LEARNING_EVALUATION_CHANGED','Чужая оценка/веса.')
        _check_endpoints(base,row,selection['executor']['source_hash'])
    return value


def dependencies(root,path):
    """File stamps that invalidate a cached, fully checked report on any missing/changed closure."""
    from .learning_check3d_remote import names
    root=Path(root);path=_inside(root,Path(path));value=verify_sealed(read_json(path),SCHEMA)
    selection_sha=sha256(value['selection_sha256'])
    selection_file=_inside(root,root/'checks'/selection_sha/'selection.json')
    code=read_json(selection_file)['executor']['source_hash']
    result={path,root/'plan.json',root/'plan-commit.json',selection_file}
    for row in value['rows']:
        if not row['unit_file']:continue
        unit=_inside(root,root/relative(row['unit_file']))
        item=read_json(unit)
        result.add(_measurement(root/'evaluations'/selection_sha,_binding(row,code)))
        result.add(root/'check-runtime'/selection_sha/relative(row['target']+'.json'))
        result.add(root/'pool'/relative(item['source']['data']['file']))
        if item['schema'].startswith('compass.experiment-check3d-unit/'):
            files=['result.json','commit.json',*item['files']]
        else:files=names(item)
        result.update(unit.parent/relative(name) for name in files)
    return sorted(result)
