"""Sensitivity to diagnostic rules and the observed spread between source files."""
from study_inputs import study_value
import argparse,csv
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from article_gallery import savefig,records,COL,ANIMALS
from window_publish import MARK,WEEKS
P=Path(__file__).resolve().parents[2]
QC=['ALL_IDS','GEOMETRY_FRAGMENTED','LOW_AXIAL_SUPPORT','LOW_CONTRAST','LOW_MARGIN','UNION_4']
def main(area,strat,tag):
    rows=records(area/'animal-domains.csv');groups=records(strat/'strata.csv')
    figs=P/'06_figures/export'
    fields=[study_value('diagnostic_figures.l15c12'),study_value('diagnostic_figures.l15c21'),study_value('diagnostic_figures.l15c42'),study_value('diagnostic_figures.l15c59'),study_value('diagnostic_figures.l15c78'),study_value('diagnostic_figures.l15c104')]
    f,axes=plt.subplots(3,3,figsize=(15,9.2),layout='constrained',sharex=True)
    for j,(t,domain) in enumerate([('TH','DONOR_MASK'),('NeuN','DONOR_MASK'),('DAPI','GEOMETRIC')]):
        for a,color in zip(ANIMALS,COL):
            for i,(vcol,scale,title) in enumerate([('N',1,study_value('diagnostic_figures.l19c58')),('V_um3',1e9,study_value('diagnostic_figures.l19c98')),('density_mm3',1000,study_value('diagnostic_figures.l19c140'))]):
                ax=axes[i,j];vv=[]
                for qc in QC:
                    selected=[r for r in rows if r['animal']==a and r['channel']==t and r['domain']==domain and r['zone']=='whole' and
                              r['qc']==qc and r['donor_qc']==(qc if domain=='DONOR_MASK' else 'ALL_IDS') and r['min_z']=='3']
                    assert len(selected)==1
                    vv.append(float(selected[0][vcol])/scale if selected[0][vcol] else np.nan)
                ax.plot(range(len(QC)),vv,marker='.',lw=1,color=color,label=str(WEEKS[a])+study_value('diagnostic_figures.l26c90'))
                ax.set_ylabel(title);ax.set_xticks(range(len(QC)),labels=fields,rotation=27,ha='right',fontsize=8)
                if i==0:ax.set_title(t+(study_value('diagnostic_figures.l28c40') if j==0 else study_value('diagnostic_figures.l28c77') if j==1 else study_value('diagnostic_figures.l28c114')))
    axes[0,0].legend(fontsize=8)
    f.suptitle(study_value('diagnostic_figures.l30c15'))
    savefig(f,figs,'four_qc_reasons_'+tag)
    f,axes=plt.subplots(2,3,figsize=(12,6.7),layout='constrained')
    for j,t in enumerate(MARK.values()):
        for i,(kind,label) in enumerate([('CZI',study_value('diagnostic_figures.l34c48')),('MODE',study_value('diagnostic_figures.l34c81'))]):
            ax=axes[i,j]
            for n,a in enumerate(ANIMALS):
                cuts=sorted([float(r['density_mm3'])/1000 for r in groups if r['animal']==a and r['channel']==t and r['domain']=='GEOMETRIC' and
                    r['group']==kind and r['zone']=='whole' and r['qc']=='UNION_4' and r['donor_qc']=='ALL_IDS' and r['density_mm3']])
                if cuts:
                    ax.scatter(n+np.linspace(-.18,.18,len(cuts)),cuts,s=16,c=COL[n],alpha=.65)
                agg=next(r for r in rows if r['animal']==a and r['channel']==t and r['domain']=='GEOMETRIC' and r['zone']=='whole' and
                            r['qc']=='UNION_4' and r['donor_qc']=='ALL_IDS' and r['min_z']=='3')
                if agg['density_mm3']:ax.plot(n,float(agg['density_mm3'])/1000,'k_',ms=16)
            ax.set(xticks=range(4),xticklabels=list(WEEKS.values()),xlabel=study_value('diagnostic_figures.l44c75'),ylabel=study_value('diagnostic_figures.l44c97'),title=t+' · '+label)
    f.suptitle(study_value('diagnostic_figures.l45c15'))
    savefig(f,figs,'four_czi_mode_spread_'+tag)
if __name__=='__main__':
    a=argparse.ArgumentParser();a.add_argument('area',type=Path);a.add_argument('strat',type=Path);a.add_argument('tag');main(**vars(a.parse_args()))
