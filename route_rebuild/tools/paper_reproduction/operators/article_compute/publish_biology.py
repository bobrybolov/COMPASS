"""Publish verified registered-cohort measurements and reproduce the archive's pair numbers."""
from study_inputs import study_value
import argparse
from collections import defaultdict
import csv
import hashlib
import html
import json
import math
import shutil
from pathlib import Path
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

PAPER=Path(__file__).resolve().parents[2]
ORDER=(study_value('publish_biology.l17c7'),study_value('publish_biology.l17c16'),study_value('publish_biology.l17c25'),study_value('publish_biology.l17c36'))
DAYS=(1,4,6,8)
MARKERS=('TH','NeuN','DAPI')
COLORS=('#183c72','#338c88','#e08339','#794f8e')

def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def read_csv(path):
    with path.open(encoding='utf8',newline='') as f:return list(csv.DictReader(f))
def emit_csv(path,data):
    with path.open('w',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(data[0]),lineterminator='\n');w.writeheader();w.writerows(data)
def label(t):return 'NeuN' if t=='TH' else 'DAPI'
def main(data):
    receipt=json.loads((data/'receipt.json').read_bytes())
    fields=receipt['fields'];branch=receipt.get('model_branch','LOCAL')
    if fields!=receipt['roster'] or not study_value('publish_biology.l32c40')<=fields<=study_value('publish_biology.l32c53'):raise ValueError('Incomplete field roster')
    cohort_name='four_registered' if (fields,branch)==(study_value('publish_biology.l33c55'),'LOCAL') else f'four_domains_{branch}_{fields}'
    out=PAPER/'07_tables/data'/cohort_name;out.mkdir(exist_ok=True)
    for name,checksum in receipt['files'].items():
        path=data/name
        if sha(path)!=checksum:raise ValueError('Changed table '+name)
        shutil.copyfile(path,out/name)
    shutil.copyfile(data/'receipt.json',out/'receipt.json')
    figures=PAPER/'06_figures/export';figures.mkdir(exist_ok=True)
    animals=read_csv(out/'animal-domains.csv')
    def lookup(animal,target,domain,zone='whole',qc='UNION_4',donor_qc=None):
        dq=donor_qc or (qc if domain=='DONOR_MASK' else 'ALL_IDS')
        rows=[r for r in animals if r['animal']==animal and r['channel']==target and r['domain']==domain and
              r['zone']==zone and r['qc']==qc and r['donor_qc']==dq and r['min_z']=='3']
        if len(rows)!=1:raise ValueError((animal,target,domain,zone))
        return rows[0]
    hist={(study_value('publish_biology.l48c11'),'TH'):(study_value('publish_biology.l48c29'),study_value('publish_biology.l48c35')),(study_value('publish_biology.l48c44'),'TH'):(study_value('publish_biology.l48c60'),study_value('publish_biology.l48c66')),
          (study_value('publish_biology.l49c11'),'NeuN'):(study_value('publish_biology.l49c31'),study_value('publish_biology.l49c37')),(study_value('publish_biology.l49c46'),'NeuN'):(study_value('publish_biology.l49c64'),study_value('publish_biology.l49c70'))}
    for (a,t),expected in (hist.items() if branch=='LOCAL' else []):
        actual=tuple(round(float(lookup(a,t,domain)['density_mm3'])) for domain in ('DONOR_FRAME','DONOR_MASK'))
        if actual!=expected:raise ValueError(('Historical pair changed',a,t,actual,expected))
    for a in ORDER:
        for t in MARKERS:
            r=lookup(a,t,'TISSUE')
            if not r['fields_observed']=='0' and not r['density_mm3']:raise ValueError('Inconsistent tissue')
            for qc in ('ALL_IDS','UNION_4'):
                vals=[lookup(a,t,'GEOMETRIC',z,qc) for z in ('whole','inner','edge')]
                for key in ['N','V_um3','N40','V40_um3']:
                    if not math.isclose(float(vals[0][key]),float(vals[1][key])+float(vals[2][key]),rel_tol=1e-9,abs_tol=1e-6):raise ValueError('Nonadditive zones')
    fig,axs=plt.subplots(2,3,figsize=(13,7.6),layout='constrained')
    for j,t in enumerate(MARKERS):
        ax=axs[0,j]
        for i,(zone,name) in enumerate(zip(('whole','inner','edge'),(study_value('publish_biology.l64c69'),study_value('publish_biology.l64c94'),study_value('publish_biology.l64c113')))):
            vals=[float(lookup(a,t,'GEOMETRIC',zone)['density_mm3'])/1000 for a in ORDER]
            ax.scatter(np.arange(4)+(i-1)*.16,vals,s=42,label=name,color=('#163956','#1d927f','#d38038')[i])
        ax.set_title(t);ax.set_ylabel(study_value('publish_biology.l67c38'));ax.set_ylim(bottom=0)
        if j==0:ax.legend(fontsize=8)
    for j,t in enumerate(MARKERS[:2]):
        ax=axs[1,j]
        for i,(domain,title) in enumerate([('GEOMETRIC',study_value('publish_biology.l71c56')),('DONOR_FRAME',study_value('publish_biology.l71c90')+label(t)),('DONOR_MASK',study_value('publish_biology.l71c128')+label(t))]):
            vals=[float(lookup(a,t,domain)['density_mm3'])/1000 for a in ORDER]
            ax.scatter(np.arange(4)+(i-1)*.16,vals,s=42,label=title,color=('#163956','#8276a3','#d38038')[i])
        ax.set_ylim(bottom=0);ax.set_title(t+study_value('publish_biology.l74c45')+label(t));ax.set_ylabel(study_value('publish_biology.l74c76'));ax.legend(fontsize=8)
    measures=read_csv(out/'overlap-fields.csv');over=[]
    for a in ORDER:
        rr=[r for r in measures if r['animal']==a and r['zone']=='inner' and r['qc']=='UNION_4' and r['donor_qc']=='ALL_IDS']
        n=sum(int(r['nuclei']) for r in rr);no=sum(int(r['no_common_core_voxel']) for r in rr);v=sum(float(r['volume_um3']) for r in rr)
        over.append(dict(animal=a,nuclei=n,no_overlap=no,fraction=no/n if n else None,volume_um3=v,density_mm3=1e9*no/v,fields=len(rr)))
    emit_csv(out/'overlap-animal.csv',over)
    ax=axs[1,2];ax.scatter(np.arange(4),[100*r['fraction'] for r in over],color=COLORS,s=58)
    ax.set_title(study_value('publish_biology.l82c17'));ax.set_ylabel(study_value('publish_biology.l82c83'));ax.set_ylim(0,100)
    for ax in axs.flat:
        ax.spines[['top','right']].set_visible(False);ax.set_xticks(range(4),DAYS);ax.set_xlabel(study_value('publish_biology.l84c97'));ax.grid(axis='y',alpha=.18)
    f=figures/(cohort_name+'_domains.svg');fig.savefig(f);fig.savefig(f.with_suffix('.png'),dpi=170);plt.close(fig)
    fig,axs=plt.subplots(2,3,figsize=(12,6.6),layout='constrained')
    for ix,t in enumerate(MARKERS[:2]):
        keys=[('ALL_IDS','ALL_IDS'),('UNION_4','ALL_IDS'),('UNION_4','UNION_4')]
        for j,(col,name) in enumerate([('N',study_value('publish_biology.l89c44')),('V_um3',study_value('publish_biology.l89c80')),('density_mm3',study_value('publish_biology.l89c147'))]):
            ax=axs[ix,j]
            for k,a in enumerate(ORDER):
                vals=[float(lookup(a,t,'DONOR_MASK',qc=qc,donor_qc=dq)[col]) for qc,dq in keys]
                ax.plot(range(3),np.array(vals)/(1e9 if col=='V_um3' else 1000 if col=='density_mm3' else 1),marker='o',color=COLORS[k],label=(f'{DAYS[k]}' + study_value('publish_biology.l93c142part1')))
            ax.set_title(t+study_value('publish_biology.l94c27')+label(t));ax.set_ylabel(name);ax.set_ylim(bottom=0);ax.spines[['top','right']].set_visible(False)
            ax.set_xticks(range(3),(study_value('publish_biology.l95c36'),study_value('publish_biology.l95c45'),study_value('publish_biology.l95c59')),fontsize=8)
            if (ix,j)==(0,0):ax.legend(fontsize=8)
    f=figures/(cohort_name+'_qc.svg');fig.savefig(f);fig.savefig(f.with_suffix('.png'),dpi=170);plt.close(fig)
    if cohort_name!='four_registered':return
    vals={a:{t:lookup(a,t,'DONOR_MASK') for t in MARKERS[:2]} for a in ORDER}
    doc=[study_value('publish_biology.l100c9'), '',
         study_value('publish_biology.l101c9'), '',
         study_value('publish_biology.l102c9'),
         '|---:|---:|---:|---:|']
    for i,a in enumerate(ORDER):
        cells=[f"{round(float(vals[a][t]['density_mm3'])):,}".replace(',',' ') for t in MARKERS[:2]]
        doc.append(f"| {DAYS[i]} | {vals[a]['TH']['fields_observed']} | {cells[0]} | {cells[1]} |")
    doc+=['',study_value('publish_biology.l107c13'),
          '',study_value('publish_biology.l108c13'),
          '',study_value('publish_biology.l109c13'),
          '',study_value('publish_biology.l110c13')]
    (PAPER/'03_evidence/FOUR_REGISTERED_MEASUREMENTS_20261127.md').write_text('\n'.join(doc)+'\n')
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('tables',type=Path);main(ap.parse_args().tables)
