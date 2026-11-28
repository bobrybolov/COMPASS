"""Read immutable local COMPASS archives; publish descriptive technical evidence.

No application imports, inference, training, remote access, or source mutation.
Native full-core object counts and historical P10 counts are separate estimands.
Run with python3 tools/four_technical_build.py from any directory.
"""
from study_inputs import study_value
import csv
import hashlib
import html
import json
import math
import statistics
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "07_tables/data"
FIG = ROOT / "06_figures/export"
BASE = Path(study_value('four_technical_build.l25c12'))
PAIR = Path(study_value('four_technical_build.l26c12'))
POOLED = Path(study_value('four_technical_build.l27c14'))
OLD = Path(study_value('four_technical_build.l28c11'))
ANIMALS = {study_value('four_technical_build.l29c11'): 1, study_value('four_technical_build.l29c24'): 4, study_value('four_technical_build.l29c37'): 6, study_value('four_technical_build.l29c52'): 8}
TARGETS = {'488_soma': 'TH', '647_soma': 'NeuN', 'DAPI_nucleus': 'DAPI'}
SOURCES = {}
CHECKS = Counter()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source(path, member=None, expected=None):
    path = Path(path)
    if member:
        with zipfile.ZipFile(path) as z:
            data = z.read(member)
    else:
        data = path.read_bytes()
    sha = digest(data)
    if expected:
        assert sha == expected, (path, member, sha, expected)
        CHECKS['source_hashes_verified'] += 1
    key = str(path) + ('::' + member if member else '')
    SOURCES[key] = dict(path=str(path), member=member, bytes=len(data), sha256=sha,
                        expected_sha256=expected, hash_binding='VERIFIED' if expected else 'RECORDED_THIS_RUN')
    return data, key


def read_json(path, member=None, expected=None):
    data, key = source(path, member, expected)
    return json.loads(data), key


def close(a, b):
    assert math.isclose(a, b, rel_tol=1e-10, abs_tol=1e-12), (a, b)
    CHECKS['arithmetic_equalities'] += 1


def ap(tp, fp, fn):
    d = tp + fp + fn
    return tp / d if d else None


def mean(values):
    values = [v for v in values if v is not None]
    return statistics.fmean(values) if values else None


def write_csv(name, rows):
    assert rows, name
    fields = list(dict.fromkeys(k for r in rows for k in r))
    path = OUT / ('four_technical_' + name + '.csv')
    tmp = path.with_suffix('.csv.tmp')
    with tmp.open('w', encoding='utf-8', newline='') as f:
        w = csv.DictWriter(f, fields)
        w.writeheader()
        for row in rows:
            w.writerow({k: json.dumps(v, ensure_ascii=False, sort_keys=True) if isinstance(v, (dict, list)) else v
                        for k, v in row.items()})
    tmp.replace(path)
    CHECKS['output_rows_' + name] = len(rows)
    return path


class Snapshot:
    def __init__(self, animal):
        self.animal = animal
        self.archive = None if ANIMALS[animal] >= study_value('four_technical_build.l95c50') else BASE / 'archive' / animal / 'native/compass-numerical-tables.zip'
        self.folder = OLD / animal / 'snapshot'
        self.manifest, self.manifest_key = (read_json(self.archive, 'snapshot.json') if self.archive
                                           else read_json(self.folder / 'snapshot.json'))

    def table(self, name):
        meta = self.manifest['tables'][name]
        rows = []
        for shard in meta['shards']:
            if self.archive:
                data, key = source(self.archive, 'tables/' + shard['file'], shard['sha256'])
            else:
                data, key = source(self.folder / 'tables' / shard['file'], expected=shard['sha256'])
            part = [json.loads(line) for line in data.splitlines()]
            assert len(part) == shard['rows'] and len(data) == shard['bytes']
            rows.extend((r, key, i + 1) for i, r in enumerate(part))
        assert len(rows) == meta['rows']
        return rows


def native_tables(snapshots):
    check_rows, window_rows, p18_rows = [], [], []
    for animal, snap in snapshots.items():
        provenance = { (r['scene_id'], r['target']): r for r, _, _ in snap.table('MODEL_PROVENANCE') }
        for (scene, target), r in provenance.items():
            g = r['grid']; core = g['core_source_z']; context = g['context_source_z']
            native = r.get('native') or {}
            window_rows.append(dict(animal=animal, week=ANIMALS[animal], scene_id=scene, target=target,
                CZI_SHA256=native.get('file', {}).get('sha256'), core_source_z=core, context_source_z=context,
                core_start_1based=min(core)+1, core_planes=len(core), context_planes=len(context),
                dz_um=g['spacing_zyx_um'][0], mask_dy_um=g['spacing_zyx_um'][1],
                method=r['method'], model_sha256=r['model_sha256'], mode=r['mode'],
                snapshot_id=snap.manifest['id'], source=snap.manifest_key,
                section_id_status='UNVERIFIED_PHYSICAL_SECTION'))
        expected_scores = {}
        for r, _, _ in snap.table('CHECK_SCORES'):
            expected_scores[r['scene_id'],r['target'],r['mode'],r['method'],r['metric_id']] = r
        for r, key, line in snap.table('CHECK_PREDICTIONS'):
            m=r['metrics']; grid=r['grid']
            n_gt,n_pred=m['N_GT'],m['N_pred']
            close(m['count_error'], n_pred-n_gt)
            close(m['core_volume_um3'], np.prod(grid['shape_zyx'])*np.prod(grid['spacing_zyx_um']))
            for metric, values in m['metrics'].items():
                value=ap(values['TP'],values['FP'],values['FN'])
                if value is not None: close(value,values['value'])
                else: assert values['value'] is None
                close(values['TP']+values['FN'], n_gt)
                close(values['TP']+values['FP'], n_pred)
                # Score-table schema stores short modes; prediction provenance stores operation IDs.
                score_mode={'FINETUNE_XY_ADAPTIVE':'ADAPTIVE','FINETUNE_XY_FIXED_100':'FIXED_100'}.get(r['mode'],r['mode'])
                archived=expected_scores[r['scene_id'],r['target'],score_mode,r['method'],metric]
                assert archived['value']==values['value']
                p=provenance[r['scene_id'],r['target']]
                check_rows.append(dict(animal=animal,week=ANIMALS[animal],target=r['target'],scene_id=r['scene_id'],
                    arm='BASE' if r['mode']=='BASE' else 'LOCAL',mode=r['mode'],score_table_mode=score_mode,method=r['method'],
                    metric=metric,value=value,TP=values['TP'],FP=values['FP'],FN=values['FN'],
                    denominator=values['TP']+values['FP']+values['FN'],N_GT=n_gt,N_pred=n_pred,
                    count_error=n_pred-n_gt,absolute_count_error=abs(n_pred-n_gt),
                    V_core_um3=m['core_volume_um3'],density_error_core_mm3=1e9*(n_pred-n_gt)/m['core_volume_um3'],
                    count_scope='ALL_IDS_ON_EVALUATED_CORE_NOT_P10',
                    metric_policy=m.get('metric_policy',m.get('schema')),
                    N_split_GT=m.get('topology',{}).get('N_split_GT'),N_merge_pred=m.get('topology',{}).get('N_merge_pred'),
                    GT_identity=r.get('GT_identity'),GT_bias=r.get('GT_bias'),
                    prior_CHECK_exposure=r.get('prior_CHECK_exposure'),
                    CHECK_used_to_select=r.get('CHECK_used_to_select'),model_sha256=r.get('model_sha256'),
                    prepared_input_sha256=r.get('prepared_input_sha256'),profile_sha256=r.get('profile_sha256'),
                    CZI_SHA256=(p.get('native') or {}).get('file',{}).get('sha256'),
                    source_z=grid['source_z'],source=key,source_line=line,
                    reference_status='ARCHIVAL_MODEL_ASSISTED_NOT_INDEPENDENT_V03'))
        assert len({r['scene_id'] for r in check_rows if r['animal']==animal})==study_value('four_technical_build.l164c80')
        for r,key,line in snap.table('P18_WINDOWS'):
            p18_rows.append(dict(animal=animal,week=ANIMALS[animal],scene_id=r['scene_id'],target=r['target'],
                state=r['state'],reason=r.get('reason'),H_window=r.get('H_window'),H_full=r.get('H_full'),
                Q_profile=r.get('Q_profile'),scope=r.get('scope'),source=key,source_line=line))
    assert len(check_rows)==study_value('four_technical_build.l169c28')
    assert len(window_rows)==study_value('four_technical_build.l170c29')
    assert len({(r['animal'],r['scene_id']) for r in window_rows})==study_value('four_technical_build.l171c68')
    assert len({(r['animal'],r['scene_id'],r['target'],r['arm'],r['metric']) for r in check_rows})==study_value('four_technical_build.l172c100')
    for a in ANIMALS:
        for scene in {r['scene_id'] for r in window_rows if r['animal']==a}:
            rows=[r for r in window_rows if r['animal']==a and r['scene_id']==scene]
            assert len(rows)==3
            assert len({tuple(r['core_source_z']) for r in rows})==1
            assert len({r['CZI_SHA256'] for r in rows})==1
    write_csv('check_native_fields',check_rows)
    write_csv('windows',window_rows)
    write_csv('p18_window_status',p18_rows)
    groups=defaultdict(list)
    for r in check_rows: groups[r['animal'],r['target'],r['arm'],r['metric']].append(r)
    summary=[]
    for (a,t,arm,metric),rows in groups.items():
        assert len(rows)==study_value('four_technical_build.l186c26') and len({r['method'] for r in rows})==1
        counts={k:sum(r[k] for r in rows) for k in ('TP','FP','FN','N_GT','N_pred','count_error','absolute_count_error','V_core_um3','N_split_GT','N_merge_pred')}
        summary.append(dict(animal=a,week=ANIMALS[a],target=t,arm=arm,method=rows[0]['method'],metric=metric,
            fields=study_value('four_technical_build.l189c19'),expected_fields=study_value('four_technical_build.l189c37'),AP_macro=mean(r['value'] for r in rows),AP_micro=ap(counts['TP'],counts['FP'],counts['FN']),
            **counts,density_error_core_mm3=1e9*counts['count_error']/counts['V_core_um3'],
            mean_absolute_field_count_error=mean(r['absolute_count_error'] for r in rows),
            count_scope='ALL_IDS_ON_EVALUATED_CORE_NOT_P10',source_table='four_technical_check_native_fields.csv'))
    write_csv('check_native_summary',summary)
    contrasts=[]
    for a in ANIMALS:
        for t in TARGETS:
            for metric in ('AP50','AP75'):
                b=[r for r in check_rows if (r['animal'],r['target'],r['metric'],r['arm'])==(a,t,metric,'BASE')]
                for base in b:
                    local=next(r for r in check_rows if (r['animal'],r['target'],r['metric'],r['arm'],r['scene_id'])==(a,t,metric,'LOCAL',base['scene_id']))
                    for k in ('GT_identity','prepared_input_sha256','source_z','method','N_GT','V_core_um3'):
                        assert base[k]==local[k], (a,t,k)
                    contrasts.append(dict(animal=a,week=ANIMALS[a],target=t,scene_id=base['scene_id'],metric=metric,
                        delta_AP_pp=100*(local['value']-base['value']),
                        delta_signed_count_error=local['count_error']-base['count_error'],
                        delta_absolute_count_error=local['absolute_count_error']-base['absolute_count_error'],
                        GT_identity=base['GT_identity'],method=base['method'],
                        count_scope='ALL_IDS_ON_EVALUATED_CORE_NOT_P10',
                        source_table='four_technical_check_native_fields.csv'))
    write_csv('check_native_paired_deltas',contrasts)
    return check_rows,summary,window_rows


def training():
    docs=[]; methods=[]; gaps=[]
    for a,rel in [(study_value('four_technical_build.l216c19'),'offline'),(study_value('four_technical_build.l216c40'),'rc3-report')]:
        report,key=read_json(BASE/'archive'/a/rel/'report.json')
        for row in report['upstream']['training']:
            if row['file'].endswith('training-report.json'):
                docs.append((a,row['value'],key+'#/upstream/training/'+row['file']))
        methods.extend((a,v,key+'#/upstream/method_selection') for v in report['upstream']['method_selection'])
    # Read original eight-week report at its registered SHA; never edit or extract archive.
    p=Path(study_value('four_technical_build.l223c11'))
    registry=list(csv.DictReader((ROOT/'03_evidence/source_registry.tsv').open(),delimiter='\t'))
    pin=next(r['sha256'] for r in registry if r['source_id']=='SRC-003')
    # The large source ZIP is checked by streaming; only the needed JSON is loaded.
    h=hashlib.sha256()
    with p.open('rb') as f:
        for block in iter(lambda:f.read(2**20),b''):h.update(block)
    assert h.hexdigest()==pin
    SOURCES[str(p)]=dict(path=str(p),member=None,bytes=p.stat().st_size,sha256=pin,expected_sha256=pin,hash_binding='VERIFIED')
    CHECKS['source_hashes_verified']+=1
    report,key=read_json(p,'report.json')
    for row in report['upstream']['training']:
        if row['file'].endswith('/training-report.json'):docs.append((study_value('four_technical_build.l235c70'),row['value'],key+'#/upstream/training/'+row['file']))
    methods.extend((study_value('four_technical_build.l236c20'),v,key+'#/upstream/method_selection') for v in report['upstream'].get('method_selection',[]))
    p=Path(study_value('four_technical_build.l237c11'))
    value,key=read_json(p);docs.append((study_value('four_technical_build.l238c40'),value,key))
    # Optional local copies supplied by coordinator, never fetched by this builder.
    for t in ('647_soma','DAPI_nucleus'):
        p=Path(study_value('four_technical_build.l241c15'))/t/'training-report.json'
        if p.exists():
            pins={'647_soma':study_value('four_technical_build.l243c29'),
                  'DAPI_nucleus':study_value('four_technical_build.l244c33')}
            value,key=read_json(p,expected=pins[t]);docs.append((study_value('four_technical_build.l245c65'),value,key))
        else:gaps.append(dict(animal=study_value('four_technical_build.l246c37'),target=t,item='TRAIN_CURVE',state='LOCAL_SOURCE_MISSING',reason='FINAL_MODEL_KNOWN_FULL_CONTROLLER_LOG_NOT_LOCAL'))
    for t in TARGETS:
        value,key=read_json(POOLED/'targets'/t/'training-report.json');value=dict(value,target=t)
        docs.append(('POOLED_6w_8w',value,key))
    summary=[];events=[];history=[]
    for a,v,key in docs:
        sel=v['selection'];target=v.get('target') or (v.get('model') or {})['target']
        model=v.get('model') or {};ctrl=v.get('controller') or {};ev=ctrl.get('events',[])
        assert sel.get('CHECK_used') is False
        summary.append(dict(animal=a,week=ANIMALS.get(a),target=target,mode=v.get('mode',model.get('mode','FIXED_100')),
            state=sel['state'],selected_epochs=sel.get('selected_epochs'),observed_search_last_epoch=max([e['epoch'] for e in ev],default=None),
            stop_reason=sel.get('stop_reason'),search_capped=sel.get('search_capped'),convergence_claim=sel.get('convergence_claim',False),
            baseline_AP50=sel.get('baseline_AP50'),best_AP50=sel.get('best_AP50'),
            final_updates=sel.get('final_updates',model.get('updates')),LR_changes=sel.get('LR_changes'),
            model_sha256=model.get('sha256') or model.get('weights',{}).get('sha256'),
            source_TRAIN=model.get('source_TRAIN'),CHECK_used=False,controller_events=len(ev),source=key))
        for e in ev:
            folds=e['folds'];close(e['score'],mean(r['AP50'] for r in folds.values()))
            for fold,r in folds.items():
                events.append(dict(animal=a,week=ANIMALS.get(a),target=target,mode=v.get('mode'),epoch=e['epoch'],fold=fold,
                    AP50=r['AP50'],AP75=r['AP75'],updates=r['updates'],gradient_source=r['gradient_source'],
                    validation_source=r['validation_source'],admissible=e['admissible'],action=e['action'],
                    macro_AP50=e['score'],selected_epoch=sel.get('selected_epochs'),source=key,event_id=e['id'],
                    role='TRAIN_INTERNAL_VALIDATION_NOT_CHECK'))
        for h in v.get('epoch_history',[]):
            history.append(dict(animal=a,target=target,mode=v.get('mode',model.get('mode')),
                                **h,source=key,role='TRAIN_LOSS_NOT_ACCURACY'))
    write_csv('training_summary',summary);write_csv('training_events',events);write_csv('training_loss',history)
    selections=[]
    for a,v,key in methods:
        target=v['binding']['target']
        assert v['CHECK_used'] is False
        for method,m in v['methods'].items():
            for r in m.get('results',[]):
                if r.get('mean_AP50') is not None and r.get('scores'):
                    close(r['mean_AP50'],mean(s['AP50'] for s in r['scores']))
                selections.append(dict(animal=a,week=ANIMALS[a],target=target,method=method,
                    winner=v['winner'],candidate=r['candidate'],admitted=r.get('admitted'),
                    chosen=r['candidate']==m.get('chosen'),mean_AP50=r.get('mean_AP50'),
                    scores=r.get('scores'),errors=r.get('errors'),method_state=m['state'],
                    CHECK_used=False,role='TRAIN_SELECTION_NOT_CHECK_ACCURACY',source=key))
    if selections:write_csv('assembly_train_candidates',selections)
    return summary,events,history,gaps


def pair_tables():
    report,key=read_json(PAIR/'CHECK-comparison.json')
    assert report['computed']==report['expected']==study_value('four_technical_build.l293c51')
    rows=[]
    assert len(report['fields'])==study_value('four_technical_build.l295c34')
    for r in report['fields']:
        for suffix in ('50','75'):close(r['AP'+suffix],ap(r['TP'+suffix],r['FP'+suffix],r['FN'+suffix]))
        close(r['signed_error_P10'],r['N_pred_P10']-r['N_GT_P10'])
        close(r['signed_error_mm3'],1e9*r['signed_error_P10']/r['V_um3'])
        rows.append(dict(r,source=key,count_scope='HISTORICAL_CHANNEL_P10',reference_status='MODEL_ASSISTED_NOT_BLIND_V03'))
    write_csv('pair_factorial_transfer_fields',rows)
    stitch=[]
    for r in report['G0_G1']:
        stitch.append(dict(animal=r['animal'],target=r['target'],case=r['case'],N_P10_G0=r['N_P10_G0'],
            N_P10_G1=r['N_P10_G1'],delta_N_P10=r['N_P10_G1']-r['N_P10_G0'],
            events=r['events'],source=key+'#/G0_G1',role='SAME_XY_METHOD_SENSITIVITY_NOT_GT_ACCURACY'))
    write_csv('stitch_fields',stitch)
    z=[]
    for r in report['Z9_Z18']:
        z.append(dict(animal=r['animal'],target=r['target'],case=r['case'],N9_P10=r['N9_P10'],
            N18_same_P10=r['N18_cropped_P10'],delta_N_P10=r['N18_cropped_P10']-r['N9_P10'],
            N9_all=r['N9_all'],N18_intersecting_9=r['N18_intersecting_9'],V_P10_um3=r['V_um3'],
            source=key+'#/Z9_Z18',role='SAME_NINE_PLANE_SUPPORT_PREDICTION_SENSITIVITY'))
    write_csv('z_sensitivity_fields',z)
    pooled,key=read_json(POOLED/'report.json');prows=[]
    assert len(pooled['rows'])==study_value('four_technical_build.l316c32')
    same_inputs=defaultdict(list)
    for r in pooled['rows']:
        m=r['metric_3d'];p=r['P10']
        for metric,v in m['metrics'].items():close(v['value'],ap(v['TP'],v['FP'],v['FN']))
        close(p['signed_count_error'],p['N_prediction']-p['N_GT'])
        close(p['signed_density_error'],1e9*p['signed_count_error']/p['V_um3'])
        same_inputs[r['biological_unit_id'],r['case'],r['target']].append({k:v for k,v in r['input'].items() if k!='weights_sha256'})
        prows.append(dict(animal=r['biological_unit_id'],case=r['case'],target=r['target'],arm=r['variant'],
            AP50=m['metrics']['AP50']['value'],AP75=m['metrics']['AP75']['value'],
            N_GT_P10=p['N_GT'],N_pred_P10=p['N_prediction'],V_P10_um3=p['V_um3'],
            count_error_P10=p['signed_count_error'],density_error_P10_mm3=p['signed_density_error'],
            input=r['input'],source=key,count_scope='HISTORICAL_CHANNEL_P10',
            training_design='JOINT_2_PLUS_2_FROM_BASE_NOT_SEQUENTIAL'))
    assert len(same_inputs)==study_value('four_technical_build.l330c29')
    assert all(len(v)==3 and v[0]==v[1]==v[2] for v in same_inputs.values())
    write_csv('pooled_pair_fields',prows)
    return rows,stitch,z,prows


def transfer_matrix(native,pair):
    matrix=[]
    for donor in ANIMALS:
        for recipient in ANIMALS:
            for target in TARGETS:
                cells=[];status='NOT_RUN_LOCAL';method=None;source_name=None
                if donor==recipient:
                    cells=[r for r in native if r['animal']==recipient and r['target']==target and r['arm']=='LOCAL' and r['metric']=='AP50']
                    values=[r['value'] for r in cells];status='ARCHIVED_DIAGONAL_AS_PROCESSED';method=cells[0]['method'];source_name='four_technical_check_native_fields.csv'
                elif {donor,recipient}=={study_value('four_technical_build.l345c41'),study_value('four_technical_build.l345c52')}:
                    cells=[r for r in pair if r['animal']==recipient and r['target']==target and r['arm']=='OTHER_W']
                    values=[r['AP50'] for r in cells];status='ARCHIVED_TRANSFER_FIXED_G0';method='G0';source_name='four_technical_pair_factorial_transfer_fields.csv'
                else:values=[]
                matrix.append(dict(donor=donor,recipient=recipient,target=target,fields=len(cells),expected_fields=study_value('four_technical_build.l349c115'),
                    AP50_macro=mean(values),method=method,state=status,source_table=source_name,
                    limitation='INPUT_GT_OPERATOR_METRIC_RELEASES_DIFFER_NOT_COMMON_FROZEN_MATRIX'))
    write_csv('transfer_matrix_coverage',matrix)
    return matrix


def save(fig,name):
    fig.savefig(FIG/('four_technical_'+name+'.svg'),metadata={'Date':None},bbox_inches='tight')
    fig.savefig(FIG/('four_technical_'+name+'.png'),dpi=160,bbox_inches='tight')
    plt.close(fig)


def plots(native,summary,windows,training_summary,events,matrix,stitch,z):
    plt.rcParams.update({'font.family':'DejaVu Sans','font.size':9,'svg.fonttype':'none','svg.hashsalt':'four-technical-20261127'})
    colors={'BASE':'#a46c47','LOCAL':'#1c7180'}
    fig,axs=plt.subplots(4,3,figsize=(12,11),sharey=True)
    for i,a in enumerate(ANIMALS):
        for j,t in enumerate(TARGETS):
            ax=axs[i,j]
            rows=[r for r in native if r['animal']==a and r['target']==t and r['metric']=='AP50']
            scenes=sorted({r['scene_id'] for r in rows})
            for k,arm in enumerate(('BASE','LOCAL')):
                vals=[next(r['value'] for r in rows if r['scene_id']==s and r['arm']==arm) for s in scenes]
                ax.scatter(np.arange(4)+(k-.5)*.10,vals,label=arm,color=colors[arm],s=28)
                ax.axhline(mean(vals),color=colors[arm],alpha=.6,lw=1)
            for n,s in enumerate(scenes):
                pair=[next(r for r in rows if r['scene_id']==s and r['arm']==arm) for arm in ('BASE','LOCAL')]
                ax.plot([n-.05,n+.05],[r['value'] for r in pair],c='#bcbcbc',lw=.8,zorder=0)
            ax.set(title=(f'{ANIMALS[a]}' + study_value('four_technical_build.l378c25part1') + f'{TARGETS[t]}' + ' · ' + f"{rows[0]['method']}"),ylim=(0,1),xticks=range(4),xticklabels=['1','2','3','4'])
            if j==0:ax.set_ylabel('3D AP50')
            if i==3:ax.set_xlabel(study_value('four_technical_build.l380c34'))
            ax.spines[['top','right']].set_visible(False)
    axs[0,0].legend(frameon=False)
    fig.suptitle(study_value('four_technical_build.l383c17'),fontsize=14)
    fig.tight_layout(rect=[0,0,1,.94]);save(fig,'check_native')
    fig,axs=plt.subplots(4,3,figsize=(12,11),sharex=True,sharey=True)
    for i,a in enumerate(ANIMALS):
        for j,t in enumerate(TARGETS):
            ax=axs[i,j];rows=[r for r in events if r['animal']==a and r['target']==t]
            for fold,style in [('A_to_B','-'),('B_to_A','--')]:
                r=sorted([r for r in rows if r['fold']==fold],key=lambda r:r['epoch'])
                if r:ax.plot([x['epoch'] for x in r],[x['AP50'] for x in r],style,marker='o',ms=3,label=fold)
            ss=[r for r in training_summary if r['animal']==a and r['target']==t]
            selected=next((r['selected_epochs'] for r in ss if r['controller_events'] and r['selected_epochs']),None)
            if selected:ax.axvline(selected,c='#8a6323',ls=':',lw=1)
            if not rows:ax.text(.5,.5,study_value('four_technical_build.l395c38'),ha='center',va='center',transform=ax.transAxes)
            if any(r['state']=='NO_INNER_GAIN' for r in ss):ax.text(.02,.04,study_value('four_technical_build.l396c76'),fontsize=7,transform=ax.transAxes)
            ax.set(title=(f'{ANIMALS[a]}' + study_value('four_technical_build.l397c25part1') + f'{TARGETS[t]}'),xlim=(0,103),ylim=(0,1))
            if j==0:ax.set_ylabel('TRAIN-validation XY AP50')
            if i==3:ax.set_xlabel(study_value('four_technical_build.l399c34'))
            ax.spines[['top','right']].set_visible(False)
    axs[0,0].legend(frameon=False,fontsize=7)
    fig.suptitle(study_value('four_technical_build.l402c17'),fontsize=14)
    fig.tight_layout(rect=[0,0,1,.94]);save(fig,'training')
    fig,axs=plt.subplots(1,3,figsize=(13,4.6))
    for ax,t in zip(axs,TARGETS):
        values=np.full((4,4),np.nan)
        for i,d in enumerate(ANIMALS):
            for j,r in enumerate(ANIMALS):
                cell=next(x for x in matrix if (x['donor'],x['recipient'],x['target'])==(d,r,t))
                if cell['AP50_macro'] is not None:values[i,j]=cell['AP50_macro']
                ax.text(j,i,(f'{cell["AP50_macro"]:.3f}\n{cell["method"]} · 4/4' if cell['fields'] else 'NOT_RUN\n0/4'),ha='center',va='center',fontsize=8)
        ax.imshow(np.ma.masked_invalid(values),vmin=0,vmax=1,cmap='Blues',alpha=.5)
        ax.set(xticks=range(4),yticks=range(4),xticklabels=['1','4','6','8'],yticklabels=['1','4','6','8'],xlabel=study_value('four_technical_build.l413c114'),ylabel=study_value('four_technical_build.l413c160'),title=TARGETS[t])
    fig.suptitle(study_value('four_technical_build.l414c17'),fontsize=12)
    fig.tight_layout(rect=[0,0,1,.86]);save(fig,'transfer_coverage')
    fig,axs=plt.subplots(1,2,figsize=(11,4.8))
    for ax,rows,before,after,title in [(axs[0],stitch,'N_P10_G0','N_P10_G1',study_value('four_technical_build.l417c76')),(axs[1],z,'N9_P10','N18_same_P10',study_value('four_technical_build.l417c150'))]:
        for j,t in enumerate(TARGETS):
            for i,a in enumerate(ANIMALS):
                use=[r for r in rows if r['animal']==a and r['target']==t]
                if use:
                    total0=sum(r[before] for r in use);total1=sum(r[after] for r in use)
                    ax.plot([i-.12+j*.1,i-.12+j*.1],[total0,total1],lw=2,c=f'C{j}')
                    ax.scatter([i-.12+j*.1],[total0],marker='o',s=32,c=f'C{j}')
                    ax.scatter([i-.12+j*.1],[total1],marker='x',s=42,c=f'C{j}')
        ax.set(title=title,xticks=range(4),xticklabels=['1','4','6','8'],xlabel=study_value('four_technical_build.l426c80'),ylabel=study_value('four_technical_build.l426c141'))
        ax.text(.03,.98,study_value('four_technical_build.l427c24'),va='top',transform=ax.transAxes,fontsize=8)
        ax.spines[['top','right']].set_visible(False)
    handles=[plt.Line2D([],[],c=f'C{i}',label=n) for i,n in enumerate(TARGETS.values())]
    handles += [plt.Line2D([],[],c='k',marker='o',ls='',label=study_value('four_technical_build.l430c62')),plt.Line2D([],[],c='k',marker='x',ls='',label=study_value('four_technical_build.l430c116'))]
    fig.legend(handles=handles,loc='lower center',ncol=5,frameon=False)
    fig.suptitle(study_value('four_technical_build.l432c17'),fontsize=13)
    fig.tight_layout(rect=[0,.08,1,.88]);save(fig,'stitch_z')
    fig,axs=plt.subplots(1,4,figsize=(13,4),sharey=True)
    for ax,a in zip(axs,ANIMALS):
        rows=[r for r in windows if r['animal']==a and r['target']=='488_soma']
        counts=Counter(r['core_start_1based'] for r in rows)
        ax.bar(sorted(counts),[counts[n] for n in sorted(counts)],color='#1c7180')
        ax.set(title=(f'{ANIMALS[a]}' + study_value('four_technical_build.l439c21part1') + f'{len(rows)}' + study_value('four_technical_build.l439c21part3')),xlabel=study_value('four_technical_build.l439c78'))
        ax.spines[['top','right']].set_visible(False)
    axs[0].set_ylabel(study_value('four_technical_build.l441c22'))
    fig.suptitle(study_value('four_technical_build.l442c17'),fontsize=13)
    fig.tight_layout(rect=[0,0,1,.86]);save(fig,'window_starts')


def pair_plots(pair,pooled):
    fig,axs=plt.subplots(2,3,figsize=(12,7))
    arms=['BASE_RAW','BASE_W','OWN_RAW','OWN_W','OTHER_W']
    for j,t in enumerate(TARGETS):
        for a,color in [(study_value('four_technical_build.l450c25'),'#1c7180'),(study_value('four_technical_build.l450c48'),'#a46c47')]:
            groups=[[r for r in pair if (r['animal'],r['target'],r['arm'],r['method'])==(a,t,arm,'G0')] for arm in arms]
            assert all(len(g)==study_value('four_technical_build.l452c31') for g in groups)
            axs[0,j].plot(range(5),[mean(r['AP50'] for r in g) for g in groups],marker='o',c=color,label=(f'{ANIMALS[a]}' + study_value('four_technical_build.l453c105part1')))
            axs[1,j].plot(range(5),[1e9*sum(r['signed_error_P10'] for r in g)/sum(r['V_um3'] for r in g) for g in groups],marker='o',c=color)
        axs[0,j].set(title=TARGETS[t],ylim=(0,1),ylabel=study_value('four_technical_build.l455c56'))
        axs[1,j].axhline(0,color='gray',lw=.7)
        axs[1,j].set(ylabel=study_value('four_technical_build.l457c28'))
        for ax in axs[:,j]:
            ax.set(xticks=range(5),xticklabels=['BASE\nRAW','BASE\nW','LOCAL\nRAW','LOCAL\nW',study_value('four_technical_build.l459c94')])
            ax.spines[['top','right']].set_visible(False)
    axs[0,0].legend(frameon=False)
    fig.suptitle(study_value('four_technical_build.l462c17'),fontsize=13)
    fig.tight_layout(rect=[0,0,1,.91]);save(fig,'pair_factorial')
    fig,axs=plt.subplots(2,3,figsize=(12,7))
    arms=['BASE','LOCAL_ADAPTIVE','POOLED']
    actual=sorted({r['arm'] for r in pooled})
    assert actual==arms,actual
    for j,t in enumerate(TARGETS):
        for a,color in [(study_value('four_technical_build.l469c25'),'#1c7180'),(study_value('four_technical_build.l469c48'),'#a46c47')]:
            groups=[[r for r in pooled if (r['animal'],r['target'],r['arm'])==(a,t,arm)] for arm in arms]
            assert all(len(g)==study_value('four_technical_build.l471c31') for g in groups)
            axs[0,j].plot(range(3),[mean(r['AP50'] for r in g) for g in groups],marker='o',c=color,label=(f'{ANIMALS[a]}' + study_value('four_technical_build.l472c105part1')))
            axs[1,j].plot(range(3),[1e9*sum(r['count_error_P10'] for r in g)/sum(r['V_P10_um3'] for r in g) for g in groups],marker='o',c=color)
        axs[0,j].set(title=TARGETS[t],ylim=(0,1),ylabel=study_value('four_technical_build.l474c56'))
        axs[1,j].axhline(0,color='gray',lw=.7)
        axs[1,j].set(ylabel=study_value('four_technical_build.l476c28'))
        for ax in axs[:,j]:
            ax.set(xticks=range(3),xticklabels=['BASE','LOCAL',study_value('four_technical_build.l478c63')])
            ax.spines[['top','right']].set_visible(False)
    axs[0,0].legend(frameon=False)
    fig.suptitle(study_value('four_technical_build.l481c17'),fontsize=13)
    fig.tight_layout(rect=[0,0,1,.91]);save(fig,'pooled_pair')


def loss_plot(history):
    fig,axs=plt.subplots(2,3,figsize=(12,7))
    for j,t in enumerate(TARGETS):
        for a,color,label in [(study_value('four_technical_build.l488c31'),'#1c7180',study_value('four_technical_build.l488c50')),(study_value('four_technical_build.l488c64'),'#a46c47',study_value('four_technical_build.l488c83')),('POOLED_6w_8w','#65539b',study_value('four_technical_build.l488c122'))]:
            rows=sorted([r for r in history if r['animal']==a and r['target']==t and r['fold']=='FINAL'],key=lambda r:r['epoch'])
            if not rows:continue
            for i,key in enumerate(('loss_mean','lr_last')):
                axs[i,j].plot([r['epoch'] for r in rows],[r[key] for r in rows],lw=1.4,c=color,label=label)
        axs[0,j].set(title=TARGETS[t],ylabel=study_value('four_technical_build.l493c45'))
        axs[1,j].set(ylabel=study_value('four_technical_build.l494c28'),xlabel=study_value('four_technical_build.l494c76'))
        axs[1,j].ticklabel_format(axis='y',style='sci',scilimits=(0,0))
        for ax in axs[:,j]:ax.spines[['top','right']].set_visible(False)
    axs[0,0].legend(frameon=False)
    fig.suptitle(study_value('four_technical_build.l498c17'),fontsize=13)
    fig.tight_layout(rect=[0,0,1,.91]);save(fig,'training_loss')


def main():
    close(ap(3,1,2),.5)
    assert ap(0,0,0) is None
    assert mean([.2,.8])==.5
    OUT.mkdir(parents=True,exist_ok=True);FIG.mkdir(parents=True,exist_ok=True)
    snaps={a:Snapshot(a) for a in ANIMALS}
    native,summary,windows=native_tables(snaps)
    train,events,history,gaps=training()
    pair,stitch,z,pooled=pair_tables()
    matrix=transfer_matrix(native,pair)
    gaps.extend([dict(animal=a,target=t,item='Z9_VS_FULL_AND_STITCH_CHECK',state='NOT_RUN_LOCAL',reason='NO_PAIRED_TERMINAL_ARCHIVE')
                 for a in [study_value('four_technical_build.l513c27'),study_value('four_technical_build.l513c36')] for t in TARGETS])
    gaps.extend([dict(animal='ALL_FOUR',target=t,item=x,state='NOT_RUN_LOCAL',reason='NO_MATCHING_REAL_RECEIPT_IN_INPUT_SET')
                 for t in TARGETS for x in ('COMMON_FOUR_TRAIN','SEQUENTIAL_PAIR','SEQUENTIAL_ALL_FOUR')])
    write_csv('gaps',gaps)
    plots(native,summary,windows,train,events,matrix,stitch,z)
    pair_plots(pair,pooled)
    loss_plot(history)
    source_rows=list(SOURCES.values());write_csv('sources',source_rows)
    outputs={str(p.relative_to(ROOT)):dict(bytes=p.stat().st_size,sha256=digest(p.read_bytes()))
             for folder in (OUT,FIG) for p in sorted(folder.glob('four_technical_*')) if p.suffix in ('.csv','.svg','.png')}
    result=dict(schema='manuscript.four-technical-local/1',state='LOCAL_ARCHIVE_ARITHMETIC_AND_HASH_CHECKED',
        scientific_validation='NOT_ESTABLISHED_BY_THIS_EXTRACTION',checks=dict(CHECKS),outputs=outputs,
        limitations=['MODEL_ASSISTED_CHECK','AS_ARCHIVED_OPERATORS_DIFFER','NO_NEW_INFERENCE_OR_TRAINING',
                     'ONE_ANIMAL_PER_TIMEPOINT','P18_QUALIFIED_PAIR_MISSING','TRANSFER_MATRIX_PARTIAL'])
    (OUT/'four_technical_verification.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')
    titles={'check_native':study_value('four_technical_build.l528c27'),'training':study_value('four_technical_build.l528c89'),
            'transfer_coverage':study_value('four_technical_build.l529c32'),'stitch_z':study_value('four_technical_build.l529c88'),
            'window_starts':study_value('four_technical_build.l530c28'),'pair_factorial':study_value('four_technical_build.l530c80'),
            'pooled_pair':study_value('four_technical_build.l531c26')}
    titles['training_loss']=study_value('four_technical_build.l532c28')
    cards=''.join(f'<section><h2>{html.escape(title)}</h2><img src="four_technical_{name}.svg" alt="{html.escape(title)}"></section>' for name,title in titles.items())
    (FIG/'four_technical_gallery.html').write_text(study_value('four_technical_build.l534c51')+cards+'</html>')
    print(json.dumps(dict(state=result['state'],checks=dict(CHECKS),gallery=str(FIG/'four_technical_gallery.html')),ensure_ascii=False,indent=2))


if __name__=='__main__':main()
