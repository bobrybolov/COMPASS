"""Standard Matplotlib rendering of checksum-committed CHECK summaries, no scientific execution."""
from study_inputs import study_value
import argparse
from pathlib import Path
import hashlib,json,os
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

ANIMALS=[study_value('check_figures.l10c9'),study_value('check_figures.l10c18'),study_value('check_figures.l10c27'),study_value('check_figures.l10c38')];AGES=['1w','4w','6w','8w'];TARGETS=['488_soma','647_soma','DAPI_nucleus'];NAMES=['TH','NeuN','DAPI']
MODELS=['A','B3600','B7200','C','D'];COLORS=['#b76c27','#bd358a','#278a63','#426eb3']


def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()

def render(run):
    folder=run/'check';commit=json.loads((folder/'report-commit.json').read_text());assert all(sha(folder/n)==s for n,s in commit['files'].items())
    report=json.loads((folder/'report.json').read_text());summary=report['metric_summaries'];out=folder/'figures';out.mkdir(exist_ok=True);files={}
    state=f"{report['state']} · {report['completed']}/{report['expected']} inference fields"
    lookup={(r['animal'],r['target'],r['model'],r['input'],r['space'],round(r['IoU_threshold']*100)):r for r in summary}
    def get(a,t,m,i,space,k):return lookup.get((a,t,m,i,space,k))
    def value(a,t,m,i,space,k,key='AP_micro_full'):
        r=get(a,t,m,i,space,k);return r[key] if r else None
    def save(fig,name):
        for ext in ['svg','png']:
            p=out/(name+'.'+ext);temp=p.with_suffix('.partial');fig.savefig(temp,format=ext,dpi=180);temp.replace(p);files[p.name]=sha(p)
        plt.close(fig)
    plt.rcParams.update({'font.size':9,'axes.spines.top':False,'axes.spines.right':False,'svg.fonttype':'none'})
    for metric,label in [('AP_micro_full','AP micro = ΣTP / Σ(TP+FP+FN)'),('AP_field_mean_full','Mean field AP (four fields per animal)')]:
        fig,axes=plt.subplots(2,2,figsize=(9,8),layout='constrained')
        for row,space in enumerate(['XY','3D']):
            for col,k in enumerate([50,75]):
                ax=axes[row,col];n=0
                for ai,a in enumerate(ANIMALS):
                    for ti,t in enumerate(TARGETS):
                        for m,marker in [('BASE','o'),('LOCAL_'+a,'s')]:
                            raw=value(a,t,m,'RAW',space,k,metric);w=value(a,t,m,'W',space,k,metric)
                            if raw is not None and w is not None:ax.scatter(raw,w,c=[['#2b8c3e','#bc4b4b','#3d66b4'][ti]],marker=marker,s=30,alpha=.8);n+=1
                ax.plot([0,1],[0,1],color='#aaaaaa',lw=.8);ax.set(xlim=(-.03,1.03),ylim=(-.03,1.03),xlabel='RAW',ylabel='W',title=f'{space} AP{k} · paired {n}/24');ax.grid(alpha=.15)
        fig.suptitle('RAW versus W · '+label+'\n'+state+' · circles BASE, squares own LOCAL; green TH/red NeuN/blue DAPI',fontsize=10)
        save(fig,'raw-W-'+('micro' if metric=='AP_micro_full' else 'field-mean'))
    for space in ['XY','3D']:
        for k in [50,75]:
            fig,axes=plt.subplots(1,3,figsize=(13,4.8),layout='constrained')
            for ti,(t,ax) in enumerate(zip(TARGETS,axes)):
                matrix=np.full((4,4),np.nan)
                for donor in range(4):
                    for dest in range(4):
                        v=value(ANIMALS[dest],t,'LOCAL_'+ANIMALS[donor],'W',space,k)
                        if v is not None:matrix[donor,dest]=v
                ax.imshow(np.ma.masked_invalid(matrix),vmin=0,vmax=1,cmap='viridis');ax.set(xticks=range(4),xticklabels=AGES,yticks=range(4),yticklabels=AGES,xlabel='CHECK animal',ylabel='LOCAL donor TRAIN animal',title=NAMES[ti])
                for donor in range(4):
                    for dest in range(4):
                        r=get(ANIMALS[dest],t,'LOCAL_'+ANIMALS[donor],'W',space,k);v=r['AP_micro_full'];fm=r['AP_field_mean_full']
                        text=f'{v:.3f}\nmean {fm:.3f}\n{r["fields"]}/4' if v is not None and fm is not None else f'NA\n{r["fields"]}/4'
                        ax.text(dest,donor,text,ha='center',va='center',fontsize=8,color='white' if v is not None and v<.6 else '#222222')
            fig.suptitle(f'W transfer 4×4 · fixed G0 · {space} AP{k} micro + separate field mean\n{state} · diagonal: same-animal heldout CZI; other cells: different-animal CHECK',fontsize=10)
            save(fig,f'transfer-{space}-{k}')
            fig,axes=plt.subplots(1,3,figsize=(13,4.8),layout='constrained')
            for ti,(t,ax) in enumerate(zip(TARGETS,axes)):
                for ai,a in enumerate(ANIMALS):
                    y=[value(a,t,m,'W',space,k) for m in MODELS];x=np.arange(len(MODELS))+(ai-1.5)*.07
                    available=[j for j,v in enumerate(y) if v is not None]
                    ax.scatter(x[available],[y[j] for j in available],color=COLORS[ai],s=30,label=AGES[ai])
                ax.set(ylim=(-.04,1.04),xticks=range(5),xticklabels=MODELS,ylabel=f'{space} AP{k} micro',title=NAMES[ti]);ax.tick_params(axis='x',labelsize=8);ax.grid(axis='y',alpha=.2)
                if ti==0:ax.legend(frameon=False,ncol=4,fontsize=8)
            fig.suptitle(f'Frozen A/B/C/D comparison · W, fixed G0 · {state}\nA: BASE→old2; B: BASE→all4; C: A→all4; D: A→old2. Only complete four-field animal points shown; blank = NA.',fontsize=10)
            save(fig,f'branches-{space}-{k}')
    fig,axes=plt.subplots(1,2,figsize=(11,4.6),layout='constrained')
    exposures={r['model']:r for r in report['model_exposure'] if r['target']==TARGETS[0] and r['model'] in MODELS}
    matrix=np.array([[exposures[m]['updates_per_animal_cumulative'].get(a,0) for a in ANIMALS] for m in MODELS])
    axes[0].imshow(matrix,vmin=0,vmax=max(matrix.max(),1),cmap='Blues',aspect='auto');axes[0].set(xticks=range(4),xticklabels=AGES,yticks=range(5),yticklabels=MODELS,title='Cumulative optimizer updates allocated per animal')
    for i in range(5):
        for j in range(4):axes[0].text(j,i,str(int(matrix[i,j])),ha='center',va='center',color='white' if matrix[i,j]>matrix.max()*.65 else '#222222')
    axes[1].axis('off');lines=['Dose comparison boundaries','', 'Equal additional updates: A, B3600, C, D = 3600.', 'Equal cumulative updates: B7200, C, D = 7200.', 'A and B7200: 1800 updates per trained animal.', '', 'C old/young exposure: 2700 / 900 per animal.', 'D old/young exposure: 3600 / 0 per animal.', '', 'TRAIN and CHECK CZI are disjoint.', 'Four mice are descriptive biological units.', 'CPSAM pretraining is outside this fine-tune dose.', 'LOCAL historical models are not dose-matched.', 'Cells describe endpoints, not partial training progress.']
    axes[1].text(0,1,'\n'.join(lines),va='top',fontsize=10);fig.suptitle('Prescribed endpoint exposure, initialization and dose · '+state,fontsize=10);save(fig,'training-exposure-dose')
    for key,title in [('P10_signed_density_error_available_mm3','Signed prediction − GT density error (mm⁻³)'),('P10_absolute_density_error_available_mm3','Sum absolute field count errors / summed P10 volume (mm⁻³)')]:
        fig,axes=plt.subplots(1,3,figsize=(13,4.6),layout='constrained');models=['BASE','LOCAL',*MODELS]
        for ti,(t,ax) in enumerate(zip(TARGETS,axes)):
            for ai,a in enumerate(ANIMALS):
                values=[]
                for m in models:
                    r=get(a,t,'LOCAL_'+a if m=='LOCAL' else m,'W','3D',50);values.append(r[key] if r and r['fields']==study_value('check_figures.l83c118') else None)
                good=[i for i,v in enumerate(values) if v is not None];ax.scatter(np.array(good)+(ai-1.5)*.07,[values[i] for i in good],color=COLORS[ai],s=30,label=AGES[ai])
            ax.axhline(0,color='#aaaaaa',lw=.8);ax.set(xticks=range(len(models)),xticklabels=models,title=NAMES[ti],ylabel='mm⁻³');ax.tick_params(axis='x',labelrotation=35);ax.grid(axis='y',alpha=.2)
            if ti==0:ax.legend(frameon=False,ncol=4,fontsize=8)
        fig.suptitle(title+'\n'+state+' · common TRAIN P10 on nine annotated planes; no automatic exclusion',fontsize=10);save(fig,'density-'+('signed' if 'signed' in key else 'absolute'))
    manifest=dict(schema='article.check-figure-manifest/1',plan_id=report['plan_id'],state=report['state'],completed=report['completed'],expected=report['expected'],
        publication_commit_sha256=sha(folder/'report-commit.json'),source_report_sha256=sha(folder/'report.json'),operator_sha256=sha(Path(__file__)),
        matplotlib=matplotlib.__version__,numpy=np.__version__,files=files,scientific_qualification=False,unavailable_values_rendered_as_NA=True)
    p=out/'manifest.json';tmp=p.with_suffix('.partial');tmp.write_text(json.dumps(manifest,indent=2));tmp.replace(p);print('CHECK_FIGURES',len(files),state,flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);render(p.parse_args().run)
