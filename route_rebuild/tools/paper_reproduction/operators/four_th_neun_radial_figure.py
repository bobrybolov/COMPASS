"""Plot the measured distribution of native TH within NeuN soma contours."""
from study_inputs import study_value

import hashlib
import json
import math
from collections import defaultdict
from statistics import mean

import numpy as np
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

from plot_four_three_z_20261128 import (
    DATA, HIGHLIGHT, INK, MUTED, REF, RULE, TEAL, WEEKS, fmt,
    label, line, marker, new_page, records, save, scale,
)

FOLDER = "four_th_neun_radial"
STEM = "F02_group_th_neun_radial"
GROUPS = (("qualified", study_value('four_th_neun_radial_figure.l20c24'), "o", TEAL),
          ("reference", study_value('four_th_neun_radial_figure.l21c24'), "D", "#955021"))
PARTS = (("fraction_both_above_bg", study_value('four_th_neun_radial_figure.l22c36'), "#336F71"),
         ("fraction_center_only", study_value('four_th_neun_radial_figure.l23c34'), "#A7CFCA"),
         ("fraction_rim_only", study_value('four_th_neun_radial_figure.l24c31'), "#C78B57"),
         ("fraction_neither_above_bg", study_value('four_th_neun_radial_figure.l25c39'), "#D2DBDE"))


def probability(row, key):
    value = row[key]
    if value.strip().lower() in ("", "nan", "na"):
        return None
    value = float(value)
    if not math.isfinite(value) or not 0 <= value <= 1:
        raise ValueError(f"Invalid probability for {row['animal']}: {key}")
    return value


def verify_assignments(matched):
    """Rebuild each four-part distribution and gradient direction from source somata."""
    groups = defaultdict(lambda: {"qualified": [], "reference": []})
    for r in records(FOLDER, "object.csv"):
        z = int(r["acquired_z"])
        if float(r["rim_width_um"]) != 1 or z < 3 or r["state"] not in ("qualified", "zero"):
            continue
        if not r["core_net_mean"] or not r["rim_net_mean"]:
            continue
        core, rim = float(r["core_net_mean"]), float(r["rim_net_mean"])
        signals = ((core > rim) + .5*(core == rim),
                   int(core > 0 and rim > 0), int(core > 0 and rim <= 0),
                   int(core <= 0 and rim > 0), int(core <= 0 and rim <= 0))
        key = (int(r["week"]), r["czi"], r["field"], z)
        group = "qualified" if r["state"] == "qualified" else "reference"
        groups[key][group].append(signals)

    field_values = defaultdict(list)
    counts = defaultdict(int)
    for (w, czi, fld, _), pair in groups.items():
        if pair["qualified"] and pair["reference"]:
            for group, vectors in pair.items():
                counts[w, group] += len(vectors)
                field_values[w, group, czi, fld].append(tuple(map(mean, zip(*vectors))))
    source_values = defaultdict(list)
    for (w, group, czi, _), vectors in field_values.items():
        source_values[w, group, czi].append(tuple(map(mean, zip(*vectors))))
    animals = defaultdict(list)
    for (w, group, _), vectors in source_values.items():
        animals[w, group].append(tuple(map(mean, zip(*vectors))))
    for (w, group), vectors in animals.items():
        keys = ["p_core_gt_rim"] + [name for name, _, _ in PARTS]
        actual = tuple(map(mean, zip(*vectors)))
        if len(vectors) != int(matched[w]["czi"]) or counts[w, group] != int(matched[w]["n_"+group]):
            raise ValueError(f"Object-level coverage changed in mouse {w}, {group}")
        for name, observed in zip(keys, actual):
            if not math.isclose(observed, probability(matched[w], name+"_"+group), abs_tol=1e-10):
                raise ValueError(f"Object-level estimate differs in mouse {w}, {group}, {name}")


def rows():
    data = [r for r in records(FOLDER) if r["scope"] == "ge3" and r["comparator"] == "zero"]
    selected = {int(r["week"]): r for r in data}
    if len(data) != study_value('four_th_neun_radial_figure.l81c20') or set(selected) != set(WEEKS):
        raise ValueError("Expected four different mice in the primary analysis")
    for r in data:
        assert 0 < int(r["czi"]) <= int(r["fields"]) <= int(r["strata"])
        for group, _, _, _ in GROUPS:
            parts = [probability(r, f"{part}_{group}") for part, _, _ in PARTS]
            if not math.isclose(sum(parts), 1, abs_tol=1e-9):
                raise ValueError(f"Nonexhaustive background states for {r['week']}, {group}")
            assert int(r["strata"]) <= int(r[f"n_{group}"]) <= int(r[f"eligible_{group}"])
            if not math.isclose(parts[0]+parts[1], probability(r, "fraction_core_above_bg_"+group), abs_tol=1e-9):
                raise ValueError("Center marginal does not match the plotted categories")
            if not math.isclose(parts[0]+parts[2], probability(r, "fraction_rim_above_bg_"+group), abs_tol=1e-9):
                raise ValueError("Rim marginal does not match the plotted categories")
    verify_assignments(selected)
    return selected


def header(ax, y, letter, title):
    label(ax, 12, y, letter, 10.8, bold=True, color=HIGHLIGHT)
    label(ax, 29, y, title, 10.5, bold=True)


def estimate_text(x):
    return "—" if x is None else fmt(100*x)


def radial_direction(ax, matched, y0):
    header(ax, y0, study_value('four_th_neun_radial_figure.l108c19'), study_value('four_th_neun_radial_figure.l108c25'))
    marker(ax, 16, y0+17, "o", TEAL, TEAL, 5.3)
    label(ax, 24, y0+17, study_value('four_th_neun_radial_figure.l110c25'), 8.2)
    marker(ax, 139, y0+17, "D", "white", GROUPS[1][3], 4.8)
    label(ax, 149, y0+17, study_value('four_th_neun_radial_figure.l112c26'), 8.2)
    line(ax, 300, 318, y0+17, y0+17, REF, 1.15)
    label(ax, 325, y0+17, study_value('four_th_neun_radial_figure.l114c26'), 8.1)
    x0, x1 = 68, 271
    label(ax, 12, y0+44, study_value('four_th_neun_radial_figure.l116c25'), 8.25, bold=True)
    for tick in (0, 25, 50, 75, 100):
        x = scale(tick, 0, 100, x0, x1)
        label(ax, x, y0+44, f"{tick}%", 7.3, ha="center", color=MUTED)
        line(ax, x, x, y0+53, y0+145, REF if tick == study_value('four_th_neun_radial_figure.l120c53') else RULE,
             .9 if tick == study_value('four_th_neun_radial_figure.l121c27') else .5, (0, (3, 2)) if tick == study_value('four_th_neun_radial_figure.l121c62') else "-")
    for x, ink, captions in ((322, TEAL, (study_value('four_th_neun_radial_figure.l122c42'), "%")), (382, GROUPS[1][3], (study_value('four_th_neun_radial_figure.l122c88'), "%")),
                             (444, INK, (study_value('four_th_neun_radial_figure.l123c41'), study_value('four_th_neun_radial_figure.l123c55'))), (486, INK, ("CZI", ""))):
        label(ax, x, y0+38, captions[0], 7.7, color=ink, bold=True, ha="center")
        label(ax, x, y0+48, captions[1], 7.7, color=ink, bold=True, ha="center")
    for i, week in enumerate(WEEKS):
        row, y = matched[week], y0+62+25*i
        label(ax, 12, y, (f'{week}' + study_value('four_th_neun_radial_figure.l128c25part1')), 8.7)
        for offset, (group, _, shape, color), column in zip((-3, 4), GROUPS, (322, 382)):
            key = "p_core_gt_rim_"+group
            value = probability(row, key)
            lower, upper = (probability(row, key+s) for s in ("_loo_min", "_loo_max"))
            if lower is not None and upper is not None:
                lo, hi = (scale(v, 0, 1, x0, x1) for v in (lower, upper))
                line(ax, lo, hi, y+offset, y+offset, color, 1.35)
                for at in (lo, hi):
                    line(ax, at, at, y+offset-2.2, y+offset+2.2, color, .8)
            if value is not None:
                marker(ax, scale(value, 0, 1, x0, x1), y+offset, shape,
                       color if group == "qualified" else "white", color, 5.1)
            label(ax, column, y, estimate_text(value), 8.8, bold=group == "qualified",
                  color=color, ha="center")
        label(ax, 444, y, row["fields"], 8.5, ha="center")
        label(ax, 486, y, row["czi"], 8.5, ha="center")
    label(ax, 12, y0+159, study_value('four_th_neun_radial_figure.l145c26'), 7.5, color=MUTED)


def background_states(ax, matched, y0):
    header(ax, y0, study_value('four_th_neun_radial_figure.l149c19'), study_value('four_th_neun_radial_figure.l149c25'))
    label(ax, 12, y0+17, study_value('four_th_neun_radial_figure.l150c25'), 8.0)
    x0, x1 = 102, 243
    label(ax, 12, y0+41, study_value('four_th_neun_radial_figure.l152c25'), 8.1, bold=True)
    label(ax, 70, y0+41, study_value('four_th_neun_radial_figure.l153c25'), 8.1, bold=True, ha="center")
    for x, (_, name, color) in zip((270, 317, 365, 421), PARTS):
        if name in (study_value('four_th_neun_radial_figure.l155c20'), study_value('four_th_neun_radial_figure.l155c34')):
            label(ax, x, y0+34, study_value('four_th_neun_radial_figure.l156c32'), 7.3, ha="center")
            label(ax, x, y0+44, name.lower(), 8.0, bold=True, ha="center")
        else:
            label(ax, x, y0+41, name, 8.1, bold=True, ha="center")
        ax.add_patch(Rectangle((x-8, y0+51), 16, 2.2, fc=color, lw=0))
    label(ax, 480, y0+41, "N", 8.1, bold=True, ha="center")
    for i, week in enumerate(WEEKS):
        row = matched[week]
        y = y0+66+35*i
        label(ax, 12, y+5, (f'{week}' + study_value('four_th_neun_radial_figure.l165c27part1')), 8.4)
        for j, (group, _, shape, gcolor) in enumerate(GROUPS):
            level = y+j*12
            marker(ax, 70, level, shape, gcolor if j == 0 else "white", gcolor, 4.6)
            left = x0
            for k, (part, _, color) in enumerate(PARTS):
                value = probability(row, part+"_"+group)
                width = value*(x1-x0)
                if width > 0:
                    ax.add_patch(Rectangle((left, level-3.6), width, 7.2, fc=color, ec="none"))
                left += width
                label(ax, (study_value('four_th_neun_radial_figure.l176c27'), study_value('four_th_neun_radial_figure.l176c32'), study_value('four_th_neun_radial_figure.l176c37'), study_value('four_th_neun_radial_figure.l176c42'))[k], level, fmt(100*value), 7.9, ha="center")
            label(ax, 480, level, row["n_"+group], 8.2, ha="center")
        if i < len(WEEKS)-1:
            line(ax, 12, 498, y+23.5, y+23.5, width=.45)
    line(ax, 12, 498, y0+196, y0+196)
    label(ax, 12, y0+209, study_value('four_th_neun_radial_figure.l181c26'), 7.55, color=MUTED)
    label(ax, 12, y0+221, study_value('four_th_neun_radial_figure.l182c26'), 7.55, color=MUTED)


def example_panel(ax, info):
    """Place native paired crops from one field on a shared display scale."""
    header(ax, 49, study_value('four_th_neun_radial_figure.l187c19'), study_value('four_th_neun_radial_figure.l187c25'))
    for group, x, caption in (("qualified", 12, study_value('four_th_neun_radial_figure.l188c48')), ("zero", 150, study_value('four_th_neun_radial_figure.l188c91'))):
        label(ax, x+59, 66, caption, 8.4, bold=True, ha="center")
        entry = info["images"][group]
        source = DATA / FOLDER / entry["file"]
        if hashlib.sha256(source.read_bytes()).hexdigest() != entry["sha256"]:
            raise ValueError(f"Example image differs from the recorded crop: {group}")
        rgb = plt.imread(source)
        if rgb.shape[0] != rgb.shape[1]:
            raise ValueError("Square registered image crops expected")
        ax.imshow(rgb, extent=(x, x+118, 193, 75), origin="upper",
                  interpolation="none", aspect="auto", zorder=0)
        # Physical crop width is independent of the raster export size.
        bar = 5 * 118 / float(info["crop_width_um"])
        ax.add_patch(Rectangle((x+5, 176), bar+8, 15, facecolor="black", alpha=.75, lw=0))
        line(ax, x+9, x+9+bar, 187, 187, "white", 1.7)
        label(ax, x+9+bar/2, 180.5, study_value('four_th_neun_radial_figure.l203c36'), 6.5, ha="center", color="white")
    ix = 287
    label(ax, ix, 72, (study_value('four_th_neun_radial_figure.l205c22part0') + f"{info['week']}" + study_value('four_th_neun_radial_figure.l205c22part2') + f"{info['acquired_z']}" + ' Z'), 8.3, bold=True)
    label(ax, ix, 88, study_value('four_th_neun_radial_figure.l206c22'), 8.05)
    gradient = np.repeat(np.linspace(0, 1, study_value('four_th_neun_radial_figure.l207c43'))[None, :], 2, axis=0)
    ax.imshow(gradient, extent=(ix, ix+166, 102, 94), origin="upper", cmap="gray", vmin=0, vmax=1,
              aspect="auto", interpolation="nearest", zorder=0)
    ax.add_patch(Rectangle((ix, 94), 166, 8, fc="none", ec=REF, lw=.4, zorder=2))
    for x, key, side in ((ix, "display_min_adu", "left"), (ix+166, "display_max_adu", "right")):
        limit = f"{info[key]:,.0f}".replace(",", " ")
        label(ax, x, 109.5, limit, 7.65, color=MUTED, ha=side)
    for y, color, style, word in ((128, "#49d5d0", "-", study_value('four_th_neun_radial_figure.l214c56')),
                                  (143, "#ffb548", (0, (3, 2)), study_value('four_th_neun_radial_figure.l215c64'))):
        ax.add_patch(Rectangle((ix, y-4), 24, 8, fc="#253235", lw=0))
        line(ax, ix+3, ix+21, y, y, color, 1.25, style)
        label(ax, ix+31, y, word, 8.1)
    label(ax, ix, 160, study_value('four_th_neun_radial_figure.l219c23'), 8.0)
    label(ax, ix, 173, study_value('four_th_neun_radial_figure.l220c23'), 8.0)
    label(ax, ix, 186, study_value('four_th_neun_radial_figure.l221c23'), 8.0)



def figure():
    matched = rows()
    example_path = DATA / FOLDER / "example.json"
    info = json.loads(example_path.read_text())
    fig, ax = new_page(640, STEM)
    plt.rcParams["image.composite_image"] = False
    title = study_value('four_th_neun_radial_figure.l231c12')
    label(ax, 12, 15, title, 14.2, bold=True)
    label(ax, 12, 32, study_value('four_th_neun_radial_figure.l233c22'), 8.1, color=MUTED)
    example_panel(ax, info)
    line(ax, 12, 498, 208, 208)
    radial_direction(ax, matched, 223)
    line(ax, 12, 498, 393, 393)
    background_states(ax, matched, 407)
    return fig, title


if __name__ == "__main__":
    save(figure, STEM)
