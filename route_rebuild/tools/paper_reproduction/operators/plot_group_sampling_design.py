"""Plot within-mouse field-allocation sensitivity from the four-mouse sampling analysis."""
from study_inputs import study_value
import hashlib
import json
import math

import numpy as np

from matplotlib.patches import Rectangle

from plot_four_three_z_20261128 import (
    DATA, HIGHLIGHT, INK, MUTED, TEAL, WEEKS, label, line, marker,
    new_page, records, save, scale,
)

STEM = "F03_group_sampling_design"
DIRECTORY = "four_sampling_design"
DESIGNS = ("concentrated", "dispersed")
BUDGETS = (12, 24, 48)
PRIMARY = 24
ENDPOINTS = ("density_TH", "density_NeuN", "density_DAPI",
             "NeuN_C0", "NeuN_C1", "NeuN_C2", "DAPI_C0", "DAPI_C1", "DAPI_C2")
FOCUS = ("density_TH", "density_DAPI", "NeuN_C0")
OCHRE = "#965424"
SYMBOLS = ("o", "s", "^", "D")


def design_rows(filename, keys, *, quota="randomized", scope="all"):
    result = {}
    for row in records(DIRECTORY, filename):
        if row["scope"] != scope or row["quota"] != quota or row["design"] not in DESIGNS:
            continue
        key = (int(row["week"]), int(row["budget"]), row["design"]) + tuple(row[k] for k in keys)
        if key in result:
            raise ValueError(f"Duplicate sampling summary in {filename}: {key}")
        result[key] = row
    return result


def inputs():
    directory = DATA / DIRECTORY
    meta = json.loads((directory / "receipt.json").read_text())
    files = ("coverage.csv", "endpoints.csv", "convergence.csv", "primary_draw_totals.npz")
    for name in files:
        if hashlib.sha256((directory/name).read_bytes()).hexdigest() != meta["outputs"][name]:
            raise ValueError(f"Unverified sampling table: {name}")
    coverage = design_rows("coverage.csv", ())
    endpoints = design_rows("endpoints.csv", ("endpoint",))
    expected = {(week, budget, design) for week in WEEKS for budget in BUDGETS for design in DESIGNS}
    if set(coverage) != expected:
        raise ValueError("Incomplete primary sampling coverage")
    for key in expected:
        cr = coverage[key]
        if not (0 < float(cr["min_czi"]) <= float(cr["median_czi"]) <= float(cr["max_czi"]) <= key[1]):
            raise ValueError(f"Impossible source-file coverage: {key}")
        for endpoint in ENDPOINTS:
            r = endpoints[key+(endpoint,)]
            if int(r["n_valid"]) + int(r["n_missing"]) != int(r["n_draws"]):
                raise ValueError(f"Invalid replicate count: {key}, {endpoint}")
            if int(r["n_valid"]) and not 0 <= float(r["median_abs"]) <= float(r["p90_abs"]):
                raise ValueError(f"Invalid error quantiles: {key}, {endpoint}")
            other = endpoints[(key[0],key[1],DESIGNS[1],endpoint)]
            if r["reference"] != other["reference"]:
                raise ValueError("The two allocations use different full-mouse references")
    with np.load(directory / "primary_draw_totals.npz", allow_pickle=False) as draws:
        if tuple(draws["designs"]) != DESIGNS:
            raise ValueError("Unexpected order of sampling designs")
        columns = list(draws["columns"])
        for week in WEEKS:
            counts = draws[f"week{week}_czi_counts"]
            totals = draws[f"week{week}_totals"]
            if np.any(counts.sum(axis=2) != PRIMARY):
                raise ValueError("Archived draw has a different field budget")
            for i,design in enumerate(DESIGNS):
                n_czi = np.count_nonzero(counts[i], axis=1)
                if np.median(n_czi) != float(coverage[week,PRIMARY,design]["median_czi"]):
                    raise ValueError("Archived draw does not reproduce median CZI count")
                densities = [1e9*totals[i,:,columns.index(f"n_{ch}")]/totals[i,:,columns.index(f"vol_{ch}_um3")]
                             for ch in ("TH","DAPI")]
                den = totals[i,:,columns.index("NeuN_eligible")]
                c0 = 100*totals[i,den>0,columns.index("NeuN_C0")]/den[den>0]
                for name, observed in zip(FOCUS,(*densities,c0)):
                    row = endpoints[week,PRIMARY,design,name]
                    ref = float(row["reference"])
                    absolute = np.abs(observed-ref)
                    if name.startswith("density_"):
                        absolute *= 100/ref
                    if len(absolute) != int(row["n_valid"]) or not math.isclose(
                        np.quantile(absolute,.9), float(row["p90_abs"]), abs_tol=1e-10):
                        raise ValueError("Archived draws do not reproduce plotted P90")
    return coverage, endpoints


def ru(x, places=1):
    return f"{x:.{places}f}".replace(".", ",")


def axis_max(value):
    if value <= 0:
        return 1
    exponent = 10**math.floor(math.log10(value))
    for f in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if value <= f*exponent:
            return f*exponent


def unstratified_panel(ax, y, coverage, endpoints):
    label(ax,11,y,study_value('plot_group_sampling_design.l107c18'),10.2,bold=True,color=HIGHLIGHT)
    label(ax,27,y,study_value('plot_group_sampling_design.l108c18'),10.1,bold=True)
    label(ax,11,y+16,study_value('plot_group_sampling_design.l109c21'),7.95,color=MUTED)
    for x,name in ((104,study_value('plot_group_sampling_design.l110c24')),(246,study_value('plot_group_sampling_design.l110c47')),(408,study_value('plot_group_sampling_design.l110c84'))):
        label(ax,x,y+33,name,8.05,bold=True,ha="center")
    for i,w in enumerate(WEEKS):
        yy=y+48+14*i
        marker(ax,14,yy,SYMBOLS[i],"white" if i%2==0 else INK,INK)
        label(ax,22,yy,(f'{w}' + study_value('plot_group_sampling_design.l115c23part1')),7.8)
        files=[float(coverage[w,PRIMARY,d]["median_czi"]) for d in DESIGNS]
        places = 0 if all(v.is_integer() for v in files) else 1
        label(ax,104,yy," / ".join(ru(v,places) for v in files),8.3,ha="center")
        for x,e in ((246,"density_TH"),(408,"NeuN_C0")):
            vals=[float(endpoints[w,PRIMARY,d,e]["p90_abs"]) for d in DESIGNS]
            label(ax,x,yy," / ".join(ru(v) for v in vals),8.3,ha="center")


def draw():
    coverage, endpoints = inputs()
    halves = design_rows("convergence.csv", ("endpoint",))
    fig, ax = new_page(604, STEM)
    title = study_value('plot_group_sampling_design.l128c12')
    label(ax, 11, 15, title, 14, bold=True)
    label(ax, 11, 33, study_value('plot_group_sampling_design.l130c22'),
          8.2, color=MUTED)
    marker(ax, 14, 51, "o", "white", OCHRE)
    label(ax, 22, 51, study_value('plot_group_sampling_design.l133c22'), 8.05)
    marker(ax, 181, 51, "s", TEAL, TEAL)
    label(ax, 189, 51, study_value('plot_group_sampling_design.l135c23'), 8.05)
    line(ax, 11, 499, 63, 63)
    label(ax, 11, 77, study_value('plot_group_sampling_design.l137c22'), 10.2, bold=True, color=HIGHLIGHT)
    label(ax, 27, 77, (study_value('plot_group_sampling_design.l138c22part0') + f'{PRIMARY}' + study_value('plot_group_sampling_design.l138c22part2')), 10.2, bold=True)
    label(ax, 11, 117, study_value('plot_group_sampling_design.l139c23'), 7.8, color=MUTED, bold=True)
    panels = (
        (study_value('plot_group_sampling_design.l141c9'), study_value('plot_group_sampling_design.l141c27'), None),
        (study_value('plot_group_sampling_design.l142c9'), study_value('plot_group_sampling_design.l142c41'), "density_TH"),
        (study_value('plot_group_sampling_design.l143c9'), study_value('plot_group_sampling_design.l143c45'), "density_DAPI"),
        (study_value('plot_group_sampling_design.l144c9'), study_value('plot_group_sampling_design.l144c29'), "NeuN_C0"),
    )
    for i, week in enumerate(WEEKS):
        y = 146+25*i
        marker(ax,14,y,SYMBOLS[i],"white" if i%2==0 else INK,INK)
        label(ax,22,y,(f'{week}' + study_value('plot_group_sampling_design.l149c22part1')),7.9,bold=True)
    for j,(name,units,endpoint) in enumerate(panels):
        lo,hi=65+j*113,155+j*113
        values = []
        for week in WEEKS:
            if endpoint:
                vals = [float(endpoints[week,PRIMARY,d,endpoint]["p90_abs"]) for d in DESIGNS]
            else:
                vals = [float(coverage[week,PRIMARY,d]["median_czi"]) for d in DESIGNS]
            values.append(vals)
        limit=axis_max(max(max(v) for v in values))
        label(ax,(lo+hi)/2,100,name,8.1,ha="center",bold=True)
        label(ax,(lo+hi)/2,113,units,7.35,ha="center",color=MUTED)
        for tick in (0,limit/2,limit):
            x=scale(tick,0,limit,lo,hi)
            label(ax,x,127,ru(tick,0 if tick%1 == 0 else 1),7,ha="center",color=MUTED)
            line(ax,x,x,133,220,width=.4)
        for i,(week,vals) in enumerate(zip(WEEKS,values)):
            mid=143+25*i
            xs=[scale(v,0,limit,lo,hi) for v in vals]
            line(ax,xs[0],xs[1],mid-2,mid+2,color="#879999",width=.8)
            marker(ax,xs[0],mid-2,"o","white",OCHRE,4.5)
            marker(ax,xs[1],mid+2,"s",TEAL,TEAL,4.2)
            digits = 2 if endpoint == "NeuN_C0" else 1 if endpoint or any(x%1 for x in vals) else 0
            label(ax,(lo+hi)/2,mid+11,"  /  ".join(ru(v,digits) for v in vals),
                  7.6,ha="center")
    line(ax,11,499,234,234)
    label(ax,11,248,study_value('plot_group_sampling_design.l176c20'),10.2,bold=True,color=HIGHLIGHT)
    label(ax,27,248,study_value('plot_group_sampling_design.l177c20'),10.1,bold=True)
    label(ax,11,264,study_value('plot_group_sampling_design.l178c20'),
          7.9,color=MUTED)
    label(ax,11,294,study_value('plot_group_sampling_design.l180c20'),7.8,bold=True,color=MUTED)
    x0,step=80,49
    for group,name in enumerate((study_value('plot_group_sampling_design.l182c33'), study_value('plot_group_sampling_design.l182c62'), study_value('plot_group_sampling_design.l182c100'))):
        cx=x0+step*(group*3+1)
        label(ax,cx,281,name,8.0,bold=True,ha="center")
        line(ax,cx-step-14,cx+step+14,288,288)
    for j,endpoint in enumerate(ENDPOINTS):
        label(ax,x0+step*j,299,endpoint.split("_")[-1],7.6,bold=True,ha="center",color=MUTED)
    for i,budget in enumerate(BUDGETS):
        y=315+19*i
        label(ax,12,y,str(budget),8.8,bold=budget==PRIMARY)
        for j,endpoint in enumerate(ENDPOINTS):
            eligible=0; improved=0; unstable=False
            for week in WEEKS:
                pair=[endpoints[week,budget,d,endpoint] for d in DESIGNS]
                if all(int(r["n_valid"]) for r in pair):
                    eligible+=1
                    a,b=(float(r["p90_abs"]) for r in pair)
                    def direction(a,b):
                        return 0 if math.isclose(a,b,rel_tol=0.,abs_tol=1e-8) else (1 if a>b else -1)
                    improved += int(direction(a,b)>0)
                    by_half = []
                    for col in ("p90_first","p90_second"):
                        by_half.append(direction(*(float(halves[week,budget,d,endpoint][col]) for d in DESIGNS)))
                    unstable |= len(set(by_half)) > 1
            x=x0+step*j
            face=("#E5F1EF" if improved==eligible and eligible else "#F0F4F3" if improved else "#F6F6F5")
            ax.add_patch(Rectangle((x-17,y-6.7),34,13.4,facecolor=face,edgecolor="none",zorder=0))
            label(ax,x,y,(f"{improved}/{eligible}" + ("*" if unstable else "")) if eligible else study_value('plot_group_sampling_design.l208c97'),8.4,ha="center",
                  bold=improved==eligible and eligible>0)
    line(ax,11,499,367,367)
    label(ax,11,378,study_value('plot_group_sampling_design.l211c20'),
          7.35,color=MUTED)
    unstratified_panel(ax,402,design_rows("coverage.csv",(),quota="none",scope="unrestricted"),
                      design_rows("endpoints.csv",("endpoint",),quota="none",scope="unrestricted"))
    line(ax,11,499,509,509)
    label(ax,11,524,study_value('plot_group_sampling_design.l216c20'),7.7)
    label(ax,11,537,study_value('plot_group_sampling_design.l217c20'),
          7.45)
    label(ax,11,550,study_value('plot_group_sampling_design.l219c20'),
          7.55)
    draws={int(endpoints[w,PRIMARY,d,e]["n_draws"]) for w in WEEKS for d in DESIGNS for e in FOCUS}
    valid=[int(endpoints[w,PRIMARY,d,"NeuN_C0"]["n_valid"]) for w in WEEKS for d in DESIGNS]
    if len(draws)!=1:
        raise ValueError("Main comparison has unequal simulation budgets")
    num=draws.pop()
    if min(valid)==num:
        availability=(study_value('plot_group_sampling_design.l227c21part0') + f'{num:,}' + study_value('plot_group_sampling_design.l227c21part2')).replace(","," ")
    else:
        availability=(study_value('plot_group_sampling_design.l229c21part0') + f'{min(valid)}' + '–' + f'{max(valid)}' + study_value('plot_group_sampling_design.l229c21part4') + f'{num}' + study_value('plot_group_sampling_design.l229c21part6'))
    label(ax,11,563,availability,7.55,color=MUTED)
    label(ax,11,580,study_value('plot_group_sampling_design.l231c20'),
          7.55,color=MUTED)
    return fig, title


if __name__ == "__main__":
    save(draw, STEM)
