"Study-dependent module description is in the Dataset."
from study_inputs import study_value
import gzip
import hashlib
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from aicspylibczi import CziFile

from pair_overlap_fields import association, enclosure, intersection, read_array

ROOT = Path(__file__).resolve().parents[1]
TABLES = ROOT / "07_tables/data"
RETURNED = Path(study_value('plot_results_association_examples.l23c16'))
MASKS = Path(study_value('plot_results_association_examples.l24c13'))
RAW = Path(study_value('plot_results_association_examples.l25c11'))
ANIMAL = study_value('plot_results_association_examples.l26c9')
SCENE = study_value('plot_results_association_examples.l27c8')
CHANNELS = ("488_soma", "647_soma", "DAPI_nucleus")
NAMES = ("TH", "NeuN", "DAPI")
COLORS = ("#FFAB7D", "#77E6D4", "#D7AEFF")
STYLES = ("solid", "dashed", "dashdot")
STEM = "F02_results_examples_20261128"


def source():
    association_file = RETURNED/"association-fields"/"LOCAL"/ANIMAL/(SCENE+".json")
    proof=json.loads(association_file.read_bytes())
    signed=json.loads((TABLES/study_value('plot_results_association_examples.l38c30')).read_bytes())
    assert hashlib.sha256(association_file.read_bytes()).hexdigest()==signed["masks_and_measurements"][ANIMAL+"/"+association_file.name]
    field_path = RETURNED/"biology"/ANIMAL/(SCENE+".json.gz")
    field_data = field_path.read_bytes()
    assert hashlib.sha256(field_data).hexdigest() == proof["measurement_sha256"]
    field = json.loads(gzip.decompress(field_data))
    assert (field["animal"],field["scene"]) == (ANIMAL, SCENE)
    masks = [read_array(MASKS/(digest+".tif"),digest) for digest in proof["mask_sha256"]]
    catalog=json.loads((RETURNED/"catalog/catalog.json").read_bytes())
    rows={r["target"]:r for r in catalog if (r["animal"],r["scene"])==(ANIMAL,SCENE)}
    for c,channel in enumerate(CHANNELS):
        r=rows[channel]
        assert r["grid"]==field["grid"] and r["selector"]==field["selectors"]
        assert r["registration"] == "VERIFIED_SAME_SOURCE_SCENE_AXES"
        assert np.allclose(np.array(r["native_pitch"]) * (1,2,2), r["grid"]["spacing_zyx_um"])
        assert list(r["capture"]["shape_yx"]) == [study_value('plot_results_association_examples.l53c50'),study_value('plot_results_association_examples.l53c55')]
        assert r["source_sha"]==field["source_sha256"] and r["label"]["sha256"]==proof["mask_sha256"][c]
    path=RAW/field["source_file"]
    digest=hashlib.sha256()
    with path.open("rb") as f:
        for part in iter(lambda:f.read(4<<20),b""):
            digest.update(part)
    assert digest.hexdigest()==field["source_sha256"]
    capture=rows[CHANNELS[0]]["capture"]
    return field, proof, masks, CziFile(str(path)), capture["channel_map"]


def qualified(o):
    return o["core"] and o["inner"] and o["complete"] and "TRUE" not in o["rules"].values()


def verify(field, proof, masks):
    th,neu,nuc=masks
    sizes=[np.bincount(m.ravel()) for m in masks]
    tn=intersection(th,neu,len(sizes[0]),len(sizes[1]))
    den=sizes[0][:,None]+sizes[1][None,:]-tn
    iou=np.divide(tn,den,out=np.zeros_like(tn,dtype=float),where=den>0)
    dn=intersection(nuc,neu,len(sizes[2]),len(sizes[1]))
    dt=intersection(nuc,th,len(sizes[2]),len(sizes[0]))
    anchors=[{o["id"]:o for o in field["channels"][channel]["objects"] if qualified(o)} for channel in CHANNELS]
    pairs={i:association(iou[i],iou,i)[1] for i in anchors[0]}
    links={i:enclosure(dn[i],sizes[2][i],o["at_anchor"][CHANNELS[1]])[1] for i,o in anchors[2].items()}
    zero={i for i in anchors[2] if dn[i].sum()+dt[i].sum()==0}
    assert pairs[study_value('plot_results_association_examples.l81c17')]==study_value('plot_results_association_examples.l81c22') and study_value('plot_results_association_examples.l81c29') in anchors[1] and links[study_value('plot_results_association_examples.l81c56')]==study_value('plot_results_association_examples.l81c61') and study_value('plot_results_association_examples.l81c68') in zero
    check={(r["measure"],r["state"]):r["n"] for r in proof["rows"] if (r["zone"],r["stage"])==("inner","strict_anchors_all_partners")}
    assert (sum(v is not None for v in pairs.values()),sum(v is not None for v in links.values()),len(zero))==(
        check["TH_to_NeuN","qualified"],check["DAPI_to_NeuN","qualified"],check["DAPI_both","zero_both"])
    for i in zero:
        assert not np.any((nuc==i)&((th>0)|(neu>0)))
    return iou[study_value('plot_results_association_examples.l87c15'),study_value('plot_results_association_examples.l87c18')],dn[study_value('plot_results_association_examples.l87c25'),study_value('plot_results_association_examples.l87c28')]/sizes[2][study_value('plot_results_association_examples.l87c41')]


def read_plane(czi, field, channel, z):
    arr,axes=czi.read_image(**field["selectors"], C=channel, Z=z)
    assert [axis for axis,n in axes if n>1]==["Y","X"]
    arr=arr.squeeze()
    assert arr.shape==(study_value('plot_results_association_examples.l94c23'),study_value('plot_results_association_examples.l94c28')) and arr.dtype==np.uint16
    return arr


def render():
    field,proof,masks,czi,channel_map=source()
    iou,enclosed=verify(field,proof,masks)
    shape=masks[0].shape
    grid=field["grid"]
    assert all(m.shape==shape for m in masks)
    assert shape==(study_value('plot_results_association_examples.l104c19'),study_value('plot_results_association_examples.l104c22'),study_value('plot_results_association_examples.l104c26')) and np.isclose(grid["spacing_zyx_um"][1],grid["spacing_zyx_um"][2])
    pitch=grid["spacing_zyx_um"][2]
    xyz=grid["context_source_z"]
    z_pair=int(np.argmax(np.count_nonzero((masks[0]==study_value('plot_results_association_examples.l107c53'))&(masks[1]==study_value('plot_results_association_examples.l107c68'))&(masks[2]==study_value('plot_results_association_examples.l107c83')),axis=(1,2))))
    z_free=int(np.argmax(np.count_nonzero(masks[2]==study_value('plot_results_association_examples.l108c52'),axis=(1,2))))
    # First two columns show the identical XY crop and acquired Z plane.
    pair_yx=np.argwhere(masks[1][z_pair]==study_value('plot_results_association_examples.l110c42')).mean(axis=0).round().astype(int)
    free_yx=np.argwhere(masks[2][z_free]==study_value('plot_results_association_examples.l111c42')).mean(axis=0).round().astype(int)
    crops=[(pair_yx,z_pair,0), (pair_yx,z_pair,2), (free_yx,z_free,2)]
    titles=(study_value('plot_results_association_examples.l113c12'), study_value('plot_results_association_examples.l113c44'), study_value('plot_results_association_examples.l113c83'))
    captions=((study_value('plot_results_association_examples.l114c14part0') + f'{iou:.3f}').replace(".",","),
              (study_value('plot_results_association_examples.l115c14part0') + f'{enclosed * 100:.1f}' + study_value('plot_results_association_examples.l115c14part2')).replace(".",","),
              study_value('plot_results_association_examples.l116c14'))
    lims={};raws=[]
    for _,j,c in crops:
        p=read_plane(czi,field,channel_map[CHANNELS[c]],xyz[j]);raws.append(p)
    # One shared display window per channel (both DAPI planes use the same limits).
    for c in (0,2):
        arrays=[arr for arr,(_,_,k) in zip(raws,crops) if k==c]
        lims[c]=np.percentile(np.stack(arrays),(2,99.7))
    plt.rcParams.update({"font.family":"DejaVu Sans","svg.fonttype":"none","svg.hashsalt":STEM,"pdf.fonttype":42})
    fig=plt.figure(figsize=(7.35,5.52),facecolor="white")
    def text(x,y,s,size=8,color="#20343B",**kw):
        fig.text(x,y,s,fontsize=size,color=color,ha="left",va="center",**kw)
    text(.04,.948,study_value('plot_results_association_examples.l128c18'),14.8,weight="bold")
    text(.04,.898,study_value('plot_results_association_examples.l129c18'),8)
    tile=.278; left=(.04,.362,.684)
    labels=[[(0,study_value('plot_results_association_examples.l131c16')),(1,study_value('plot_results_association_examples.l131c23'))],[(1,study_value('plot_results_association_examples.l131c32')),(2,study_value('plot_results_association_examples.l131c39'))],[(0,None),(1,None),(2,study_value('plot_results_association_examples.l131c66'))]]
    for k,((center,j,c),plane) in enumerate(zip(crops,raws)):
        x=left[k]; text(x,.824,titles[k],9,weight="bold")

        radius=64
        yc,xc=center
        y0=int(np.clip(yc-radius,0,shape[1]-2*radius)); x0=int(np.clip(xc-radius,0,shape[2]-2*radius))
        x1=x0+2*radius; y1=y0+2*radius; width=2*radius*pitch
        for row,bottom in enumerate((.484,.161)):
            h=.302; w=h*5.52/7.35
            ax=fig.add_axes([x+(tile-w)/2,bottom,w,h],facecolor="#101820");ax.set_axis_off()
            ax.imshow(plane[2*y0:2*y1,2*x0:2*x1],cmap="gray",vmin=lims[c][0],vmax=lims[c][1],
                      extent=(0,width,width,0),interpolation="nearest")
            if row:
                for ch,identity in labels[k]:
                    values=masks[ch][j,y0:y1,x0:x1]
                    selected=values>0 if identity is None else values==identity
                    if selected.any() and not selected.all():
                        loc=(np.arange(2*radius)+.5)*pitch
                        ax.contour(loc,loc,selected,levels=[.5],colors=[COLORS[ch]],linewidths=.95,linestyles=STYLES[ch])
                ax.set(xlim=(0,width),ylim=(width,0))
            if not row:
                ax.text(.04,.95,NAMES[c]+" · RAW",color="white",fontsize=6.3,va="top",transform=ax.transAxes,
                        bbox={"facecolor":"#182026","alpha":.75,"edgecolor":"none","pad":1.4})
                if k==2:
                    ax.plot([width-6,width-1],[width-1.5]*2,color="white",lw=2.2)
                    ax.text(width-3.5,width-2.2,study_value('plot_results_association_examples.l157c48'),ha="center",va="bottom",color="white",fontsize=6.7)
        text(x,.111,captions[k],7.8,linespacing=1.4)
    legend=[("TH",COLORS[0],STYLES[0]),("NeuN",COLORS[1],STYLES[1]),("DAPI",COLORS[2],STYLES[2])]
    text(.04,.040,study_value('plot_results_association_examples.l160c18'),7.7)
    for x,(name,color,style) in zip((.145,.264,.417),legend):
        fig.add_artist(plt.Line2D([x,x+.032],[.040,.040],transform=fig.transFigure,lw=2.2,linestyle=style,
                                  color={"TH":"#A24527","NeuN":"#156D72","DAPI":"#665391"}[name]))
        text(x+.039,.040,name,7.5)
    text(.54,.040,study_value('plot_results_association_examples.l165c18'),7.25)
    fig.savefig(ROOT/"06_figures/export"/(STEM+".svg"),metadata={"Date":None})
    fig.savefig(ROOT/"build"/(STEM+".pdf"),metadata={"CreationDate":None})
    print(field["source_file"],field["selectors"],"Z source (zero-based):",xyz[z_pair],xyz[z_free],"3D:",iou,enclosed)
    plt.close(fig)


if __name__=="__main__":
    render()
