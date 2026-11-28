"""Tabulate verified server extent/method evidence; full-acquired NA stays explicit."""
from study_inputs import study_value
from pathlib import Path
import csv,json,hashlib
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
matplotlib.rcParams['svg.hashsalt']='compass-four-extent'

ROOT=Path(__file__).resolve().parents[1]
DATA=ROOT/'07_tables/data';SNAP=DATA/'four_technical_server_20261127';FIG=ROOT/'06_figures/export'


def table(path,rows):
    with path.open('w',newline='') as out:
        w=csv.DictWriter(out,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)


def main(p=SNAP/'check-extent-report.json', methods_path=SNAP/'check-methods-report.json'):
    report=json.loads(p.read_text());assert len(report['rows'])==study_value('four_technical_extent.l20c65') and report['full_acquired']==sum(r['state']=='FULL_ACQUIRED_COMPARISON' for r in report['rows'])
    rows=[]
    for r in report['rows']:
        full=r['state']=='FULL_ACQUIRED_COMPARISON';s=r['metrics_on_shared_nine'];g=r['P10_on_shared_nine'];o=r['observed']
        assert o['mask_volume_core_nine_um3']==o['mask_volume_core_extended_um3']
        row=dict(animal=r['animal'],case=r['case'],target=r['target'],state=r['state'],extent_method='G0',extent_profile_scope='FIXED_DEFAULT_G0_NOT_TRAIN_SELECTED_PROFILES',observed_planes=len(r['z']),full_acquired_planes=len(r['full_acquired_z']),
            AP50_nine=s['nine']['AP50'],AP50_extended_on_shared9=s['extended']['AP50'],AP50_full_on_shared9=s['extended']['AP50'] if full else None,
            full_metric_reason=None if full else 'NA_FULL_XY_NOT_AVAILABLE',N_nine=o['N_nine'],N_extended=o['N_extended'],N_extended_intersecting_nine=o['N_extended_intersecting_nine'],
            N_P10_nine=g['nine']['N'],N_P10_extended_on_shared9=g['extended']['N'],delta_N_P10=g['extended']['N']-g['nine']['N'],
            delta_AP50_on_shared9=s['extended']['AP50']-s['nine']['AP50'] if s['extended']['AP50'] is not None and s['nine']['AP50'] is not None else None,
            N_outside_exclusive=o['N_outside_exclusive'],N_outside_with_core_overlap=o['N_outside_with_core_overlap'],mask_volume_outside_um3=o['mask_volume_outside_um3'],
            observed_volume_outside_um3=o['observed_volume_outside_um3'],accuracy_outside=None,accuracy_outside_reason=r['accuracy_outside_reason'],
            source_report_sha256=hashlib.sha256(p.read_bytes()).hexdigest())
        rows.append(row)
    table(DATA/'four_technical_extent_fields.csv',rows)
    methods=json.loads(methods_path.read_text());assert methods['TRAIN_choices']==study_value('four_technical_extent.l35c82') and methods['CHECK_profile_matches']==study_value('four_technical_extent.l35c123')
    choices=[{k:r[k] for k in ['animal','target','method','TRAIN_mean_AP50','selected_set_sha256','profile_file_sha256','profile_content_digest','selection_sha256','CHECK_fields_verified']} for r in methods['choices']]
    table(DATA/'four_technical_method_choices.csv',choices);table(DATA/'four_technical_method_check_bindings.csv',methods['fields'])
    full=[r for r in rows if r['state']=='FULL_ACQUIRED_COMPARISON'];fig,axes=plt.subplots(1,2,figsize=(13,4.3),layout='constrained')
    colors={'488_soma':'#2b8c3e','647_soma':'#bc4b4b','DAPI_nucleus':'#3d66b4'}
    labels={'488_soma':'TH','647_soma':'NeuN','DAPI_nucleus':'DAPI'}
    age_order={study_value('four_technical_extent.l41c15'):0,study_value('four_technical_extent.l41c26'):1,study_value('four_technical_extent.l41c37'):2,study_value('four_technical_extent.l41c50'):3};age_labels={study_value('four_technical_extent.l41c74'):'1w',study_value('four_technical_extent.l41c88'):'4w',study_value('four_technical_extent.l41c102'):'6w',study_value('four_technical_extent.l41c118'):'8w'}
    cases=sorted({(r['animal'],r['case']) for r in full},key=lambda k:(age_order[k[0]],k[1]));positions={k:i for i,k in enumerate(cases)}
    tick_labels=[age_labels[a]+str(1+sum(b==a for b,_ in cases[:i])) for i,(a,_) in enumerate(cases)]
    for i,t in enumerate(colors):
        selected=[r for r in full if r['target']==t];x=np.array([positions[r['animal'],r['case']] for r in selected])+(i-1)*.12
        axes[0].scatter(x,[r['delta_N_P10'] for r in selected],s=32,color=colors[t],label=labels[t],alpha=.8)
        axes[1].scatter(x,[r['mask_volume_outside_um3']/1000 for r in selected],s=32,color=colors[t],alpha=.8)
    for ax in axes:
        for j in range(1,len(cases)):
            if cases[j][0]!=cases[j-1][0]:ax.axvline(j-.5,color='#bbbbbb',lw=.8)
        ax.set_xticks(range(len(cases)),tick_labels,rotation=40);ax.grid(axis='y',alpha=.2)
    axes[0].axhline(0,color='#888888',lw=.8);axes[0].set(ylabel='Δ N P10 on shared nine planes',title=f'9 versus all acquired Z ({len(full)}/48 field–channel pairs)')
    axes[1].set(ylabel='Predicted mask outside nine planes (10³ µm³)',title='Outside annotation: descriptive volume only')
    axes[0].legend(frameon=False,ncol=3,loc='upper left');fig.suptitle('Same local XY, fixed G0; no ground truth outside annotated nine planes',fontsize=10)
    for suffix in ['svg','png']:
        fig.savefig(FIG/('four_technical_acquired_extent.'+suffix),dpi=180,metadata={'Date':None} if suffix=='svg' else {})
    plt.close(fig)
    proof=dict(source_report_sha256=hashlib.sha256(p.read_bytes()).hexdigest(),methods_report_sha256=hashlib.sha256(methods_path.read_bytes()).hexdigest(),fields=study_value('four_technical_extent.l58c162'),full_acquired=len(full),context_only=48-len(full),TRAIN_choices=12,CHECK_profile_matches=48,
        full_pairs_delta_P10_zero=sum(r['delta_N_P10']==0 for r in full),all_pairs_AP50_unchanged=sum(r['delta_AP50_on_shared9']==0 for r in rows),
        scientific_qualification=False,GT_scope='NINE_ANNOTATED_PLANES_ONLY',files={})
    for path in [DATA/'four_technical_extent_fields.csv',DATA/'four_technical_method_choices.csv',DATA/'four_technical_method_check_bindings.csv',FIG/'four_technical_acquired_extent.svg',FIG/'four_technical_acquired_extent.png']:
        proof['files'][str(path.relative_to(ROOT))]=hashlib.sha256(path.read_bytes()).hexdigest()
    (DATA/'four_technical_extent_verification.json').write_text(json.dumps(proof,indent=2))
    print(json.dumps({k:v for k,v in proof.items() if k!='files'},indent=2))

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--report',type=Path,default=SNAP/'check-extent-report.json')
    parser.add_argument('--methods',type=Path,default=SNAP/'check-methods-report.json')
    args=parser.parse_args()
    main(args.report,args.methods)
