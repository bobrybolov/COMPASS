"""Render companion figures on morphology, photometry, Z windows and linking."""
from study_inputs import study_value
import json
from pathlib import Path

from style_a_extra_acquisition import FUNCTIONS, render as acquisition
from style_a_extra_numeric import render as biological

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"build/figure_style_series/supplement_extra"


def build():
    OUT.mkdir(parents=True,exist_ok=True)
    records=[]
    catalog=json.loads((ROOT/"build/full_gallery_ru/figures.json").read_text())
    for entry in catalog:
        if entry["section"] not in ("bio","methods"):
            continue
        stem=Path(entry["sources"][0]).stem
        dest=OUT/stem
        sources=acquisition(stem,dest) if stem in FUNCTIONS else biological(stem,dest)
        if sources is None:
            continue
        caption=entry["caption"]
        if stem.startswith("four_TH_shape_"):
            caption=study_value('style_a_extra_series.l26c20')
        if stem.startswith(("four_profiles_","four_profile_domains_")) and "BASE" in stem:
            caption+=study_value('style_a_extra_series.l28c21')
        records.append(dict(id=stem,title=entry["title"],svg=stem+".svg",pdf=stem+".pdf",caption=caption,sources=sources,original=entry["sources"][0],family=entry["section"]))
    if len(records)!=study_value('style_a_extra_series.l30c21'):
        raise ValueError(f"Expected 16 figures, got {len(records)}")
    (OUT/"manifest.json").write_text(json.dumps(records,ensure_ascii=False,indent=2)+"\n")


if __name__=="__main__":
    build()
