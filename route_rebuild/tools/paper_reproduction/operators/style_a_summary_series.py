"""Render the 73 four-control measurements, with mouse-level denominators and sources."""
from study_inputs import study_value
import csv
import json
import math
import statistics
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import matplotlib as mpl
mpl.use("Agg")
from matplotlib import pyplot as plt

from figure_style_a import GUIDE, INK, LABEL, PROFILE_SYMBOLS, Plate


ROOT = Path(__file__).resolve().parents[1]
CSV = "07_tables/data/four_mouse_measurements_for_figures.csv"
OUT = ROOT / "build/figure_style_series/summary"
MICE = (study_value('style_a_summary_series.l21c8'), study_value('style_a_summary_series.l21c18'), study_value('style_a_summary_series.l21c28'), study_value('style_a_summary_series.l21c40'))
WEEKS = ("1", "4", "6", "8")
MARKERS = ("TH", "NeuN", "DAPI")
GEOMETRY = study_value('style_a_summary_series.l24c11')
STRICT = study_value('style_a_summary_series.l25c9')
MORPH = study_value('style_a_summary_series.l26c8')
PROFILE = study_value('style_a_summary_series.l27c10')
SPATIAL = study_value('style_a_summary_series.l28c10')
WEIGHTED = study_value('style_a_summary_series.l29c11')


@dataclass(frozen=True)
class Sheet:
    title: str
    keys: tuple
    context: str
    detail: str


def sheets():
    result = []
    def add(title, keys, context, detail):
        result.append(Sheet(title, tuple(keys), context, detail))

    add(study_value('style_a_summary_series.l45c8'), ["fields", "czi", "volume_9z_mm3"], study_value('style_a_summary_series.l45c109'), GEOMETRY + study_value('style_a_summary_series.l45c186'))
    for kind, label in (("count", study_value('style_a_summary_series.l46c34')), ("density", study_value('style_a_summary_series.l46c78'))):
        add(label + study_value('style_a_summary_series.l47c20'), [f"{kind}_{m}" for m in MARKERS],
            study_value('style_a_summary_series.l48c12'), STRICT + " " + GEOMETRY)
    for target, donor in [("TH", "NeuN"), ("NeuN", "DAPI")]:
        for domain, name in [("frame_all_ids", study_value('style_a_summary_series.l50c47')), ("mask_union_4", study_value('style_a_summary_series.l50c111')), ("mask_all_ids", study_value('style_a_summary_series.l50c163'))]:
            suffix = f"{target}_{donor}_donor_{domain}"
            keys = [f"{prefix}_{suffix}" for prefix in ("domain_mm3", "count", "density")]
            detail = STRICT + (study_value('style_a_summary_series.l53c30part0') + f'{donor}' + '.') if domain.startswith("frame") else STRICT + (study_value('style_a_summary_series.l53c136part0') + f'{donor}' + '.')
            add((f'{target}' + study_value('style_a_summary_series.l54c16part1') + f'{name}' + ' ' + f'{donor}'), keys, study_value('style_a_summary_series.l54c59'), detail)
    for prefix, label in (("volume_um3", study_value('style_a_summary_series.l55c41')), ("sphericity", study_value('style_a_summary_series.l55c71')), ("axis_ratio_L1_L2", study_value('style_a_summary_series.l55c119'))):
        add((f'{label}' + study_value('style_a_summary_series.l56c12part1')), [f"{prefix}_{m}" for m in MARKERS],
            study_value('style_a_summary_series.l57c12'), MORPH)
    for marker in ("NeuN", "DAPI", "TH"):
        desc = study_value('style_a_summary_series.l59c15') if marker == "NeuN" else study_value('style_a_summary_series.l59c98')
        comp = ("C0",) if marker == "TH" else ("C0", "C1", "C2")
        if marker == "TH":
            add(study_value('style_a_summary_series.l62c16'), [f"profile_TH_{k}" for k in ("C0", "assigned", "unassigned")], desc + study_value('style_a_summary_series.l62c145'),
                PROFILE + study_value('style_a_summary_series.l63c26'))
        else:
            add((study_value('style_a_summary_series.l65c16part0') + f'{marker}'), [f"profile_{marker}_{k}" for k in comp], desc + study_value('style_a_summary_series.l65c103'), PROFILE)
            add((study_value('style_a_summary_series.l66c16part0') + f'{marker}'), [f"profile_{marker}_{k}" for k in ("assigned", "unassigned")], desc + study_value('style_a_summary_series.l66c148'), PROFILE)
    add(study_value('style_a_summary_series.l67c8'), [f"neun_max_xy_C{i}" for i in range(3)], study_value('style_a_summary_series.l67c124'),
        study_value('style_a_summary_series.l68c8'))
    pairs = [
        (study_value('style_a_summary_series.l70c9'), "TH_to_NeuN_after", "TH_to_NeuN_qualified_density"),
        (study_value('style_a_summary_series.l71c9'), "NeuN_to_TH_qualified_pct", "NeuN_to_TH_qualified_density"),
        (study_value('style_a_summary_series.l72c9'), "DAPI_to_NeuN_qualified_pct", "DAPI_to_NeuN_qualified_density"),
        (study_value('style_a_summary_series.l73c9'), "NeuN_number_of_DAPI_1_pct", "NeuN_number_of_DAPI_1_density"),
        (study_value('style_a_summary_series.l74c9'), "NeuN_TH_and_one_DAPI_yes_pct", "NeuN_TH_and_one_DAPI_yes_density"),
        (study_value('style_a_summary_series.l75c9'), "DAPI_both_qualified_both_pct", "DAPI_both_qualified_both_density"),
        (study_value('style_a_summary_series.l76c9'), "DAPI_to_TH_zero_pct", "DAPI_to_TH_zero_density"),
        (study_value('style_a_summary_series.l77c9'), "DAPI_both_zero_both_pct", "DAPI_both_zero_both_density"),
    ]
    for title, pct, density in pairs:
        add(title, [pct, density], study_value('style_a_summary_series.l80c35'), SPATIAL)
    add(study_value('style_a_summary_series.l81c8'), [study_value('style_a_summary_series.l81c72'), study_value('style_a_summary_series.l81c95')],
        study_value('style_a_summary_series.l82c8'),
        study_value('style_a_summary_series.l83c8') + WEIGHTED)
    add(study_value('style_a_summary_series.l84c8'), ["th_in_neun_p_net", "th_in_neun_p_core_qualified_gt_reference", "th_in_neun_p_rim_qualified_gt_reference"],
        study_value('style_a_summary_series.l85c8'),
        study_value('style_a_summary_series.l86c8') + WEIGHTED)
    return result


@lru_cache(None)
def read_table(rel):
    with (ROOT / rel).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def near(actual, expected):
    if not math.isclose(float(actual), float(expected), rel_tol=1e-10, abs_tol=1e-11):
        raise ValueError((study_value('style_a_summary_series.l98c25part0') + f'{actual}' + study_value('style_a_summary_series.l98c25part2') + f'{expected}'))


def verify_row(r):
    vals = [float(r[m]) for m in MICE if r[m]]
    assert len(vals) == int(r["n_mice"]) and (ROOT / r["source_table"]).is_file()
    assert r["unit"] and r["operator"] and r["rule_ru"]
    for key, fn in [("median", statistics.median), ("min", min), ("max", max)]:
        near(r[key], fn(vals))
    if r["ratio_multiplier"]:
        for m in MICE:
            if r[m]:
                near(r[m], float(r["numerator_" + m]) / float(r["denominator_" + m]) * float(r["ratio_multiplier"]))


def num(value, places):
    s = format(float(value), f",.{places}f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s.replace(",", " ").replace(".", ",")


def formatted(value, unit):
    if unit == study_value('style_a_summary_series.l121c15'):
        return num(value, 8)
    if unit.startswith(study_value('style_a_summary_series.l123c23')):
        return num(value, 3)
    return num(value, 1)


def support(r):
    key, unit = r["endpoint"], r["unit"]
    if r["ratio_multiplier"]:
        density = r["ratio_multiplier"] == "1"
        title = study_value('style_a_summary_series.l132c16') if density else study_value('style_a_summary_series.l132c72')
        prec = 8 if density else 0
        return title, [f"{num(r['numerator_'+m], 0)} / {num(r['denominator_'+m], prec)}" if r[m] else "—" for m in MICE]
    if r["section"] == study_value('style_a_summary_series.l135c23'):
        feat = key.rsplit("_", 1)[0]
        rs = [x for x in read_table(r["source_table"]) if (x["branch"],x["channel"],x["zone"],x["qc"],x["z"],x["feature"]) ==
              ("LOCAL",r["marker"],"inner_complete","UNION_4","3",feat)]
        value, ncol, title = "median", "N", study_value('style_a_summary_series.l139c44')
    elif key.startswith("neun_max_xy"):
        rs = [x for x in read_table(r["source_table"]) if x["component"] == key[-1]]
        value, ncol, title = "median_max_xy_area_um2", "n", study_value('style_a_summary_series.l142c60')
    elif key.startswith(study_value('style_a_summary_series.l143c24')):
        rs = [x for x in read_table(r["source_table"]) if x["scope"] == "eq3_matched" and x["feature"] == key.removeprefix(study_value('style_a_summary_series.l144c123'))]
        value, ncol, title = "concordance", "fields_evaluable", study_value('style_a_summary_series.l145c64')
    elif key.startswith("th_in_neun_"):
        rs = [x for x in read_table(r["source_table"]) if x["scope"] == "ge3" and x["comparator"] == "zero"]
        value, ncol, title = key.removeprefix("th_in_neun_"), "fields", study_value('style_a_summary_series.l148c72')
    else:
        return "", [""] * len(MICE)
    by_week = {x["week"]:x for x in rs}
    assert len(rs) == len(by_week)
    result = []
    for m, wk in zip(MICE, WEEKS):
        if not r[m]:
            result.append("—")
            continue
        x = by_week[wk]
        near(float(x[value]) * (100 if unit.startswith("%") else 1), r[m])
        result.append(f"{num(x['pairs'], 0)} · {num(x[ncol], 0)}" if title.startswith(study_value('style_a_summary_series.l160c87')) else num(x[ncol], 0))
    return title, result


def heading(row):
    key, tag = row["endpoint"], row["marker"]
    if row["section"] == study_value('style_a_summary_series.l166c25'):
        if key.startswith(("count_", "density_")):
            return {"TH": study_value('style_a_summary_series.l168c26'), "NeuN": study_value('style_a_summary_series.l168c49'), "DAPI": study_value('style_a_summary_series.l168c74')}[tag]
        return {"fields":study_value('style_a_summary_series.l169c25'), "czi":study_value('style_a_summary_series.l169c56'), "volume_9z_mm3":study_value('style_a_summary_series.l169c90')}[key]
    if row["section"] == study_value('style_a_summary_series.l170c25'):
        return study_value('style_a_summary_series.l171c15') if key.startswith("domain_") else (study_value('style_a_summary_series.l171c78') if key.startswith("count_") else study_value('style_a_summary_series.l171c156'))
    if row["section"] == study_value('style_a_summary_series.l172c25'):
        return {"TH":study_value('style_a_summary_series.l173c21'), "NeuN":study_value('style_a_summary_series.l173c43'), "DAPI":study_value('style_a_summary_series.l173c67')}[tag]
    if key.startswith("neun_max_xy_"):
        return study_value('style_a_summary_series.l175c15') + key[-2:]
    if row["section"] == study_value('style_a_summary_series.l176c25'):
        return study_value('style_a_summary_series.l177c15') if key.endswith("density") else study_value('style_a_summary_series.l177c114')
    if key.startswith("th_in_neun_"):
        return {"th_in_neun_p_net":study_value('style_a_summary_series.l179c35'), "th_in_neun_p_core_qualified_gt_reference":study_value('style_a_summary_series.l179c117'),"th_in_neun_p_rim_qualified_gt_reference":study_value('style_a_summary_series.l179c186')}[key]
    return row["measurement_ru"]


def ticks(rows, row):
    unit = row["unit"]
    if unit.startswith("%"):
        return [0,25,50,75,100]
    if row["endpoint"].startswith("sphericity_"):
        return [.6,.65,.7,.75,.8]
    if row["endpoint"].startswith("axis_ratio_L1_L2_"):
        return [1,1.2,1.4,1.6,1.8]
    maximum = max(float(x["max"]) for x in rows if x["unit"] == unit)
    base = 10 ** math.floor(math.log10(maximum / 3))
    step = next(n * base for n in (1,2,2.5,5,10) if 3 * n * base >= maximum)
    return [i*step for i in range(math.ceil(maximum/step)+1)]


def symbol(key):
    for i in range(3):
        if key.endswith(f"_C{i}"):
            return PROFILE_SYMBOLS[i]
    if key.endswith("_unassigned"):
        return PROFILE_SYMBOLS[3]
    return "o", INK, INK


class SheetPlate(Plate):
    def __init__(self, height):
        self.fig = plt.figure(figsize=(180/25.4, height/25.4), dpi=130, facecolor="white")
        self.ax = self.fig.add_axes((0,0,1,1))
        self.ax.set(xlim=(0,180), ylim=(height,0), aspect="equal")
        self.ax.set_axis_off()


def panel(p, top, letter, row, scale):
    key, unit = row["endpoint"], row["unit"]
    p.panel(5.5, top, letter, heading(row))
    p.text(174.5, top, unit, align="right", color=LABEL)
    sup_header, sup = support(row)
    left, right, value_x = 31, 92, 120
    p.text(5.5, top+5.8, study_value('style_a_summary_series.l220c25'), color=LABEL)
    p.text(value_x, top+5.8, study_value('style_a_summary_series.l221c29'), align="right", color=LABEL)
    p.text(174.5, top+5.8, sup_header, align="right", color=LABEL)
    def xpos(v):
        return left+(right-left)*(float(v)-scale[0])/(scale[-1]-scale[0])
    guide = 50 if unit.startswith("%") and not row["ratio_multiplier"] else scale[len(scale)//2]
    if scale[0] < guide < scale[-1]:
        p.line(xpos(guide),top+8,xpos(guide),top+33.5,color=GUIDE)
    marker, face, edge = symbol(key)
    for i,(m,wk) in enumerate(zip(MICE,WEEKS)):
        y = top+10.8+4.35*i
        p.text(5.5,y,wk+study_value('style_a_summary_series.l231c24'))
        if row[m]:
            point = p.ax.plot(xpos(row[m]), y, ls="none", marker=marker, ms=study_value('style_a_summary_series.l233c76'), mfc=face, mec=edge, mew=1, zorder=study_value('style_a_summary_series.l233c115'))[0]
            point.set_gid(f"{key}--{m}")
        p.text(value_x,y,formatted(row[m],unit) if row[m] else "—",align="right")
        p.text(174.5,y,sup[i],align="right",color=LABEL)
    med_y = top + 30.8
    p.line(5.5,top+27,174.5,top+27,color=GUIDE)
    p.text(5.5,med_y,study_value('style_a_summary_series.l239c21'),bold=True)
    p.mark(xpos(row["median"]),med_y,"D","white",size=4.6)
    p.text(value_x,med_y,formatted(row["median"],unit),align="right",bold=True)
    p.text(174.5,med_y, (f"{row['n_mice']}" + study_value('style_a_summary_series.l242c24part1')),align="right",color=LABEL)
    y_axis = top+35.7
    p.line(left,y_axis,right,y_axis)
    for tick in scale:
        x = xpos(tick)
        p.line(x,y_axis,x,y_axis+1.3)
        label = num(tick, 3 if unit.startswith(study_value('style_a_summary_series.l248c47')) else (8 if unit == study_value('style_a_summary_series.l248c88') else 1))
        p.text(x,y_axis+3.9,label,align="center",color=LABEL)


def render(out, idx, sheet, rows):
    top = 22.5
    pitch = 48
    height = 28 + pitch * len(rows)
    p = SheetPlate(height)
    p.text(5.5,5.5,sheet.title,bold=True)
    p.text(5.5,12,sheet.context,color=LABEL)
    op = rows[0]["operator"]
    assert all(r["operator"] == op for r in rows)
    p.text(174.5,5.5,op,align="right",color=LABEL)
    for i,row in enumerate(rows):
        panel(p, top+i*pitch, chr(ord("a")+i),row,ticks(rows,row))
    foot = study_value('style_a_summary_series.l264c11')
    p.text(5.5,height-4.3,foot,color=LABEL)
    stem = f"S3-{idx:02d}"
    for ext in ("svg","pdf"):
        metadata = {"Title":sheet.title, "Description": sheet.detail, "Date":None} if ext == "svg" else {"Title":sheet.title, "Subject":sheet.detail, "CreationDate":None}
        p.fig.savefig(out / f"{stem}.{ext}", metadata=metadata)
    plt.close(p.fig)
    definitions = " ".join(f"({chr(97+i)}) {r['measurement_ru']} ({r['marker']}), {r['unit']}." for i,r in enumerate(rows))
    return {"id":stem,"title":sheet.title,"svg":stem+".svg","pdf":stem+".pdf",
            "caption":f"{sheet.detail} {definitions} {op}. {foot}",
            "measures":list(sheet.keys),"sources":list(dict.fromkeys([CSV]+[r["source_table"] for r in rows]))}


def main():
    table = read_table(CSV)
    lookup = {r["endpoint"]:r for r in table}
    plan = sheets()
    selected = Counter(k for sh in plan for k in sh.keys)
    assert len(table) == len(lookup) == len(selected) == study_value('style_a_summary_series.l282c57') and selected == Counter(lookup.keys())
    for r in table:
        verify_row(r)
    OUT.mkdir(parents=True,exist_ok=True)
    with mpl.rc_context({"font.family":"Arial","font.size":8,"svg.fonttype":"none","svg.hashsalt":"compass-measurements","pdf.fonttype":42}):
        manifest = [render(OUT,i,s,[lookup[k] for k in s.keys]) for i,s in enumerate(plan,1)]
    (OUT / "manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print((f'{len(manifest)}' + study_value('style_a_summary_series.l289c10part1') + f'{len(selected)}' + study_value('style_a_summary_series.l289c10part3')))


if __name__ == "__main__":
    main()
