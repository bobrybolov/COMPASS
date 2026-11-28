"""Five supplementary plates with native microscopy and the four study mice in rows."""
from study_inputs import study_value
import json
from pathlib import Path
from statistics import median

import matplotlib as mpl
mpl.use("Agg")
import numpy as np
from matplotlib import pyplot as plt
from matplotlib.text import Text

from figure_style_a import AXIS, GUIDE, INK, LABEL, PROFILE_SYMBOLS
from style_a_manuscript_core import dec, page
from plot_results_animals import load_measurements
from plot_results_accuracy import MARKERS, sources as accuracy_sources
from plot_results_association_examples import CHANNELS, NAMES, STYLES, read_plane, source, verify
from plot_results_profiles import median_range, read_profiles
from plot_results_summary import ANIMALS, FEATURES, QC, WEEKS, selected_values

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "07_tables/data"
OUT = ROOT / "build/figure_style_series/supplement_legacy"
ACCENT = "#3f696e"


def row_rule(p, y):
    p.line(3,y,177,y,color=GUIDE,width=.6)


def scope(p, x, y, values, numeric=1):
    p.text(x,y,dec(median(values),numeric),align="center",bold=True)
    p.text(x,y+4.5,f"{dec(min(values),numeric)}–{dec(max(values),numeric)}",align="center",color=LABEL)


def native():
    field,proof,masks,czi,channel_map=source()
    iou,enclosed=verify(field,proof,masks)
    assert all(a.shape==(study_value('style_a_extra_legacy.l38c25'),study_value('style_a_extra_legacy.l38c28'),study_value('style_a_extra_legacy.l38c32')) for a in masks)
    x_pitch,y_pitch=field["grid"]["spacing_zyx_um"][1:3]
    assert np.isclose(x_pitch,y_pitch)
    z_pair=np.argmax(np.count_nonzero((masks[0]==study_value('style_a_extra_legacy.l41c49'))&(masks[1]==study_value('style_a_extra_legacy.l41c64'))&(masks[2]==study_value('style_a_extra_legacy.l41c79')),axis=(1,2)))
    z_free=np.argmax(np.count_nonzero(masks[2]==study_value('style_a_extra_legacy.l42c48'),axis=(1,2)))
    centers=(np.argwhere(masks[1][z_pair]==study_value('style_a_extra_legacy.l43c43')).mean(axis=0).round().astype(int),
             np.argwhere(masks[2][z_free]==study_value('style_a_extra_legacy.l44c43')).mean(axis=0).round().astype(int))
    z_source=field["grid"]["context_source_z"]
    selections=((centers[0],z_pair,0), (centers[0],z_pair,2), (centers[1],z_free,2))
    planes=[read_plane(czi,field,channel_map[CHANNELS[c]],z_source[z]) for _,z,c in selections]
    stretch={ch:np.percentile(np.stack([p for p,(_,_,c) in zip(planes,selections) if c==ch]),(2,99.7)) for ch in (0,2)}
    p=page(143)
    colors=("#eeeeee","#a9cecf","#aaaaaa")
    label_ids=(((0,21),(1,26)),((1,26),(2,26)),((0,None),(1,None),(2,57)))
    width=128*x_pitch
    # Work in the native image Y direction. Both registered channels in the first
    # two columns share the identical centre, acquired plane, and pixel crop.
    for k,((origin,z,c),plane) in enumerate(zip(selections,planes)):
        col=17+54*k
        p.panel(col,4,"abc"[k],(study_value('style_a_extra_legacy.l57c32'),study_value('style_a_extra_legacy.l57c55'),study_value('style_a_extra_legacy.l57c88'))[k])
        p.text(col,10,(study_value('style_a_extra_legacy.l58c22part0') + f'{NAMES[c]}'),color=LABEL)
        y0,x0=np.clip(origin-64,0,384)
        raw=plane[2*y0:2*(y0+study_value('style_a_extra_legacy.l60c29')),2*x0:2*(x0+study_value('style_a_extra_legacy.l60c45'))]
        assert raw.shape==(study_value('style_a_extra_legacy.l61c27'),study_value('style_a_extra_legacy.l61c31'))
        for row,top in enumerate((14,62)):
            side=45.5
            ax=p.fig.add_axes((col/180,1-(top+side)/143,side/180,side/143))
            ax.imshow(raw,origin="upper",cmap="gray",vmin=stretch[c][0],vmax=stretch[c][1],
                      extent=(0,width,width,0), interpolation="none")
            if row:
                loc=(np.arange(128)+.5)*x_pitch
                for ch,identity in label_ids[k]:
                    sl=masks[ch][z,y0:y0+study_value('style_a_extra_legacy.l70c41'),x0:x0+study_value('style_a_extra_legacy.l70c51')]
                    mask=sl>0 if identity is None else sl==identity
                    if mask.any() and not mask.all():
                        ax.contour(loc,loc,mask,levels=[.5],colors=[colors[ch]],
                                   linewidths=.95,linestyles=STYLES[ch])
            if (row,k)==(0,2):
                ax.plot((width-7,width-2),(width-2,width-2),color="white",lw=1.4,solid_capstyle="butt")
                ax.text(width-4.5,width-2.7,study_value('style_a_extra_legacy.l77c44'),fontsize=8,color="white",ha="center",va="bottom")
            ax.set(xlim=(0,width),ylim=(width,0));ax.set_axis_off()
    p.text(8,37,"RAW",rotation=90,align="center",color=LABEL)
    p.text(8,85,study_value('style_a_extra_legacy.l80c16'),rotation=90,align="center",color=LABEL)
    union=np.count_nonzero((masks[0]==study_value('style_a_extra_legacy.l81c38'))|(masks[1]==study_value('style_a_extra_legacy.l81c53')))
    hit=np.count_nonzero((masks[0]==study_value('style_a_extra_legacy.l82c36'))&(masks[1]==study_value('style_a_extra_legacy.l82c51')))
    nuclear=np.count_nonzero(masks[2]==study_value('style_a_extra_legacy.l83c39'))
    inside=np.count_nonzero((masks[2]==study_value('style_a_extra_legacy.l84c39'))&(masks[1]==study_value('style_a_extra_legacy.l84c54')))
    assert np.isclose(hit/union,iou) and np.isclose(inside/nuclear,enclosed)
    for x,first,second,third in [(17,study_value('style_a_extra_legacy.l86c37'),f"IoU 3D = {dec(iou,3)}",(f'{hit}' + ' / ' + f'{union}' + study_value('style_a_extra_legacy.l86c86part3'))),
                                 (71,study_value('style_a_extra_legacy.l87c37'),(f'{dec(100 * enclosed)}' + study_value('style_a_extra_legacy.l87c63part1')),(f'{inside}' + ' / ' + f'{nuclear}' + study_value('style_a_extra_legacy.l87c108part3'))),
                                 (125,study_value('style_a_extra_legacy.l88c38'),study_value('style_a_extra_legacy.l88c64'),study_value('style_a_extra_legacy.l88c96'))]:
        p.text(x,112,first,bold=True); p.text(x,117,second);p.text(x,122,third,color=LABEL)
    row_rule(p,126)
    p.text(3,131,study_value('style_a_extra_legacy.l91c17'))
    for x,lab,sty in zip((22,42,68),NAMES,STYLES):
        p.line(x,131,x+6,131,style=sty,color=INK);p.text(x+8,131,lab)
    p.text(176,131,study_value('style_a_extra_legacy.l94c19'),align="right",color=LABEL)
    p.text(3,138,study_value('style_a_extra_legacy.l95c17'),color=LABEL)
    return p.fig


def profiles():
    rows=read_profiles();p=page(135)
    p.panel(3,4,"a",study_value('style_a_extra_legacy.l101c20'))
    p.text(3,11,study_value('style_a_extra_legacy.l102c16'));p.text(24,11,study_value('style_a_extra_legacy.l102c41'))
    for x,title in zip((99,130,162),("C0","C1","C2")):p.text(x,11,title,align="center",bold=True)
    for i,w in enumerate(WEEKS):
        y=21+i*9;p.text(3,y,(f'{w}' + study_value('style_a_extra_legacy.l105c28part1')))
        for k,(shape,face,edge) in enumerate(PROFILE_SYMBOLS[:3]):
            r=rows["NeuN",w,k];v=float(r["percent_eligible"]);n=int(r["N"]);total=int(r["eligible"])
            p.mark(24+v, y+(k-1)*1.5, shape,face,edge=edge)
            x=(study_value('style_a_extra_legacy.l109c15'),study_value('style_a_extra_legacy.l109c18'),study_value('style_a_extra_legacy.l109c22'))[k]
            p.text(x,y-1.3,dec(v)+"%",align="center",bold=int(r["rank"])==1)
            p.text(x,y+2.7,f"{n} / {total}",align="center",color=LABEL)
    p.scale(24,64,55,(0,10,20,30,40))
    for x,k,lab in [(4,0,study_value('style_a_extra_legacy.l113c25')),(55,1,study_value('style_a_extra_legacy.l113c62')),(110,2,study_value('style_a_extra_legacy.l113c100'))]:
        shape,face,edge=PROFILE_SYMBOLS[k];p.mark(x,65,shape,face,edge=edge); p.text(x+3,65,lab)
    p.text(3,71,study_value('style_a_extra_legacy.l115c16')+median_range(rows,"NeuN",0,"relative_q_net_percentile_median")
           +", C1 — P"+median_range(rows,"NeuN",1,"relative_q_net_percentile_median")+".",color=LABEL)
    p.text(3,76,study_value('style_a_extra_legacy.l117c16')+median_range(rows,"NeuN",2,"volume_um3_median")+study_value('style_a_extra_legacy.l117c94'),color=LABEL)
    row_rule(p,80)
    p.panel(3,85,"b",study_value('style_a_extra_legacy.l119c21'))
    p.text(3,92,study_value('style_a_extra_legacy.l120c16'));p.text(27,92,study_value('style_a_extra_legacy.l120c41'));p.text(97,92,study_value('style_a_extra_legacy.l120c78'));p.text(143,92,study_value('style_a_extra_legacy.l120c131'))
    for i,w in enumerate(WEEKS):
        r=rows["DAPI",w,2];v=float(r["percent_eligible"]);y=98+i*6.7
        p.text(3,y,(f'{w}' + study_value('style_a_extra_legacy.l123c19part1')));p.mark(26+.62*v,y,"s","white",edge=INK)
        p.text(107,y,f"{r['N']} / {r['eligible']}"+(" *" if int(r['n_rank1_ties'])>1 else ""),align="center")
        p.text(81,y,dec(v)+"%",align="right")
    p.text(143,98,"3 Z");p.text(143,104,median_range(rows,"DAPI",2,"volume_um3_median")+study_value('style_a_extra_legacy.l126c88'))
    p.scale(26,69.4,123,(0,35,70))
    p.text(3,132,study_value('style_a_extra_legacy.l128c17'),color=LABEL)
    return p.fig


def accuracy():
    data=accuracy_sources();p=page(124)
    p.panel(3,4,"a",study_value('style_a_extra_legacy.l134c20'))
    p.text(3,11,study_value('style_a_extra_legacy.l135c16'));p.text(25,11,study_value('style_a_extra_legacy.l135c41'),bold=True);p.text(108,11,study_value('style_a_extra_legacy.l135c95'),bold=True)
    for x,suffix,hi in ((25,"count_abs",300),(108,"P10_count_abs",60)):
        px=lambda v: x+v*36/hi
        p.text(x+48,17,"BASE",align="center");p.text(x+61,17,"LOCAL",align="center")
        totals=np.array([[sum(int(data[w,c][b+"_"+suffix]) for c in MARKERS) for b in ("BASE","LOCAL")] for w in WEEKS])
        for i,(a,b) in enumerate(totals):
            y=24+i*7.3
            if x==study_value('style_a_extra_legacy.l142c18'):p.text(3,y,(f'{WEEKS[i]}' + study_value('style_a_extra_legacy.l142c32part1')))
            p.line(px(a),y,px(b),y,color=AXIS);p.mark(px(a),y,"o","white");p.mark(px(b),y,"o",INK)
            p.text(x+48,y,str(a),align="center");p.text(x+61,y,str(b),align="center")
        p.scale(x,px(hi),52,(0,hi//2,hi))
        a,b=totals.sum(axis=0)
        p.text(x+48,54,str(a),align="center",bold=True);p.text(x+61,54,str(b),align="center",bold=True)
    p.text(3,54,study_value('style_a_extra_legacy.l148c16'),bold=True)
    row_rule(p,61)
    p.panel(3,66,"b",study_value('style_a_extra_legacy.l150c21'))
    p.text(3,73,study_value('style_a_extra_legacy.l151c16'))
    for x, c in zip((49,99,149),MARKERS):p.text(x,73,c,align="center",bold=True)
    for i,w in enumerate(WEEKS):
        y=80+i*6.7;p.text(3,y,(f'{w}' + study_value('style_a_extra_legacy.l154c30part1')))
        for x,c in zip((49,99,149),MARKERS):
            r=data[w,c];n=int(r["LOCAL_N_matched"]);total=int(r["LOCAL_N_GT"])
            p.text(x,y,f"{n} / {total}   ({dec(100*n/total)}%)",align="center")
    row_rule(p,104)
    p.text(3,110,study_value('style_a_extra_legacy.l159c17'),color=LABEL)
    p.text(3,115,study_value('style_a_extra_legacy.l160c17'),color=LABEL)
    example=float(data[1,"TH"]["LOCAL_pred_minus_GT_union_pct"])
    p.text(3,120,(study_value('style_a_extra_legacy.l162c17part0') + f"{dec(example).replace('-', '−')}" + '%.'),color=LABEL)
    return p.fig


def cohort():
    survey,density,_=load_measurements(); prof=read_profiles();assoc,_=selected_values();p=page(182)
    p.panel(3,4,"a",study_value('style_a_extra_legacy.l168c20'))
    xmarks=(80,117,154)
    p.text(3,11,study_value('style_a_extra_legacy.l170c16'));p.text(28,11,study_value('style_a_extra_legacy.l170c41'))
    for x,c in zip(xmarks,MARKERS):p.text(x,11,c,align="center",bold=True)
    for i,w in enumerate(WEEKS):
        y=18+i*7.5;p.text(3,y,(f'{w}' + study_value('style_a_extra_legacy.l173c30part1')));p.text(28,y,dec(survey[w][2],5))
        for x,c in zip(xmarks,MARKERS):
            r=density[w,c];p.text(x,y,dec(float(r['density_mm3']),0),align="center");p.text(x,y+3.8,"n = "+r["N"],align="center",color=LABEL)
    p.text(3,50,study_value('style_a_extra_legacy.l176c16'),bold=True);p.text(3,54.5,study_value('style_a_extra_legacy.l176c58'),color=LABEL)
    for x,c in zip(xmarks,MARKERS):
        scope(p,x,50,[float(density[w,c]["density_mm3"]) for w in WEEKS],0)
    row_rule(p,59)
    p.panel(3,64,"b",study_value('style_a_extra_legacy.l180c21'))
    groups=(("NeuN",0,"C0 · NeuN"),("NeuN",1,"C1 · NeuN"),("NeuN",2,"C2 · NeuN"),("NeuN",None,study_value('style_a_extra_legacy.l181c97')),("DAPI",2,"C2 · DAPI"))
    xs=(35,67,99,131,162)
    p.text(3,71,study_value('style_a_extra_legacy.l183c16'))
    for x,(_,_,lab) in zip(xs,groups):p.text(x,71,lab,align="center",bold=True)
    rates=[]
    for i,w in enumerate(WEEKS):
        y=78+i*8.1;p.text(3,y,(f'{w}' + study_value('style_a_extra_legacy.l187c30part1')));rr=[]
        for x,(ch,k,_) in zip(xs,groups):
            r=prof[ch,w,k or 0];n=int(r['N'] if k is not None else r['assigned']);nall=int(r['eligible']);rr.append(100*n/nall)
            p.text(x,y,dec(rr[-1]),align="center");p.text(x,y+3.8,f"{n} / {nall}",align="center",color=LABEL)
        rates.append(rr)
    p.text(3,112,study_value('style_a_extra_legacy.l192c17'),bold=True);p.text(3,116.5,study_value('style_a_extra_legacy.l192c60'),color=LABEL)
    for x,v in zip(xs,zip(*rates)):scope(p,x,112,v)
    row_rule(p,121)
    p.panel(3,126,"c",study_value('style_a_extra_legacy.l195c22'))
    p.text(3,133,study_value('style_a_extra_legacy.l196c17'));p.text(28,133,study_value('style_a_extra_legacy.l196c43'))
    p.text(102,133,study_value('style_a_extra_legacy.l197c19'),align="center");p.text(151,133,study_value('style_a_extra_legacy.l197c79'),align="center")
    paired=[]
    for i,(w,a) in enumerate(zip(WEEKS,ANIMALS)):
        y=139+i*5.6;p.text(3,y,(f'{w}' + study_value('style_a_extra_legacy.l200c31part1')));vv=[]
        for j,(x,q) in enumerate(zip((102,151),QC)):
            r=assoc[a,q];v=float(r['fraction'])*100;vv.append(v)
            p.text(x,y,f"{dec(v)} ({r['n']}/{r['n_anchor']})",align="center")
        paired.append(vv);p.line(27+.50*vv[0],y,27+.50*vv[1],y)
        for k,v in enumerate(vv):p.mark(27+.50*v,y,'o',INK if k else 'white')
    p.scale(27,77,161,(0,25,50,75,100))
    p.text(3,163,study_value('style_a_extra_legacy.l207c17'),bold=True);p.text(3,167.5,study_value('style_a_extra_legacy.l207c60'),color=LABEL)
    for x,v in zip((102,151),zip(*paired)):scope(p,x,163,v)
    p.text(3,174,study_value('style_a_extra_legacy.l209c17'),color=LABEL)
    p.text(3,179,study_value('style_a_extra_legacy.l210c17'),color=LABEL)
    return p.fig


def summary():
    assoc,conc=selected_values();p=page(157)
    p.panel(3,4,"a",study_value('style_a_extra_legacy.l216c20'))
    p.text(3,11,study_value('style_a_extra_legacy.l217c16'));p.text(25,11,study_value('style_a_extra_legacy.l217c41'))
    p.text(100,11,study_value('style_a_extra_legacy.l218c18'),align="center");p.text(150,11,study_value('style_a_extra_legacy.l218c77'),align="center")
    for i,(w,a) in enumerate(zip(WEEKS,ANIMALS)):
        y=18+i*6.8;p.text(3,y,(f'{w}' + study_value('style_a_extra_legacy.l220c30part1')));vv=[]
        for x,q in zip((100,150),QC):
            r=assoc[a,q];v=100*float(r['fraction']);vv.append(v)
            p.text(x,y,f"{dec(v)}   ({r['n']}/{r['n_anchor']})",align="center")
        xx=[26+.45*v for v in vv];p.line(xx[0],y,xx[1],y);p.mark(xx[0],y,"o","white");p.mark(xx[1],y,"o",INK)
    p.scale(26,71,44,(0,25,50,75,100))
    p.text(3,54,study_value('style_a_extra_legacy.l226c16'),color=LABEL)
    row_rule(p,58)
    p.panel(3,63,"b",study_value('style_a_extra_legacy.l228c21'))
    p.text(3,70,study_value('style_a_extra_legacy.l229c16'));p.text(25,70,study_value('style_a_extra_legacy.l229c41'))
    for x,lab in ((105,study_value('style_a_extra_legacy.l230c23')),(154,study_value('style_a_extra_legacy.l230c64'))):p.text(x,70,lab,align="center")
    xval=lambda v:25+(v-20)*.80
    p.line(xval(50),73.5,xval(50),104,color=AXIS,style=(0,(3,2)),width=.7)
    for i,(w,a) in enumerate(zip(WEEKS,ANIMALS)):
        y=78+i*7.1;p.text(3,y,(f'{w}' + study_value('style_a_extra_legacy.l234c30part1')))
        for k,feat in enumerate(FEATURES):
            r=conc[a,feat];v,lo,hi=[100*float(r[key]) for key in ("concordance","leave_czi_out_min","leave_czi_out_max")]
            yp=y+(k-.5)*2.3;shape,face=("s","white") if k==0 else ("D",INK)
            p.line(xval(lo),yp,xval(hi),yp,color=AXIS);p.mark(xval(v),yp,shape,face)
            p.text((study_value('style_a_extra_legacy.l239c20'),study_value('style_a_extra_legacy.l239c24'))[k],y,f"{dec(v)}  ({dec(lo)}–{dec(hi)})",align="center")
    p.scale(25,73,107,(20,35,50,65,80))
    p.text(3,118,study_value('style_a_extra_legacy.l241c17'),bold=True)
    for x,w in zip((69,98,127,157),WEEKS):p.text(x,118,(f'{w}' + study_value('style_a_extra_legacy.l242c55part1')),align="center",bold=True)
    for k,feat in enumerate(FEATURES):
        y=124+k*5.5;p.text(3,y,[study_value('style_a_extra_legacy.l244c32'),study_value('style_a_extra_legacy.l244c62')][k])
        for x,a in zip((69,98,127,157),ANIMALS):
            r=conc[a,feat];p.text(x,y,f"{r['pairs']} / {r['czi_evaluable']}",align="center")
    row_rule(p,135)
    p.text(3,140,study_value('style_a_extra_legacy.l248c17'),color=LABEL)
    p.text(3,146,study_value('style_a_extra_legacy.l249c17'),color=LABEL)
    p.text(3,152,study_value('style_a_extra_legacy.l250c17'),color=LABEL)
    return p.fig


PLATES=(
    ("F02_results_examples",native,study_value('style_a_extra_legacy.l255c35'),
     study_value('style_a_extra_legacy.l256c5'),
     (study_value('style_a_extra_legacy.l257c6'),)),
    ("F04_results_profiles",profiles,study_value('style_a_extra_legacy.l258c37'),
     study_value('style_a_extra_legacy.l259c5'),
     ("four_dominance_20261128/animal_components.csv",)),
    ("F05_results_accuracy",accuracy,study_value('style_a_extra_legacy.l261c37'),
     study_value('style_a_extra_legacy.l262c5'),
     ("four_technical_synthesis_20261128/animal-marker.csv","four_technical_synthesis_20261128/field-volume-coverage.csv")),
    ("F06_results_cohort",cohort,study_value('style_a_extra_legacy.l264c33'),
     study_value('style_a_extra_legacy.l265c5'),
     (study_value('style_a_extra_legacy.l266c6'),"four_dominance_20261128/animal_components.csv",study_value('style_a_extra_legacy.l266c98'),"four_article_acceptance.json")),
    ("F06_results_summary",summary,study_value('style_a_extra_legacy.l267c35'),
     study_value('style_a_extra_legacy.l268c5'),
     (study_value('style_a_extra_legacy.l269c6'),study_value('style_a_extra_legacy.l269c42'),study_value('style_a_extra_legacy.l269c99'))),
)


def main():
    OUT.mkdir(exist_ok=True,parents=True)
    records=[]
    for prefix,build,title,caption,files in PLATES:
        stem=prefix+"_20261128";old=ROOT/"06_figures/export"/(stem+".svg")
        assert old.is_file()
        with mpl.rc_context({"font.family":["Arial","DejaVu Sans"],"svg.fonttype":"none","pdf.fonttype":42,"svg.hashsalt":"native-"+stem}):
            fig=build()
            for t in fig.findobj(match=Text):
                t.set_family(["Arial","DejaVu Sans"])
            for ext,d in (("svg","Date"),("pdf","CreationDate")):
                fig.savefig(OUT/f"{stem}.{ext}",metadata={"Title":title,d:None},dpi=300)
            plt.close(fig)
        paths=[BASE/f for f in files]
        if prefix=="F02_results_examples":
            paths.append(ROOT/"tools/plot_results_association_examples.py")
        assert all(f.is_file() for f in paths)
        records.append({"id":"B-"+stem,"title":title,"svg":stem+".svg","pdf":stem+".pdf",
                        "caption":caption,"sources":[str(f.relative_to(ROOT)) for f in paths],
                        "original":str(old.relative_to(ROOT)), "family":"bio"})
        print(stem,flush=True)
    (OUT/"manifest.json").write_text(json.dumps(records,ensure_ascii=False,indent=2)+"\n")

if __name__=="__main__":
    main()
