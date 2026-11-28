"""Assemble the four publication figure collections, bookmarks, captions and provenance."""
from study_inputs import study_value
import csv
import hashlib
import io
import json
import os
from html import escape
from pathlib import Path
from urllib.parse import quote

from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, KeepTogether

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build/figure_style_series"
GROUPS = {
    "main":(study_value('style_a_atlas.l23c12'),study_value('style_a_atlas.l23c46')),
    "support":(study_value('style_a_atlas.l24c15'),study_value('style_a_atlas.l24c63')),
    "summary":(study_value('style_a_atlas.l25c15'),study_value('style_a_atlas.l25c49')),
    "supplement":(study_value('style_a_atlas.l26c18'),study_value('style_a_atlas.l26c68')),
}


def read(folder):
    rows=json.loads((OUT/folder/"manifest.json").read_text())
    return [dict(row,svg=folder+"/"+row["svg"],pdf=folder+"/"+row["pdf"]) for row in rows]


def load():
    items={key:read(key) for key in ("main","support","summary")}
    named=read("supplement_named")
    folders=("supplement_extra","supplement_dense","supplement_legacy","supplement_biosheets","supplement_techplots","supplement_check")
    extras=[r for folder in folders for r in read(folder)]
    originals={r["original"]:r for r in extras}
    if len(extras)!=len(originals):
        raise ValueError("Duplicate supplemental source figure")
    catalog=json.loads((ROOT/"build/full_gallery_ru/figures.json").read_text())
    expectations=[r for r in catalog if r["section"] in ("bio","methods")]
    assert set(originals)=={r["sources"][0] for r in expectations} and len(originals)==study_value('style_a_atlas.l45c87')
    for r in named:r["subgroup"]=study_value('style_a_atlas.l46c33')
    extra=[]
    for c in expectations:
        r=originals[c["sources"][0]]
        r["subgroup"]=study_value('style_a_atlas.l50c22') if c["section"]=="bio" else study_value('style_a_atlas.l50c98')
        extra.append(r)
    items["supplement"]=named+extra
    assert [len(g) for g in items.values()]==[study_value('style_a_atlas.l53c46'),study_value('style_a_atlas.l53c48'),study_value('style_a_atlas.l53c51'),study_value('style_a_atlas.l53c54')]
    assert sorted(n for r in items["support"] for n in r["notes"])==list(range(1,study_value('style_a_atlas.l54c81')))
    measures=[m for r in items["summary"] for m in r["measures"]]
    with (ROOT/"07_tables/data/four_mouse_measurements_for_figures.csv").open() as f:
        expected_measures={r["endpoint"] for r in csv.DictReader(f)}
    assert len(measures)==len(set(measures))==study_value('style_a_atlas.l58c46') and set(measures)==expected_measures
    for group,rows in items.items():
        for i,r in enumerate(rows,1):
            r["label"]={"main":study_value('style_a_atlas.l61c31')+r["id"],"support":study_value('style_a_atlas.l61c67')+", ".join(map(str,r.get("notes",[]))),
                        "summary":(study_value('style_a_atlas.l62c34part0') + f'{i}' + study_value('style_a_atlas.l62c34part2') + f'{len(rows)}'),"supplement":(study_value('style_a_atlas.l62c81')+r["id"] if i<=study_value('style_a_atlas.l62c113') else f"{r.get('subgroup','')} · {i-9}")}[group]
            r["anchor"]=f"{group}-{i:02d}"
            for f in ("pdf","svg"):assert (OUT/r[f]).is_file(),r[f]
            for s in r["sources"]:
                target=ROOT/s.split("#")[0];assert target.exists(),s
    return items


def caption_pages(group,rows):
    family=Path("/System/Library/Fonts/Supplemental")
    for name,style in [("Arial","Arial.ttf"),("Arial-Bold","Arial Bold.ttf")]:
        if name not in pdfmetrics.getRegisteredFontNames():pdfmetrics.registerFont(TTFont(name,str(family/style)))
    styles={key:ParagraphStyle(key,fontName=font,fontSize=size,leading=lead,textColor=colors.HexColor("#252525"),spaceAfter=after,alignment=TA_LEFT)
            for key,font,size,lead,after in [("title","Arial-Bold",13,16,9),("label","Arial-Bold",9,11.5,2),("caption","Arial",8.5,11.5,8)]}
    buf=io.BytesIO();doc=SimpleDocTemplate(buf,pagesize=(180*mm,235*mm),leftMargin=12*mm,rightMargin=12*mm,topMargin=12*mm,bottomMargin=15*mm)
    story=[Paragraph(study_value('style_a_atlas.l77c21'),styles["title"]),Paragraph(GROUPS[group][0],styles["caption"])]
    for r in rows:
        story.append(KeepTogether([Paragraph(escape(r['label']+" · "+r['title']),styles["label"]),Paragraph(escape(r['caption']),styles["caption"])]))
    doc.build(story);buf.seek(0);return buf


def portfolio(group,rows):
    writer=PdfWriter()
    for r in rows:
        n=len(writer.pages);reader=PdfReader(OUT/r["pdf"])
        writer.append(reader,import_outline=False)
        r["print_pages"]=len(reader.pages)
        writer.add_outline_item(r["label"]+" · "+r["title"],n)
    n=len(writer.pages);writer.append(PdfReader(caption_pages(group,rows)),import_outline=False)
    writer.add_outline_item(study_value('style_a_atlas.l91c28'),n)
    writer.add_metadata({"/Title":GROUPS[group][0]+" · COMPASS","/Subject":study_value('style_a_atlas.l92c76')})
    with (OUT/(group+".pdf")).open("wb") as f:writer.write(f)


def link(path):return quote(path,safe="/#.-_")


def card(r):
    sources="".join(f'<li><a href="{escape(link(os.path.relpath(ROOT/s,OUT)))}">{escape(s)}</a></li>' for s in r["sources"])
    metrics=((study_value('style_a_atlas.l101c13part0') + f"{len(r['measures'])}" + '.</p>') if "measures" in r else "")
    anchors=''.join(f'<span id="note-{n}" class="note-anchor"></span>' for n in r.get("notes",[]))
    s=escape(link(r["svg"]));p=escape(link(r["pdf"]));title=escape(r["title"])
    return ('<article class="card" id="' + f"{r['anchor']}" + '" data-group="' + f"{r['anchor'].split('-')[0]}" + '">' + f'{anchors}' + '\n      <div class="label">' + f"{escape(r['label'])}" + '</div><h3>' + f'{title}' + '</h3>\n      <a class="preview" href="' + f'{s}' + study_value('style_a_atlas.l104c11part12') + f'{title}' + '"><img src="' + f'{s}' + '" alt="' + f'{title}' + '" loading="lazy" decoding="async"></a>\n      <p class="caption">' + f"{escape(r['caption'])}" + '</p>' + f'{metrics}' + '\n      <div class="actions"><a href="' + f'{s}' + study_value('style_a_atlas.l104c11part24') + f'{p}' + study_value('style_a_atlas.l104c11part26') + f"{len(r['sources'])}" + ')</summary><ul>' + f'{sources}' + '</ul></details></article>')


CSS='''
:root{font:16px/1.46 Arial,Helvetica,sans-serif;color:#222;background:white}*{box-sizing:border-box}
body{margin:0}main,header,footer{width:min(1260px,100%);margin:auto;padding:22px clamp(16px,4vw,55px)}
header{padding-bottom:8px}h1{font-size:clamp(1.8rem,3.3vw,2.65rem);font-weight:600;letter-spacing:-.032em;margin:5px 0 12px;line-height:1.15}
h2{font-size:1.55rem;letter-spacing:-.02em;line-height:1.18;margin:0 0 6px}
h3{font-size:1.02rem;line-height:1.28;margin:4px 0 10px}p{max-width:95ch}.meta,.label,.measures,.count{color:#525555;font-size:.84rem}
a{color:#30585d;text-underline-offset:3px}nav,.actions,.links,.control{display:flex;gap:8px 21px;align-items:baseline;flex-wrap:wrap}
nav{padding:16px 0 12px;border-top:1px solid #bbb;border-bottom:1px solid #ccc}
nav a{padding:3px 0;text-decoration:none;color:#424545}nav a[aria-current="page"]{font-weight:bold;color:#222;border-bottom:2px solid #444}
.control{margin:16px 0 0}.control label{font-size:.92rem}input{padding:7px 9px;border:1px solid #999;border-radius:2px;width:min(28ch,55vw);font:inherit}
.intro{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
.desc{margin:6px 0 20px;color:#474747}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:28px 28px;margin-bottom:32px}
.card{min-width:0;position:relative;border-top:1px solid #c6c7c7;padding-top:12px;scroll-margin:12px}
.preview{display:flex;align-items:center;justify-content:center;width:100%;height:clamp(220px,22vw,320px);background:white;margin:6px 0 12px;outline:1px solid #eee}
.preview img{max-width:100%;height:100%;object-fit:contain;display:block}.caption{margin:6px 0 9px;font-size:.91rem;line-height:1.48}
.details,details{margin-top:10px;font-size:.82rem;color:#444}details li{overflow-wrap:anywhere;margin-top:5px}
summary{cursor:pointer}.actions,.links{font-size:.88rem}.links{margin:20px 0}.group{margin-bottom:30px}.sub{margin:28px 0 12px;font-size:1.05rem}
.notes{font-size:.9rem;line-height:2}.notes a{padding:4px}.note-anchor{position:absolute;top:0}
footer{border-top:1px solid #bbb;font-size:.89rem}a:focus-visible,input:focus-visible,summary:focus-visible{outline:2px solid #335c62;outline-offset:3px}
[hidden]{display:none !important}@media(max-width:760px){.grid{grid-template-columns:1fr}.preview{height:260px}.links{gap:6px 14px}}
@media print{nav,.control,.links,.actions,details,footer,.notes,.count{display:none}.grid{display:block}.card{break-inside:avoid}.preview{height:auto}.preview img{max-height:145mm}header,main{padding:0}}
'''
JS=study_value('style_a_atlas.l134c3')


def gallery(data):
    sections=[]
    for g,rows in data.items():
        title,desc=GROUPS[g]
        links=study_value('style_a_atlas.l157c14')+''.join(f'<a href="#note-{n}">{n}</a>' for n in range(1,20))+'</div>' if g=="support" else ""
        if g=="summary":links+=study_value('style_a_atlas.l158c31')
        groups={}
        for r in rows:groups.setdefault(r.get("subgroup",""),[]).append(r)
        body=''.join((f'<h3 class="sub">{escape(k)} · {len(v)}</h3>' if k else '')+'<div class="grid">'+''.join(card(r) for r in v)+'</div>' for k,v in groups.items())
        sections.append(('<section class="group" id="' + f'{g}' + '"><div class="intro"><h2>' + f'{title}' + '</h2><a href="' + f'{g}' + study_value('style_a_atlas.l162c24part6') + f'{len(rows)}' + study_value('style_a_atlas.l162c24part8') + f'{desc}' + '</p>' + f'{links}' + f'{body}' + '</section>'))
    nav=''.join(f'<a href="#{g}">{GROUPS[g][0]} <span class="count">({len(rows)})</span></a>' for g,rows in data.items())
    return (study_value('style_a_atlas.l164c11part0') + f'{CSS}' + study_value('style_a_atlas.l164c11part2') + f'{nav}' + study_value('style_a_atlas.l164c11part4') + f"{''.join(sections)}" + study_value('style_a_atlas.l164c11part6') + f'{JS}' + '</script></body></html>')


def main():
    items=load()
    for name,rows in items.items():portfolio(name,rows)
    for rows in items.values():
        for r in rows:
            r["svg_sha256"]=hashlib.sha256((OUT/r["svg"]).read_bytes()).hexdigest()
    (OUT/"catalog.json").write_text(json.dumps(items,ensure_ascii=False,indent=2)+"\n")
    (OUT/"index.html").write_text(gallery(items))


if __name__=="__main__":main()
