"Study-dependent module description is in the Dataset."
from study_inputs import study_value
import base64
from hashlib import sha256
from html import escape
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image
import tifffile

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "06_figures/workflow"
MICRO = ROOT / "06_figures/graphical_abstract"
NAME = study_value('current.build_compass_workflow.l19c7')
LOGO_SHA = study_value('current.build_compass_workflow.l20c11')
W, H = 960, 762
TEAL, INK, MUTED, BORDER = "#39676b", "#17282b", "#46575a", "#c9d4d3"

COPY = {
    "ru": {
        "title":study_value('current.build_compass_workflow.l26c16'),
        "input":(study_value('current.build_compass_workflow.l27c17'),study_value('current.build_compass_workflow.l27c72'),study_value('current.build_compass_workflow.l27c113')),
        "window":(study_value('current.build_compass_workflow.l28c18'),study_value('current.build_compass_workflow.l28c78')),
        "w":(study_value('current.build_compass_workflow.l29c13'),study_value('current.build_compass_workflow.l29c55')),
        "raw":(study_value('current.build_compass_workflow.l30c15'),study_value('current.build_compass_workflow.l30c61')),
        "base":(study_value('current.build_compass_workflow.l31c16'),study_value('current.build_compass_workflow.l31c47'),study_value('current.build_compass_workflow.l31c94'),study_value('current.build_compass_workflow.l31c136')),
        "local":(study_value('current.build_compass_workflow.l32c17'),study_value('current.build_compass_workflow.l32c57'),study_value('current.build_compass_workflow.l32c104'),study_value('current.build_compass_workflow.l32c162')),
        "masks":(study_value('current.build_compass_workflow.l33c17'),study_value('current.build_compass_workflow.l33c77'),study_value('current.build_compass_workflow.l33c193')),
        "check":(study_value('current.build_compass_workflow.l34c17'),study_value('current.build_compass_workflow.l34c47'),study_value('current.build_compass_workflow.l34c110'),study_value('current.build_compass_workflow.l34c162'),study_value('current.build_compass_workflow.l34c228')),
        "geometry":(study_value('current.build_compass_workflow.l35c20'),study_value('current.build_compass_workflow.l35c88'),study_value('current.build_compass_workflow.l35c152')),
        "photo":(study_value('current.build_compass_workflow.l36c17'),study_value('current.build_compass_workflow.l36c77'),study_value('current.build_compass_workflow.l36c133')),
        "animal":(study_value('current.build_compass_workflow.l37c18'),study_value('current.build_compass_workflow.l37c47')),
        "group":(study_value('current.build_compass_workflow.l38c17'),study_value('current.build_compass_workflow.l38c50')),
        "desc":study_value('current.build_compass_workflow.l39c15'),
    },
    "en": {
        "title":study_value('current.build_compass_workflow.l42c16'),
        "input":(study_value('current.build_compass_workflow.l43c17'),study_value('current.build_compass_workflow.l43c42'),study_value('current.build_compass_workflow.l43c81')),
        "window":(study_value('current.build_compass_workflow.l44c18'),study_value('current.build_compass_workflow.l44c61')),
        "w":(study_value('current.build_compass_workflow.l45c13'),study_value('current.build_compass_workflow.l45c31')),
        "raw":("Raw image",study_value('current.build_compass_workflow.l46c27')),
        "base":("Shared model (BASE)","Pretrained cpsam_v2 weights","Common Z-linking rule G0",study_value('current.build_compass_workflow.l47c95')),
        "local":("Local models (LOCAL)",study_value('current.build_compass_workflow.l48c40'),study_value('current.build_compass_workflow.l48c79'),study_value('current.build_compass_workflow.l48c116')),
        "masks":(study_value('current.build_compass_workflow.l49c17'),study_value('current.build_compass_workflow.l49c48'),study_value('current.build_compass_workflow.l49c116')),
        "check":(study_value('current.build_compass_workflow.l50c17'),study_value('current.build_compass_workflow.l50c39'),study_value('current.build_compass_workflow.l50c81'),study_value('current.build_compass_workflow.l50c122'),study_value('current.build_compass_workflow.l50c161')),
        "geometry":(study_value('current.build_compass_workflow.l51c20'),study_value('current.build_compass_workflow.l51c57'),study_value('current.build_compass_workflow.l51c95')),
        "photo":(study_value('current.build_compass_workflow.l52c17'),study_value('current.build_compass_workflow.l52c49'),study_value('current.build_compass_workflow.l52c89')),
        "animal":(study_value('current.build_compass_workflow.l53c18'),study_value('current.build_compass_workflow.l53c38')),
        "group":(study_value('current.build_compass_workflow.l54c17'),study_value('current.build_compass_workflow.l54c36')),
        "desc":study_value('current.build_compass_workflow.l55c15'),
    },
}


def data_uri(mime, data):
    return f'data:{mime};base64,' + base64.b64encode(data).decode()


def native_example():
    # The OME file is ordered by RGB. The recorded windows are in TH, NeuN, DAPI order.
    info = json.loads((MICRO/"field.json").read_text())
    with tifffile.TiffFile(MICRO/"GA01_native_crop.ome.tif") as image:
        assert image.series[0].axes == "CYX"
        raw = image.asarray()
    assert info["display_lut"] == {"R":"NeuN (AF647)", "G":"TH (AF488)", "B":"DAPI"}
    bounds = np.array(info["limits_adu"])[[1,0,2]]
    lo, hi = bounds[:,:,None,None].transpose(1,0,2,3)
    rgb = np.clip((raw-lo)/(hi-lo), 0, 1).transpose(1,2,0)
    stream=BytesIO()
    Image.fromarray(np.rint(255*rgb).astype("uint8")).save(stream,format="PNG")
    return data_uri("image/png",stream.getvalue()), info["width_um"]


def diagram(lang):
    t = COPY[lang]
    art = (OUT/"compass-logo.svg").read_bytes()
    assert sha256(art).hexdigest() == LOGO_SHA
    crop, crop_um = native_example()
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'width="180mm" height="{180*H/W:.3f}mm" viewBox="0 0 {W} {H}" role="img" '
        f'aria-labelledby="wf-title wf-desc" xml:lang="{lang}">',
        f'<title id="wf-title">COMPASS — {escape(t["title"])}</title><desc id="wf-desc">{escape(t["desc"])}</desc>',
        '<defs>',
    ]
    for name,col in (("flow",TEAL),("test",MUTED)):
        svg.append(f'<marker id="{name}" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" '
                   f'orient="auto"><path d="M0 1 L7 4 L0 7" fill="none" stroke="{col}" stroke-width="1.25"/></marker>')
    svg.extend(['</defs>','<rect width="100%" height="100%" fill="white"/>'])
    def rect(x,y,w,h,fill="white",stroke=BORDER):
        svg.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="{fill}" stroke="{stroke}" stroke-width="1.1"/>')
    def label(x,y,content,size=15,weight=400,col=INK):
        svg.append(f'<text x="{x}" y="{y}" fill="{col}" font-family="Arial, Helvetica, sans-serif" '
                   f'font-size="{size}" font-weight="{weight}">{escape(content)}</text>')
    def path(d, arrow=True, dashed=False):
        mode="test" if dashed else "flow"
        end=f' marker-end="url(#{mode})"' if arrow else ""
        dash=' stroke-dasharray="5 4"' if dashed else ""
        svg.append(f'<path d="{d}" fill="none" stroke="{MUTED if dashed else TEAL}" stroke-width="1.65" '
                   f'stroke-linejoin="round"{end}{dash}/>')
    def box(x,y,w,h,phrases,fill="white",heading=18,body=15):
        rect(x,y,w,h,fill)
        label(x+14,y+24,phrases[0],heading,700)
        for j,line in enumerate(phrases[1:]):
            label(x+14,y+47+19*j,line,body,400,MUTED)

    # The master artwork remains unaltered. The source CZI example illustrates the markers.
    svg.append(f'<image x="21" y="13" width="149" height="49" xlink:href="{data_uri("image/svg+xml",art)}"/>')
    label(198,36,t["title"],27,700)
    label(199,62,NAME,16,400,MUTED)
    path("M25 82 H935",False)
    svg.append(f'<image x="25" y="100" width="83" height="83" xlink:href="{crop}"/>')
    bar=83*5/crop_um
    svg.append(f'<path d="M31 176 h{bar:.3f}" stroke="white" stroke-width="2"/>')
    label(31,170,"5 µm",10,600,"white")
    for i,s in enumerate(t["input"]):
        label(124,(study_value('current.build_compass_workflow.l122c19'),study_value('current.build_compass_workflow.l122c23'),study_value('current.build_compass_workflow.l122c27'))[i],s,(study_value('current.build_compass_workflow.l122c38'),study_value('current.build_compass_workflow.l122c41'),study_value('current.build_compass_workflow.l122c44'))[i],700 if i==0 else 400,INK if i==0 else MUTED)
    path("M418 142 H461")
    label(479,118,t["window"][0],19,700)
    for i in range(13):
        rect(479+i*16,132,12,15,"#678d90" if 2<=i<study_value('current.build_compass_workflow.l126c50') else "#edf2f2",TEAL if 2<=i<study_value('current.build_compass_workflow.l126c81') else BORDER)
    label(479,171,t["window"][1],15,400,MUTED)
    path("M692 183 V203 H288 V220")
    path("M692 203 H775 V220")
    box(25,222,563,66,t["w"],"#f1f6f5")
    box(623,222,294,66,t["raw"],"#f1f6f5")
    path("M288 289 V301 H167 V315")
    path("M288 301 H450 V315")
    box(25,317,273,99,t["base"])
    box(315,317,273,99,t["local"],body=14.2)
    path("M167 417 V432 H287 V445")
    path("M450 417 V432 H287",False)
    box(25,447,563,85,t["masks"],"#f1f6f5",body=14.8)
    # A terminal held-out comparison, and a separate raw-signal path that bypasses W.
    path("M588 486 H603 V385 H620",dashed=True)
    box(623,321,294,128,t["check"],heading=17,body=13.6)
    path("M917 255 H937 V545 H763 V559")
    path("M287 533 V559")
    path("M287 545 H642 V559")
    box(25,561,455,88,t["geometry"])
    box(505,561,412,88,t["photo"])
    path("M245 650 V664 H235 V677")
    path("M707 650 V664 H245",False)
    rect(25,679,892,68,"#edf4f3",BORDER)
    label(40,705,t["animal"][0],18,700)
    label(40,729,t["animal"][1],15,400,MUTED)
    path(study_value('current.build_compass_workflow.l152c9'))
    label(536,705,t["group"][0],18,700)
    label(536,729,t["group"][1],15,400,MUTED)
    svg.append("</svg>")
    return "\n".join(svg)


def export_figures():
    with TemporaryDirectory(prefix="compass-workflow-") as tmp:
        tmp = Path(tmp)
        chrome = shutil.which("chromium") or shutil.which("google-chrome") or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        for lang in COPY:
            name=f"WF01_{lang}"
            svg = diagram(lang)
            (OUT/f"{name}.svg").write_text(svg)
            htmlfile=tmp/f"{name}.html"
            htmlfile.write_text(f'<meta charset="utf-8"><style>@page{{size:180mm {180*H/W:.3f}mm;margin:0}}'
                                'html,body{margin:0;padding:0}svg{display:block}</style>'+svg)
            pdf=OUT/f"{name}.pdf"
            subprocess.run([chrome,"--headless","--disable-gpu","--disable-background-networking",
                            "--no-first-run",f"--user-data-dir={tmp}/chrome-{lang}","--no-pdf-header-footer",
                            f"--print-to-pdf={pdf}",htmlfile.as_uri()],capture_output=True,check=True,timeout=55)
            subprocess.run(["pdftoppm","-r","300","-png","-singlefile",str(pdf),str(OUT/name)],check=True)


if __name__ == "__main__":
    export_figures()
