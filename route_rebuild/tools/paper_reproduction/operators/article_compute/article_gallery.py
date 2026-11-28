"""Render a manuscript gallery only from hash-verified scientific tables."""
from study_inputs import study_value
import argparse
import csv
import gzip
import html
import json
import math
from pathlib import Path
import shutil
from collections import Counter,defaultdict
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from window_publish import checksum,read,table,WEEKS,MARK

PAPER=Path(__file__).resolve().parents[2]
COL=['#335777','#358f90','#bf813c','#855c81']
ANIMALS=list(WEEKS)
def records(p):
    with (gzip.open(p,'rt') if p.suffix=='.gz' else p.open()) as f:return list(csv.DictReader(f))
def savefig(f,d,name):
    with plt.rc_context({'svg.hashsalt':name}):
        f.savefig(d/(name+'.svg'),dpi=175,metadata={'Date':None})
        f.savefig(d/(name+'.png'),dpi=175)
    plt.close(f)
def expose(src,dest):
    stamp=read(src/'receipt.json');dest.mkdir(exist_ok=True,parents=True)
    for fname,sha in stamp['artifacts'].items():
        if checksum(src/fname)!=sha:raise ValueError('Returned profile table changed '+fname)
        shutil.copyfile(src/fname,dest/fname)
    shutil.copyfile(src/'receipt.json',dest/'receipt.json')
    return stamp

def profile_domains(cards, coverage, target_dir, tag):
    """Compare P10, its complement, and the full window with one fitted model."""
    from matplotlib.patches import Patch
    zones=('inner','edge','whole')
    models=('MORPHOLOGY','MORPHOLOGY_PLUS_RELATIVE_PERCENTILE')
    names=(study_value('article_gallery.l40c11'),study_value('article_gallery.l40c24'))
    fig,axes=plt.subplots(2,3,figsize=(15,8.4),sharey=True,layout='constrained')
    colors=plt.get_cmap('tab10')
    comp_ids=set()
    summary={(r['target'],r['space'],r['animal'],r['zone']):r for r in coverage if r['qc']=='UNION_4'}
    counts=defaultdict(dict)
    for r in cards:
        if r['qc']=='UNION_4':
            component=int(r['component'])
            counts[r['target'],r['space'],r['animal'],r['zone']][component]=int(r['assigned_count'])
            comp_ids.add(component)
    for row,space in enumerate(models):
        for col,(t,marker) in enumerate(MARK.items()):
            axis=axes[row,col]
            for i,a in enumerate(ANIMALS):
                keys=[(t,space,a,z) for z in zones]
                for name in ('all_anchors','eligible','assigned'):
                    values=[int(summary[k][name]) for k in keys]
                    if values[0]+values[1]!=values[2]:
                        raise ValueError(f'Profile zones do not sum for {a} {t} {space} {name}')
                for j,k in enumerate(keys):
                    x=4*i+j
                    e=int(summary[k]['eligible'])
                    assigned=int(summary[k]['assigned'])
                    if sum(counts[k].values())!=assigned or assigned>e:
                        raise ValueError(f'Profile coverage differs from component assignments in {k}')
                    if not e:
                        axis.plot(x,3,marker='x',ms=5,color='#484848')
                        continue
                    bottom=0
                    for comp,count in sorted(counts[k].items()):
                        height=100*count/e
                        axis.bar(x,height,bottom=bottom,width=.81,color=colors(comp))
                        bottom+=height
                    if assigned<e:
                        axis.bar(x,100-bottom,bottom=bottom,width=.81,facecolor='#f2f2f0',edgecolor='#aaa',hatch='//',linewidth=.5)
                axis.text(4*i+1,-.17,(f'{WEEKS[a]}' + study_value('article_gallery.l76c37part1')),transform=axis.get_xaxis_transform(),
                          ha='center',va='top',fontsize=9)
            axis.set(xticks=[4*i+j for i in range(4) for j in range(3)],xticklabels=[study_value('article_gallery.l78c85'),study_value('article_gallery.l78c90'),study_value('article_gallery.l78c95')]*4,
                     yticks=range(0,101,25),ylim=(0,103),xlim=(-.8,14.8),title=marker+' · '+names[row])
            if all(summary[t,space,a,'inner']['fit_state']=='INSUFFICIENT_SUPPORT' for a in ANIMALS):
                axis.text(.5,.50,study_value('article_gallery.l81c33'),transform=axis.transAxes,ha='center',fontsize=9)
            axis.tick_params(axis='x',length=0,pad=4,labelsize=8)
            if col==0:axis.set_ylabel(study_value('article_gallery.l83c38'))
    fig.suptitle(study_value('article_gallery.l84c17'))
    handles=[Patch(facecolor=colors(k),label=(study_value('article_gallery.l86c45part0') + f'{k}')) for k in sorted(comp_ids)]
    handles.append(Patch(facecolor='#f2f2f0',edgecolor='#aaa',hatch='//',label=study_value('article_gallery.l87c79')))
    axes[1,1].legend(handles=handles,loc='upper center',bbox_to_anchor=(.5,-.30),ncol=min(len(handles),5),
                     fontsize=8,frameon=False)
    savefig(fig,target_dir,'four_profile_domains_'+tag)

def profile_fig(out,gallery,tag,branch):
    from profile_coverage import publish
    interpreted=out.parent/('four_profile_estimates_'+tag)
    publish(out,interpreted)
    cards=records(interpreted/'components.csv');coverage=records(out/'coverage.csv')
    chs=tuple(MARK);spaces=['MORPHOLOGY','MORPHOLOGY_PLUS_RELATIVE_PERCENTILE']
    f,axes=plt.subplots(2,3,figsize=(14,8.5),layout='constrained',sharey=True)
    colors=plt.get_cmap('tab10')
    for j,t in enumerate(chs):
        for i,space in enumerate(spaces):
            ax=axes[i,j]
            rr=[v for v in cards if v['target']==t and v['space']==space and v['zone']=='inner' and v['qc']=='UNION_4']
            cr=[v for v in coverage if v['target']==t and v['space']==space and v['zone']=='inner' and v['qc']=='UNION_4']
            for ix,a in enumerate(ANIMALS):
                found=next(v for v in cr if v['animal']==a)
                e=int(found['eligible']);n=int(found['assigned']);bottom=0
                if e:
                    for v in sorted((v for v in rr if v['animal']==a),key=lambda x:int(x['component'])):
                        pct=100*int(v['assigned_count'])/e;ax.bar(ix,pct,bottom=bottom,color=colors(int(v['component'])),width=.68)
                        bottom+=pct
                    ax.bar(ix,100-bottom,bottom=bottom,facecolor='#eeeeee',edgecolor='#bdbdbd',hatch='//',linewidth=.5,width=.68)
                ax.text(ix,103,f'{n}/{e}',ha='center',fontsize=8)
            ax.set(xticks=range(4),xticklabels=list(WEEKS.values()),xlabel=study_value('article_gallery.l114c75'),ylim=(0,115),
                   title=MARK[t]+(study_value('article_gallery.l115c34') if i==0 else study_value('article_gallery.l115c64')))
            if all(v['fit_state']=='INSUFFICIENT_SUPPORT' for v in cr):
                ax.text(.5,.50,study_value('article_gallery.l117c31'),transform=ax.transAxes,ha='center',fontsize=9)
            if j==0:ax.set_ylabel(study_value('article_gallery.l118c34'))
    f.suptitle((study_value('article_gallery.l119c16') if branch=='LOCAL' else study_value('article_gallery.l119c74'))+study_value('article_gallery.l119c121'))
    savefig(f,gallery,'four_profiles_'+tag)
    if tag.endswith(study_value('article_gallery.l121c20')):
        profile_domains(cards,coverage,gallery,tag)
    if not (out/'TH-axial-shape.csv.gz').exists():return
    shape=records(out/'TH-axial-shape.csv.gz');f,axes=plt.subplots(1,3,figsize=(12,4.2),layout='constrained')
    for j,(key,title) in enumerate([('volume_um3',study_value('article_gallery.l125c50')),('axis_ratio_L1_L2',study_value('article_gallery.l125c97')),('bbox_extent',study_value('article_gallery.l125c164'))]):
        ax=axes[j]
        for ix,a in enumerate(ANIMALS):
            for k,z in enumerate(('3','4','5+')):
                v=[float(x[key]) for x in shape if x['animal']==a and x['zone']=='inner' and x['z_group']==z and x.get(key)]
                if v:
                    x=k+(ix-1.5)*.14;q=np.percentile(v,[25,50,75]);ax.vlines(x,q[0],q[2],color=COL[ix])
                    ax.scatter(x,q[1],c=COL[ix],s=24,label=str(WEEKS[a])+study_value('article_gallery.l132c73') if k==0 else None)
        ax.set(xlabel=study_value('article_gallery.l133c22'),xticks=range(3),xticklabels=['3','4','≥5'],ylabel=title)
        if j==0:ax.legend(fontsize=8)
    savefig(f,gallery,'four_TH_shape_'+tag)
def main(run,returned):
    data=PAPER/'07_tables/data';g=PAPER/'06_figures/export';g.mkdir(parents=True,exist_ok=True)
    photos=read(data/'four_window_photometry/receipt.json')
    for k,v in photos['artifacts'].items():assert checksum(data/'four_window_photometry'/k)==v
    tags=[]
    for branch in ['LOCAL','BASE']:
        declared={int(p.name.rsplit('-',1)[1]) for p in (returned/'profiles-four').glob(branch+'-*') if p.name.rsplit('-',1)[1].isdigit()}
        for fields in sorted(declared|{study_value('article_gallery.l143c39')}):
            tag=branch+'-'+str(fields);src=returned/'profiles-four'/tag
            if not (src/'receipt.json').exists():
                if tag==study_value('article_gallery.l146c24'):src=run/study_value('article_gallery.l146c44')
                else:continue
            meta=read(src/'receipt.json')
            if any(not (src/f).is_file() or checksum(src/f)!=sha for f,sha in meta['artifacts'].items()):continue
            out=data/('four_profiles_'+tag)
            expose(src,out);profile_fig(out,g,tag,branch);tags.append(tag)
    cohorts=[int(p.name.split('_')[-1]) for p in data.glob('four_domains_LOCAL_*') if (p/'receipt.json').exists()]
    size=max([study_value('article_gallery.l153c14')]+[n for n in cohorts if (returned/'association-fields/LOCAL'/str(n)/'receipt.json').exists()])
    expanded=size>study_value('article_gallery.l154c18')
    from window_cohort import materialize as cohort_windows
    cohort_windows(PAPER,size)
    a=returned/'association-fields/LOCAL'/str(size)
    if not (a/'receipt.json').exists():raise ValueError('Awaiting signed association table')
    if checksum(a/'animals.csv')!=read(a/'receipt.json')['sha256']:raise ValueError('Changed overlap return')
    dest=data/('four_associations_'+str(size) if expanded else 'four_associations');dest.mkdir(exist_ok=True)
    for n in ['animals.csv','receipt.json']:shutil.copyfile(a/n,dest/n)
    rows=records(a/'animals.csv')
    get=lambda a,stage:next(v for v in rows if v['animal']==a and v['measure']=='DAPI_both' and v['zone']=='inner' and v['state']=='zero_both' and v['stage']==stage)
    ref=[get(a,'strict_anchors_all_partners') for a in ANIMALS]
    assert [(int(v['n']),int(v['n_anchor'])) for v in ref[2:]]==[(study_value('article_gallery.l165c66'),study_value('article_gallery.l165c70')),(study_value('article_gallery.l165c77'),study_value('article_gallery.l165c81'))]
    f,axs=plt.subplots(1,2,figsize=(10.8,4.4),layout='constrained')
    for j,(metric,title,scale) in enumerate([('fraction',study_value('article_gallery.l167c57'),100),('density_mm3',study_value('article_gallery.l167c127'),1)]):
        ax=axs[j]
        for ix,a in enumerate(ANIMALS):
            clean=get(a,'strict_anchors_all_partners');cut=get(a,'strict_anchors_qc_partners')
            v,w=float(clean[metric])*scale,float(cut[metric])*scale
            ax.plot([ix,ix],[v,w],color=COL[ix],lw=1)
            ax.scatter(ix,v,c=COL[ix],s=46,label=study_value('article_gallery.l173c49') if ix==0 else None)
            ax.scatter(ix,w,marker='s',facecolors='white',edgecolors=COL[ix],s=34,label=study_value('article_gallery.l174c88') if ix==0 else None)
        ax.set(xticks=range(4),xticklabels=list(WEEKS.values()),xlabel=study_value('article_gallery.l175c71'),ylabel=title,ylim=(0,None));ax.legend(fontsize=8)
    savefig(f,g,'four_DAPI_without_soma')
    source_modes=data/('four_strata_LOCAL_'+str(size))/'native-ADU-modes.csv'
    if expanded and source_modes.exists():
        signals=[dict(x,mean_masks_ADU=x['mask_ADU']) for x in records(source_modes)]
    else:signals=records(data/'four_window_photometry/raw-signals-by-mode.csv')
    f,axs=plt.subplots(1,3,figsize=(13,4),layout='constrained')
    for j,t in enumerate(MARK.values()):
        ax=axs[j]
        for i,a in enumerate(ANIMALS):
            rr=sorted((x for x in signals if x['animal']==a and x['channel']==t and x['qc']=='UNION_4'),key=lambda x:x['mode'])
            for delta,row in zip(np.linspace(-.22,.22,len(rr)),rr):
                if row['mean_masks_ADU']:ax.scatter(i+delta,float(row['mean_masks_ADU']),s=14,c=COL[i],alpha=.85)
        ax.set(title=t,xlabel=study_value('article_gallery.l188c30'),xticks=range(4),xticklabels=list(WEEKS.values()))
        if j==0:ax.set_ylabel(study_value('article_gallery.l189c30'))
    f.suptitle(study_value('article_gallery.l190c15'))
    savefig(f,g,'four_native_adu_modes')
    def rel(path):
        return __import__('os').path.relpath(path,PAPER/'build')
    sections=[
        (study_value('article_gallery.l195c9'), [('four_registered_domains',study_value('article_gallery.l195c118')),('four_registered_qc',study_value('article_gallery.l195c250'))]),
        (study_value('article_gallery.l196c9'),[(f'four_profiles_{k}',(study_value('article_gallery.l196c101') if k.startswith('LOCAL') else study_value('article_gallery.l196c161'))+' · '+k.split('-')[1]+study_value('article_gallery.l196c217')) for k in tags]+[(f'four_TH_shape_{k}',study_value('article_gallery.l196c271')) for k in tags]),
        (study_value('article_gallery.l197c9'),[('four_DAPI_without_soma',study_value('article_gallery.l197c80')),('four_native_adu_modes',study_value('article_gallery.l197c241')),('four_windows_native',study_value('article_gallery.l197c381')),(f'four_window_cohort_{size}',(study_value('article_gallery.l197c551part0') + f'{size}' + study_value('article_gallery.l197c551part2')))])]
    if expanded:
        sections[0][1][:0]=[(f'four_domains_LOCAL_{size}_domains',(study_value('article_gallery.l199c66part0') + f'{size}' + study_value('article_gallery.l199c66part2'))),(f'four_domains_LOCAL_{size}_qc',study_value('article_gallery.l199c161'))]
        for k in tags:
            if k.endswith('-'+str(size)):
                label=study_value('article_gallery.l202c22') if k.startswith('LOCAL') else study_value('article_gallery.l202c82')
                sections[1][1].append(('four_profile_domains_'+k,label+study_value('article_gallery.l203c71')))
    if (data/'four_stitch_transitions/receipt.json').exists():
        sections.append((study_value('article_gallery.l205c25'),[('four_stitch_ID_example',study_value('article_gallery.l205c117'))]))
    if (data/'four_stitch_decision/receipt.json').is_file():
        sections.append((study_value('article_gallery.l207c25'),[('four_stitch_train_guards',
            study_value('article_gallery.l208c12'))]))
    if (data/'four_stitch_paired/receipt.json').is_file():
        sections.append((study_value('article_gallery.l210c25'),[('four_stitch_paired_CHECK',
            study_value('article_gallery.l211c12'))]))
    extent=data/'four_technical_extent_verification.json'
    if extent.is_file() and read(extent)['full_acquired']==study_value('article_gallery.l213c59'):
        sections.append((study_value('article_gallery.l214c25'),[('four_technical_acquired_extent',
            study_value('article_gallery.l215c12'))]))
    active_tag='LOCAL-'+str(size)
    sections[0][1].extend([('four_qc_reasons_'+active_tag,study_value('article_gallery.l217c58')),
                           ('four_czi_mode_spread_'+active_tag,study_value('article_gallery.l218c63'))])
    href=html.escape
    body=[study_value('article_gallery.l220c10')]
    body.append(study_value('article_gallery.l221c16')+str(size)+study_value('article_gallery.l221c157'))
    for v in ref:
        body.append(f"<tr><td>{WEEKS[v['animal']]}</td><td>{v['n']} / {v['n_anchor']}</td><td>{100*float(v['fraction']):.1f}%</td><td>{float(v['density_mm3']):,.0f}</td></tr>")
    body.append('</table>')
    for title,images in sections:
        body.append('<h2>'+href(title)+'</h2>')
        for img,cap in images:
            file=g/(img+'.svg')
            if not file.exists():continue
            body.append('<figure><img loading="lazy" src="'+href(rel(file))+'" alt="'+href(cap)+'"><figcaption>'+href(cap)+'</figcaption></figure>')
    tech=g/'four_technical_gallery.html';body.append(study_value('article_gallery.l231c53')+href(rel(tech))+study_value('article_gallery.l231c134'))
    body.append(study_value('article_gallery.l232c16'))
    domain_folder='four_domains_LOCAL_'+str(size) if expanded else 'four_registered'
    tissue_folder='four_tissue_support_'+str(size) if (data/('four_tissue_support_'+str(size))/'receipt.json').exists() else 'four_tissue_support'
    for fname,name in [(domain_folder+'/animal-domains.csv',(study_value('article_gallery.l235c60part0') + f'{size}' + study_value('article_gallery.l235c60part2'))),(dest.name+'/animals.csv',study_value('article_gallery.l235c160')),
                       (f'four_windows_{size}/animals.csv',study_value('article_gallery.l236c59')),('four_window_photometry/gain-summary.csv',study_value('article_gallery.l236c202')),('four_historical_profiles/transfer.csv',study_value('article_gallery.l236c337')),
                       ('four_window_photometry/raw-signals-by-mode.csv',study_value('article_gallery.l237c73')),(tissue_folder+'/coverage.csv',study_value('article_gallery.l237c154'))]:
        body.append('<li><a href="'+href(rel(data/fname))+'">'+href(name)+'</a></li>')
    for k in tags:
        label=study_value('article_gallery.l240c14') if k.startswith('LOCAL') else study_value('article_gallery.l240c78')
        file=data/('four_profile_estimates_'+k)/'components.csv'
        body.append('<li><a href="'+href(rel(file))+study_value('article_gallery.l242c52')+href(label)+' · '+k.split('-')[1]+study_value('article_gallery.l242c167'))
        mask_components=data/('four_profile_mask_'+k)/'animal-components.csv'
        if mask_components.exists():
            body.append('<li><a href="'+href(rel(mask_components))+study_value('article_gallery.l245c67')+href(label)+' · '+k.split('-')[1]+study_value('article_gallery.l245c244'))
    mode_pair=data/('four_mode_sensitivity_LOCAL_'+str(size))/'densities.csv'
    direct=data/'four_margin_sensitivity/animal-domains.csv'
    if direct.exists():
        body.append('<li><a href="'+href(rel(direct))+study_value('article_gallery.l249c54'))
    for directory in sorted(data.glob('four_margin_sensitivity_*-*')):
        file=directory/'animal-domains.csv'
        if (directory/'receipt.json').is_file() and file.exists():
            body.append('<li><a href="'+href(rel(file))+study_value('article_gallery.l253c56')+href(directory.name.removeprefix('four_margin_sensitivity_'))+'</a></li>')
    for file, label in [(data/'four_preparation/families.csv', study_value('article_gallery.l254c63')),
                        (data/'four_preparation/comparison.json', study_value('article_gallery.l255c66')),
                        (data/'four_extra_suitability/suitability.csv', study_value('article_gallery.l256c72'))]:
        if file.is_file():
            body.append('<li><a href="'+href(rel(file))+'">'+label+'</a></li>')
    if mode_pair.exists():
        body.append('<li><a href="'+href(rel(mode_pair))+study_value('article_gallery.l260c57'))
    if (data/'four_stitch_transitions/receipt.json').exists():
        body.append('<li><a href="'+href(rel(data/'four_stitch_transitions/fields.csv'))+study_value('article_gallery.l262c89'))
    if (data/'four_stitch_decision/receipt.json').is_file():
        body.append('<li><a href="'+href(rel(data/'four_stitch_decision/folds.csv'))+study_value('article_gallery.l264c85'))
    if (data/'four_stitch_paired/receipt.json').is_file():
        body.append('<li><a href="'+href(rel(data/'four_stitch_paired/animals.csv'))+study_value('article_gallery.l266c85'))
    if (data/'four_article_acceptance.json').is_file():
        body.append('<li><a href="'+href(rel(data/'four_article_acceptance.json'))+study_value('article_gallery.l268c83'))
    if expanded:
        body.append('<li><a href="'+href(rel(data/'four_registered/animal-domains.csv'))+study_value('article_gallery.l270c89'))
        modes=data/('four_strata_LOCAL_'+str(size))/'native-ADU-modes.csv'
        body.append('<li><a href="'+href(rel(modes))+study_value('article_gallery.l272c53'))
    for file,label in [(PAPER/'build/four_mouse_results_ru.md',study_value('article_gallery.l273c63')),
                       (PAPER/'03_evidence/FOUR_PHOTOMETRY_DECISION_20261127.md',study_value('article_gallery.l274c81'))]:
        body.append('<li><a href="'+href(rel(file))+'">'+href(label)+'</a></li>')
    if expanded:
        intro=(study_value('article_gallery.l277c14part0') + f'{159 + size - 682}' + study_value('article_gallery.l277c14part2'))
        body[0]=body[0].replace(study_value('article_gallery.l278c32'),intro)
    body.append('</ul></main></html>')
    from shape_brightness_publish import gallery_text
    dest=PAPER/'build/four_article_20261127.html'
    dest.write_text(gallery_text('\n'.join(body)+'\n',PAPER),encoding='utf8')
    from article_descriptive import main as manuscript_result
    manuscript_result(PAPER)
    print(dest)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('returned',type=Path);main(**vars(p.parse_args()))
