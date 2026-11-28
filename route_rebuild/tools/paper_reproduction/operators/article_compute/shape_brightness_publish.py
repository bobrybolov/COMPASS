"""Render the four-animal shape/brightness panels and their linked manuscript results."""
from study_inputs import study_value
import argparse
import html
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
import numpy as np
from shape_brightness import FEATURES, MARKERS, TAG, WEEKS, read_csv, read_json, sha

MARKS = tuple(MARKERS.values())
W = tuple(WEEKS.values())
INK = {"TH":"#945020", "NeuN":"#116d6d", "DAPI":"#584393"}
DARK = "#21343c"
FIG = "four_shape_brightness_"
ASSETS = ("within", "ranks", "sensitivity")
PAGE = "four_shape_brightness.html"
START = study_value('shape_brightness_publish.l23c8')
END = study_value('shape_brightness_publish.l24c6')
MAIN_TITLE = study_value('shape_brightness_publish.l25c13')
METHODS_TITLE = study_value('shape_brightness_publish.l26c16')
SUP_TITLE = study_value('shape_brightness_publish.l27c12')


def atomic_text(path, value):
    if path.is_file() and path.read_text(encoding="utf8") == value:
        return
    with NamedTemporaryFile("w", dir=path.parent, prefix="."+path.name+"-", encoding="utf8", delete=False) as f:
        f.write(value)
    os.chmod(f.name, path.stat().st_mode & 0o777 if path.exists() else 0o644)
    os.replace(f.name, path)


def verified_tables(paper):
    path = paper/"07_tables/data"/TAG
    receipt = read_json(path/"receipt.json")
    if receipt["branch"] != "LOCAL" or receipt["fields"] != study_value('shape_brightness_publish.l42c60') or receipt["shape_min_z"] != 3:
        raise ValueError("Different measurement cohort")
    for name, expected in receipt["artifacts"].items():
        if sha(path/name) != expected:
            raise ValueError(f"Changed shape/brightness table {name}")
    for name, expected in receipt["inputs"].items():
        if sha(path.parent/name) != expected:
            raise ValueError(f"Changed shape/brightness input {name}")
    result = {}
    for key in ("animal-concordance", "czi-concordance", "coverage", "sensitivity"):
        result[key] = [r for r in read_csv(path/(key+".csv")) if r.get("zone", "whole") == "whole"]
    return result


def find(rows, marker, week, **filters):
    return next(r for r in rows if r["marker"] == marker and int(r["week"]) == week
                and all(r[k] == str(v) for k,v in filters.items()))


def pc(value):
    return f"{float(value):.1f}".replace(".", ",") if value not in (None, "") else "—"


def czi_points(rows):
    values = [float(r["concordance"])*100 for r in sorted(rows,key=lambda r:r["czi"]) if r["concordance"] != ""]
    xs = np.linspace(-.17, .17, len(values)) if len(values)>1 else np.zeros(len(values))
    return xs, values


def format_axes(ax, ylabel=None, xlabel=False):
    ax.set_xlim(-.48, 3.48)
    ax.set_xticks(range(4), W)
    ax.set_ylim(-3.5, 103.5)
    ax.set_yticks([0,25,50,75,100])
    ax.grid(axis="y", color="#E0E6E7", linewidth=.65)
    ax.set_axisbelow(True)
    if xlabel:
        ax.set_xlabel(study_value('shape_brightness_publish.l79c22'))
    if ylabel:
        ax.set_ylabel(ylabel)
    ax.spines[["top","right"]].set_visible(False)


def save(fig, paper, name):
    base = paper/"06_figures/export"/(FIG+name+study_value('shape_brightness_publish.l86c47'))
    for suffix in ("svg","png"):
        path = base.with_suffix("."+suffix)
        with NamedTemporaryFile(dir=path.parent, prefix="."+base.name+"-", suffix="."+suffix, delete=False) as tmp:
            temporary = Path(tmp.name)
        with plt.rc_context({"svg.hashsalt":base.name, "svg.fonttype":"none"}):
            fig.savefig(temporary, format=suffix, dpi=160, metadata={"Date":None} if suffix=="svg" else {})
        os.chmod(temporary,0o644)
        os.replace(temporary, path)
    plt.close(fig)


def plot(paper, data):
    by_mouse = data["animal-concordance"]
    by_czi = data["czi-concordance"]
    coverage = data["coverage"]
    sensitivity = data["sensitivity"]
    with plt.rc_context({"font.family":"DejaVu Sans", "font.size":10, "text.color":DARK,
                         "axes.labelcolor":DARK, "xtick.color":DARK, "ytick.color":DARK,
                         "axes.edgecolor":"#76888c", "axes.titleweight":"bold"}):
        f, axes = plt.subplots(2,3, figsize=(11.2,6.8), sharey=True)
        f.subplots_adjust(left=.105, right=.98, top=.87, bottom=.16, wspace=.14, hspace=.30)
        for j, marker in enumerate(MARKS):
            for i, (feature, label) in enumerate(zip(FEATURES, (study_value('shape_brightness_publish.l109c64'), study_value('shape_brightness_publish.l109c93')))):
                ax = axes[i,j]
                if i == 0:
                    ax.set_title(marker, color=INK[marker], pad=8)
                format_axes(ax, label+study_value('shape_brightness_publish.l113c38') if j==0 else None, i==1)
                ax.axhline(50, color="#777777", lw=.8, ls=(0,(4,4)), zorder=2)
                for w, week in enumerate(W):
                    row = find(by_mouse, marker, week, feature=feature)
                    czi = [r for r in by_czi if r["marker"]==marker and r["week"]==str(week) and r["feature"]==feature]
                    xs, vals = czi_points(czi)
                    ax.scatter(w+xs, vals, s=14, facecolor="#a3afb2", linewidth=0, alpha=.75, zorder=3)
                    ax.scatter(w, 100*float(row["concordance"]), s=60, marker="D", c=INK[marker],
                               edgecolor="white", linewidth=1, zorder=4)
        f.suptitle(study_value('shape_brightness_publish.l122c19'), fontsize=14, y=.98)
        f.legend(handles=[Line2D([],[],marker="D",ls="",color=DARK,label=study_value('shape_brightness_publish.l123c73')),
                          Line2D([],[],marker="o",ls="",color="#a3afb2",label=study_value('shape_brightness_publish.l124c78')),
                          Line2D([],[],ls="--",color="#777777",label=study_value('shape_brightness_publish.l125c69'))],
                 loc="lower center", bbox_to_anchor=(.5,.012), ncol=3, frameon=False)
        save(f,paper,"within")

        f, axes = plt.subplots(1,3,figsize=(11.2,4.3),sharey=True)
        f.subplots_adjust(left=.09,right=.98,top=.78,bottom=.26,wspace=.14)
        for j,marker in enumerate(MARKS):
            ax=axes[j]
            ax.set_title(marker,color=INK[marker])
            format_axes(ax, study_value('shape_brightness_publish.l134c28') if j==0 else None, True)
            for w, week in enumerate(W):
                row=find(coverage,marker,week,min_objects=50,reference_min_z=2)
                if row["median"]=="":
                    continue
                ax.vlines(w,float(row["p10"]),float(row["p90"]),color=INK[marker],linewidth=1.2)
                ax.vlines(w,float(row["p25"]),float(row["p75"]),color=INK[marker],linewidth=6)
                ax.scatter(w,float(row["median"]),color="white",edgecolor=INK[marker],s=35,zorder=3)
        f.suptitle(study_value('shape_brightness_publish.l142c19'),fontsize=14,y=.98)
        f.text(.5,.035,study_value('shape_brightness_publish.l143c23'),ha="center",fontsize=10)
        save(f,paper,"ranks")

        f,axes=plt.subplots(2,3,figsize=(11.2,6.6),sharex=True)
        f.subplots_adjust(left=.12,right=.98,top=.87,bottom=.16,wspace=.18,hspace=.25)
        for j,marker in enumerate(MARKS):
            for i in range(2):
                format_axes(axes[i,j], (study_value('shape_brightness_publish.l150c40') if i==0 else study_value('shape_brightness_publish.l150c96')) if j==0 else None,i==1)
                if j>0:axes[i,j].tick_params(labelleft=False)
            axes[0,j].set_title(marker,color=INK[marker])
            axes[1,j].set_ylim(-1,40)
            axes[1,j].set_yticks([0,10,20,30,40])
            for w,week in enumerate(W):
                for offset,threshold,fill in ((-.11,50,INK[marker]),(.11,20,"white")):
                    row=find(coverage,marker,week,min_objects=threshold,reference_min_z=2)
                    axes[0,j].bar(w+offset,100*float(row["fraction"]),width=.20,facecolor=fill,edgecolor=INK[marker],linewidth=1.1)
                row=find(sensitivity,marker,week,reference_min_z=2)
                if row["change_fraction"]:
                    axes[1,j].bar(w,100*float(row["change_fraction"]),width=.35,color=INK[marker])
        from matplotlib.patches import Patch
        f.suptitle(study_value('shape_brightness_publish.l163c19'),fontsize=15,y=.98)
        f.legend(handles=[Patch(facecolor=DARK,label=study_value('shape_brightness_publish.l164c53')),Patch(facecolor="white",edgecolor=DARK,label=study_value('shape_brightness_publish.l164c115')),
                          Patch(facecolor="#808b8d",label=study_value('shape_brightness_publish.l165c58'))],
                 loc="lower center",bbox_to_anchor=(.5,.01),ncol=3,frameon=False)
        save(f,paper,"sensitivity")


def main_rows(data):
    rows=[]
    for marker in MARKS:
        for feature,label in zip(FEATURES,(study_value('shape_brightness_publish.l173c43'),study_value('shape_brightness_publish.l173c56'))):
            values=[find(data["animal-concordance"],marker,w,feature=feature) for w in W]
            rows.append([marker,label]+[pc(100*float(r["concordance"])) for r in values])
    return rows


def supplement_rows(data):
    rows=[]
    for marker in MARKS:
        for w in W:
            r=find(data["coverage"],marker,w,reference_min_z=2,min_objects=50)
            relaxed=find(data["coverage"],marker,w,reference_min_z=2,min_objects=20)
            samp=find(data["sensitivity"],marker,w,reference_min_z=2)
            rows.append([marker,str(w),r["eligible"],r["with_percentile"],r["fields"]+" / "+r["czi"]+" / "+r["modes"],
                         pc(r["median"])+" ["+pc(r["p10"])+"–"+pc(r["p90"])+"]",relaxed["with_percentile"],
                         pc(100*float(samp["change_fraction"])) if samp["change_fraction"] else "—"])
    return rows


def supplement_result(data):
    cov = data["coverage"]
    early = find(cov, "TH", 1, reference_min_z=2, min_objects=50)
    early_strict = find(cov, "TH", 1, reference_min_z=3, min_objects=50)
    changes = []
    for marker in MARKS:
        for week in W:
            primary = find(cov, marker, week, reference_min_z=2, min_objects=50)
            low = find(cov, marker, week, reference_min_z=2, min_objects=20)
            diff = int(low["with_percentile"]) - int(primary["with_percentile"])
            if diff:
                changes.append((f'{marker}' + ', ' + f'{week}' + study_value('shape_brightness_publish.l203c31part3') + f'{diff}' + ')'))
    return ((study_value('shape_brightness_publish.l204c12part0') + f"{early_strict['with_percentile']}" + study_value('shape_brightness_publish.l204c12part2') + f"{early['with_percentile']}" + study_value('shape_brightness_publish.l204c12part4') + f"{early['eligible']}" + study_value('shape_brightness_publish.l204c12part6') + f"{early['fields']}" + study_value('shape_brightness_publish.l204c12part8') + f"{early['czi']}" + study_value('shape_brightness_publish.l204c12part10'))
            + ", ".join(changes) + ".")


MAIN_COLUMNS = [study_value('shape_brightness_publish.l211c16'),study_value('shape_brightness_publish.l211c31'),study_value('shape_brightness_publish.l211c48'),study_value('shape_brightness_publish.l211c60'),study_value('shape_brightness_publish.l211c72'),study_value('shape_brightness_publish.l211c84')]
SUP_COLUMNS = [study_value('shape_brightness_publish.l212c15'),study_value('shape_brightness_publish.l212c30'),study_value('shape_brightness_publish.l212c45'),study_value('shape_brightness_publish.l212c64'),study_value('shape_brightness_publish.l212c105'),
               study_value('shape_brightness_publish.l213c15'),study_value('shape_brightness_publish.l213c57'),study_value('shape_brightness_publish.l213c98')]
MAIN_INTRO = (study_value('shape_brightness_publish.l214c14'))
MAIN_INTERPRETATION = (study_value('shape_brightness_publish.l218c23'))
METHODS = (study_value('shape_brightness_publish.l222c11'))
SUP_INTRO = (study_value('shape_brightness_publish.l227c13'))
SUP_SENS = (study_value('shape_brightness_publish.l231c12'))

def markdown_table(columns, rows):
    return "\n".join("| " + " | ".join(row) + " |" for row in [columns, ["---"]*len(columns), *rows])


def html_table(columns, rows):
    def cells(row, tag):
        return "<tr>"+"".join(f"<{tag}>"+html.escape(v)+f"</{tag}>" for v in row)+"</tr>"
    return "<div class='scroll'><table><thead>"+cells(columns,"th")+"</thead><tbody>"+"".join(cells(r,"td") for r in rows)+"</tbody></table></div>"


def main_coverage(data):
    rows=[]
    for marker in MARKS:
        values=[find(data["animal-concordance"],marker,w,feature="volume_um3") for w in W]
        rows.append([marker]+[r["fields_evaluable"]+" / "+r["czi_evaluable"] for r in values])
    return rows


def main_md(data, prefix):
    return "\n\n".join(["## "+MAIN_TITLE, MAIN_INTRO,
                         markdown_table(MAIN_COLUMNS,main_rows(data)),
                         MAIN_INTERPRETATION,
                         study_value('shape_brightness_publish.l259c25'),
                         markdown_table([study_value('shape_brightness_publish.l260c41'), *MAIN_COLUMNS[2:]],main_coverage(data)),
                         (study_value('shape_brightness_publish.l261c25part0') + f'{prefix}' + '06_figures/export/' + f'{FIG}' + study_value('shape_brightness_publish.l261c25part4'))])


def supp_md(data, prefix):
    return "\n\n".join(["## "+SUP_TITLE,SUP_INTRO, markdown_table(SUP_COLUMNS,supplement_rows(data)),supplement_result(data),SUP_SENS,
                         (study_value('shape_brightness_publish.l266c25part0') + f'{prefix}' + '06_figures/export/' + f'{FIG}' + study_value('shape_brightness_publish.l266c25part4')),
                         (study_value('shape_brightness_publish.l267c25part0') + f'{prefix}' + '06_figures/export/' + f'{FIG}' + study_value('shape_brightness_publish.l267c25part4')),
                         (study_value('shape_brightness_publish.l268c25part0') + f'{prefix}' + '07_tables/data/' + f'{TAG}' + study_value('shape_brightness_publish.l268c25part4') + f'{prefix}' + '07_tables/data/' + f'{TAG}' + '/sensitivity.csv)')])


def figure(kind, caption):
    return ('<figure><img loading="lazy" src="../06_figures/export/' + f'{FIG}' + f'{kind}' + study_value('shape_brightness_publish.l272c11part3') + f'{html.escape(caption)}' + '"><figcaption>' + f'{html.escape(caption)}' + '</figcaption></figure>')


def html_material(data):
    main = ("<section id='shape-brightness'><h2>"+MAIN_TITLE+"</h2><p>"+MAIN_INTRO+"</p>"+
            figure("within",study_value('shape_brightness_publish.l277c28'))+
            "<p>"+MAIN_INTERPRETATION+"</p><p><a href='"+PAGE+study_value('shape_brightness_publish.l278c62')+
            "<a href='"+PAGE+study_value('shape_brightness_publish.l279c29'))
    appendix = ("<section id='reference'><h2>"+SUP_TITLE+"</h2><p>"+SUP_INTRO+"</p>"+
                figure("ranks",study_value('shape_brightness_publish.l281c31'))+
                html_table(SUP_COLUMNS,supplement_rows(data))+"<p>"+supplement_result(data)+"</p><p>"+SUP_SENS+"</p>"+
                figure("sensitivity",study_value('shape_brightness_publish.l283c37'))+"</section>")
    return main, appendix


def page(paper,data):
    main,appendix=html_material(data)
    links={"animal-concordance.csv":study_value('shape_brightness_publish.l289c36'),
           "czi-concordance.csv":study_value('shape_brightness_publish.l290c33'),"field-pairs.csv.gz":study_value('shape_brightness_publish.l290c84'),
           "object-percentiles.csv.gz":study_value('shape_brightness_publish.l291c39'),
           "reference-groups.csv.gz":study_value('shape_brightness_publish.l292c37'),
           "coverage.csv":study_value('shape_brightness_publish.l293c26'),
           "sensitivity.csv":study_value('shape_brightness_publish.l294c29'),"receipt.json":study_value('shape_brightness_publish.l294c121')}
    files="".join(f"<li><a href='../07_tables/data/{TAG}/{name}'>{label}</a></li>" for name,label in links.items())
    out=(study_value('shape_brightness_publish.l296c9')+
         main+study_value('shape_brightness_publish.l304c14')+
         html_table(MAIN_COLUMNS,main_rows(data))+"<p>"+METHODS+"</p>"+
         html_table([study_value('shape_brightness_publish.l306c21'), *MAIN_COLUMNS[2:]],main_coverage(data))+"</section>"+appendix+
         study_value('shape_brightness_publish.l307c9')+files+"</ul></main></body></html>\n")
    atomic_text(paper/"build"/PAGE,out)


def upsert(text, body, anchor, start_mark=START, end_mark=END):
    if (start_mark in text) != (end_mark in text) or text.count(start_mark)>1 or text.count(end_mark)>1:
        raise ValueError("Incomplete or duplicate shape/brightness section")
    block = start_mark+"\n"+body+"\n"+end_mark
    if start_mark in text:
        start=text.index(start_mark)
        end=text.index(end_mark,start)+len(end_mark)
        return text[:start]+block+text[end:]
    if anchor not in text:
        raise ValueError("Manuscript anchor missing: "+anchor)
    return text.replace(anchor,block+"\n\n"+anchor,1)


def gallery_text(text, paper, data=None):
    if not (paper/"07_tables/data"/TAG/"receipt.json").is_file():
        return text
    data = data or verified_tables(paper)
    main,_ = html_material(data)
    caption = study_value('shape_brightness_publish.l329c14')
    historical = study_value('shape_brightness_publish.l330c17')
    anchored = text.replace(caption,historical)
    return upsert(anchored,main,study_value('shape_brightness_publish.l332c32'))


def manuscript_text(text, paper, data=None):
    if not (paper/"07_tables/data"/TAG/"receipt.json").is_file():
        return text
    data=data or verified_tables(paper)
    section=main_md(data,"../")+study_value('shape_brightness_publish.l339c32')+PAGE+"#reference)"
    anchor=re.search(r"^## ",text,re.MULTILINE)
    if not anchor:
        raise ValueError("Four-mouse manuscript has no sections")
    anchor_line=text[anchor.start():text.index("\n",anchor.start())]
    return upsert(text,section,anchor_line)


def include_in_gallery(paper):
    # An already-running cohort publisher can still render an earlier gallery template.
    gallery = paper/"build/four_article_20261127.html"
    if gallery.is_file():
        current = gallery.read_text()
        if START not in current:
            replacement = gallery_text(current, paper)
            if replacement != current:
                atomic_text(gallery, replacement)


def publish(paper):
    paper=paper.resolve()
    data=verified_tables(paper)
    plot(paper,data)
    page(paper,data)
    gallery=paper/"build/four_article_20261127.html"
    atomic_text(gallery,gallery_text(gallery.read_text(),paper,data))
    results=paper/"build/four_mouse_results_ru.md"
    atomic_text(results,manuscript_text(results.read_text(),paper,data))
    chapters=paper/"04_manuscript/ru"
    for name,anchor,section in [
        ("03_methods.md",study_value('shape_brightness_publish.l369c25'), "## "+METHODS_TITLE+"\n\n"+METHODS+study_value('shape_brightness_publish.l369c110')),
        ("08_supplement.md",study_value('shape_brightness_publish.l371c28'),supp_md(data,"../../"))
    ]:
        file=chapters/name
        atomic_text(file,upsert(file.read_text(),section,anchor))
    supplement=chapters/"08_supplement.md"
    atomic_text(supplement, upsert(
        supplement.read_text(), main_md(data, "../../"), study_value('shape_brightness_publish.l377c57'),
        "<!-- shape-brightness-fields-detail:start -->", "<!-- shape-brightness-fields-detail:end -->",
    ))
    print(gallery)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paper",type=Path,default=Path(__file__).resolve().parents[2])
    publish(parser.parse_args().paper)
