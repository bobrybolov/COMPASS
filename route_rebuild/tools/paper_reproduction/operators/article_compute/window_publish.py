"""Publish window comparisons, mode-specific native signals and repeated-acquisition candidates."""
from study_inputs import study_value
from pathlib import Path
from collections import Counter, defaultdict
from itertools import combinations
import argparse
import csv
import hashlib
import json
import math
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import Normalize

TARGETS=('488_soma','647_soma','DAPI_nucleus')
MARK=dict(zip(TARGETS,('TH','NeuN','DAPI')))
WEEKS={study_value('window_publish.l18c7'):1,study_value('window_publish.l18c18'):4,study_value('window_publish.l18c29'):6,study_value('window_publish.l18c42'):8}

def read(p):return json.loads(p.read_bytes())

def checksum(p):return hashlib.sha256(p.read_bytes()).hexdigest()

def table(p,rows,columns=None):
    rows=list(rows)
    with p.open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=columns or list(rows[0]),lineterminator='\n')
        w.writeheader()
        w.writerows(rows)

def locate(ph,capture):
    p=ph['positions']
    def num(key):
        vals=p.get(key,[])
        return float(vals[0]) if len(vals)==1 else None
    try:
        x,y=num('StageXPosition'),num('StageYPosition')
        if x is None or y is None or (num('RoiRotation') or 0)!=0:return None
        x+=num('RoiCenterOffsetX') or 0
        y+=num('RoiCenterOffsetY') or 0
        sx,sy,dz=capture['spacing_xyz_um']
        h,w=capture['shape_yx']
        zs=[float(v) for v in ph['focus']]
        if not zs:return None
        return (x-w*sx/2,y-h*sy/2,x+w*sx/2,y+h*sy/2),zs,dz
    except (TypeError,ValueError):return None

def main(run,paper):
    out=paper/'07_tables/data/four_window_photometry';out.mkdir(parents=True,exist_ok=True)
    figdir=paper/'06_figures/export'
    cat={(v['animal'],v['scene']):v['capture'] for v in read(run/'catalog/catalog.json')}
    extra={}
    for f in (run/'extra-czi').glob('*.intake.json'):
        for row in read(f)['scenes']:extra[study_value('window_publish.l54c43'),row['id']]=row
    sources=[];fields={}; planes=[]; scores=[]; summary=[]; bad=[]; mode_records=[];rawmode={}
    for proof in sorted((run/'window-evidence').glob('*/*.receipt.json')):
        p=proof.with_name(proof.name.replace('.receipt',''));rc=read(proof)
        assert checksum(p)==rc['sha256']
        blob=read(p);a=blob['animal'];sha=blob['source']
        sources.append(dict(animal=a,czi=sha,name=blob['name'],sha256=rc['sha256'],scenes=rc['scenes']))
        for d in blob['rows']:
            sid=d['scene']; key=(a,sid)
            assert key not in fields and key in (extra if d['extra'] else cat)
            fields[key]=d
            if d['status']!='OBSERVED':
                bad.append(dict(animal=a,scene=sid,state=d['status']));continue
            w=d['window'];capture=(extra if d['extra'] else cat)[key]
            for t in TARGETS:
                common=dict(animal=a,week=WEEKS[a],scene=sid,czi=sha,channel=MARK[t],extra=d['extra'])
                s=w['channels'][t]
                for z,pval in zip(w['acquired_z'],s['P'],strict=True):
                    planes.append(dict(**common,source_z=z,P=pval))
                for start,h in zip(w['admissible_starts'],s['H'],strict=True):
                    scores.append(dict(**common,start=start,H=h,selected=start==w['chosen'][0],p03=start==w['p03'][0]))
                summary.append(dict(**common,observed_start=w['chosen'][0],current_p03=w['p03'][0],central_start=w['central'][0],
                                    matched=w['chosen_matches_p03'],selected_H=s['chosen'],delta_central=s['delta_central'],delta_mean=s['delta_mean'],
                                    gap_to_best=s['gap_to_channel_max'],flags='|'.join(w['flags']),reason=w['reason']))
                ph=d['photometry'][t]
                rawmode[a,sid,MARK[t]]=ph['mode']
                pos=locate(ph,capture)
                settings=ph['settings']
                mode_records.append(dict(**common,mode=ph['mode'],fully_qualified=ph['qualified'],position=pos,
                    stage_frame=settings['stage_frame']['value'],section=settings['section_id']['value'],session=settings['session_id']['value']))
    assert set(fields)==cat.keys()|extra.keys() and len(cat)==study_value('window_publish.l84c62') and len(extra)==study_value('window_publish.l84c82') and len(sources)==study_value('window_publish.l84c103')
    for name,rows in [('source-files',sources),('planes',planes),('windows',scores),('gains',summary)]:
        table(out/(name+'.csv'),rows)
    table(out/'modes.csv',[{k:v for k,v in x.items() if k!='position'} for x in mode_records])
    groups=defaultdict(list)
    for row in summary:groups[row['animal'],row['channel'],row['extra']].append(row)
    gains=[]
    for (a,c,e),rows in groups.items():
        for choice in ('delta_mean','delta_central'):
            v=np.array([x[choice] for x in rows if x[choice] is not None],float)
            gains.append(dict(animal=a,channel=c,extra=e,contrast=choice,observed=len(v),missing=len(rows)-len(v),
                better=int((v>1e-9).sum()),tied=int((abs(v)<=1e-9).sum()),worse=int((v< -1e-9).sum()),mean=float(v.mean()) if v.size else None,median=float(np.median(v)) if v.size else None))
    table(out/'gain-summary.csv',gains)
    with (run/'article-tables/raw-fields.csv').open() as stream: raw=list(csv.DictReader(stream))
    sums=defaultdict(lambda:defaultdict(float))
    for row in raw:
        row['mode']=rawmode[row['animal'],row['scene'],row['channel']]
        for kind in ('window','masks'):
            vv=row['V_'+kind+'_um3']; integ=row['J_'+kind]
            if vv!='' and integ!='':
                key=(row['animal'],row['channel'],row['mode'],row['qc'])
                sums[key]['n_'+kind]+=1;sums[key]['V_'+kind]+=float(vv);sums[key]['J_'+kind]+=float(integ)
        if all(row[k]!='' for k in ('V_window_um3','J_masks')):
            slot=sums[row['animal'],row['channel'],row['mode'],row['qc']]
            slot['n_joint']+=1;slot['joint_V']+=float(row['V_window_um3']);slot['joint_J']+=float(row['J_masks'])
    table(out/'raw-signals-fields.csv',raw)
    merged=[]
    for (a,c,m,sel),s in sorted(sums.items()):
        merged.append(dict(animal=a,channel=c,mode=m,qc=sel,fields_window=int(s['n_window']),fields_masks=int(s['n_masks']),fields_joint=int(s['n_joint']),
            V_window_um3=s['V_window'],V_masks_um3=s['V_masks'],J_window=s['J_window'],J_masks=s['J_masks'],
            mean_window_ADU=s['J_window']/s['V_window'] if s['V_window'] else None,
            mean_masks_ADU=s['J_masks']/s['V_masks'] if s['V_masks'] else None,
            contribution_ADU=s['joint_J']/s['joint_V'] if s['joint_V'] else None))
    table(out/'raw-signals-by-mode.csv',merged)
    candidates=[];counts=Counter()
    for a in WEEKS:
        for ch in MARK.values():
            for x,y in combinations([m for m in mode_records if m['animal']==a and m['channel']==ch],2):
                if x['mode']==y['mode']:continue
                counts['different_mode_pairs']+=1
                if not x['position'] or not y['position']:continue
                b,z,dz=x['position'];c,z2,dz2=y['position']
                if min(b[2],c[2])<=max(b[0],c[0]) or min(b[3],c[3])<=max(b[1],c[1]):continue
                counts['XY_overlap']+=1
                distance=min(abs(i-j) for i in z for j in z2)
                if distance>min(dz,dz2)/2:continue
                counts['XY_and_focus_overlap']+=1
                authority=all(x[k] and x[k]==y[k] for k in ('section','stage_frame'))
                candidates.append(dict(animal=a,channel=ch,first=x['scene'],second=y['scene'],czi1=x['czi'],czi2=y['czi'],
                      mode1=x['mode'],mode2=y['mode'],focus_distance_um=distance,identity_bound=bool(authority),
                      status='NEEDS_IMAGE_REGISTRATION' if authority else 'UNVERIFIED_SECTION_OR_STAGE_FRAME'))
    columns='animal channel first second czi1 czi2 mode1 mode2 focus_distance_um identity_bound status'.split()
    table(out/'cross-mode-repeat-candidates.csv',candidates,columns)
    if any(x['identity_bound'] for x in candidates):
        raise RuntimeError('A geometrically eligible same-section repeat must undergo image-registration verification before amplitude decision')
    report=dict(schema='article.windows-mode-report/1',sources=len(sources),registered_fields=len(cat),passport_fields=len(extra),
        expected_channel_fields=len(fields)*3,observed_channel_fields=len(summary),missing=bad,geometry_screen=counts,
        established_transfer_pairs=0,amplitude='NATIVE_ADU_PER_RECORDED_MODE',amplitude_reason='NO_VERIFIED_SAME_TISSUE_REFERENCE_PAIR',
        modes={m:{a:sorted({x['mode'] for x in mode_records if x['animal']==a and x['channel']==m and not x['extra']}) for a in WEEKS} for m in MARK.values()})
    # Stable first registered physical scene by source digest and selector. No selection on its curves.
    exemplar=min((x for x in summary if not x['extra']),key=lambda x:(x['week'],x['czi'],int(fields[x['animal'],x['scene']]['selectors'].get('S',0))))
    figure,ax=plt.subplots(2,2,figsize=(12,8),layout='constrained'); colors=['#227156','#a35135','#324b89']
    w=fields[exemplar['animal'],exemplar['scene']]['window']
    for t,color in zip(TARGETS,colors):ax[0,0].plot(w['acquired_z'],w['channels'][t]['P'],'.-',label=MARK[t],color=color)
    ax[0,0].axvspan(w['chosen'][0]-.5,w['chosen'][-1]+.5,alpha=.13,color='gray')
    ax[0,0].set(xlabel=study_value('window_publish.l149c23'),ylabel='P(z)',title=study_value('window_publish.l149c75'));ax[0,0].legend()
    matrix=[];ordered=sorted((v for k,v in fields.items() if k in cat and v['status']=='OBSERVED'),key=lambda v:v['scene'])
    for item in ordered:
        wv=item['window'];matrix.append(dict(zip(wv['admissible_starts'],wv['channels'][TARGETS[0]]['H'])))
    starts=sorted(set().union(*(set(v) for v in matrix)))
    im=ax[0,1].imshow([[v.get(k,np.nan) for k in starts] for v in matrix],aspect='auto',interpolation='nearest',extent=[starts[0]-.5,starts[-1]+.5,len(matrix),0],cmap='viridis')
    ax[0,1].set(xlabel=study_value('window_publish.l155c23'),ylabel=study_value('window_publish.l155c80'),title=study_value('window_publish.l155c97'));figure.colorbar(im,ax=ax[0,1],label='H')
    for axis,choice,title in [(ax[1,0],'delta_central',study_value('window_publish.l156c55')),(ax[1,1],'delta_mean',study_value('window_publish.l156c139'))]:
        for j,ch in enumerate(MARK.values()):
            for i,a in enumerate(WEEKS):
                vals=[x[choice] for x in groups[a,ch,False] if x[choice] is not None]
                if not vals:continue
                xx=i+(j-1)*.18
                axis.plot(np.full(len(vals),xx),vals,'.',ms=2,alpha=.16,color=colors[j])
                axis.plot(xx,np.median(vals),'_',ms=13,color=colors[j],label=ch if i==0 else None)
        axis.axhline(0,lw=.8,color='.3');axis.set(xticks=range(4),xticklabels=list(WEEKS.values()),xlabel=study_value('window_publish.l164c106'),ylabel=study_value('window_publish.l164c161'),title=title);axis.legend()
    for ext in ['svg','png']:figure.savefig(figdir/('four_windows_native.'+ext),dpi=165)
    plt.close(figure)
    report['exemplar']=dict(animal=exemplar['animal'],source=exemplar['czi'],scene=exemplar['scene'])
    report['artifacts']={p.name:checksum(p) for p in sorted(out.glob('*.csv'))}
    (out/'receipt.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    print('fields',len(fields),'candidates',len(candidates),'channel_fields',len(summary),'mode_rows',len(merged))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('run',type=Path);p.add_argument('paper',type=Path)
    main(**vars(p.parse_args()))
