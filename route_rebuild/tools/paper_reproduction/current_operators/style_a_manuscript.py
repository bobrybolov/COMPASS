"""Export the main and named supplemental figures in comparative style A."""
from study_inputs import study_value
import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

import matplotlib as mpl
mpl.use("Agg")
import numpy as np
from matplotlib import pyplot as plt
from matplotlib.collections import Collection
from matplotlib.colors import to_hex, to_rgba
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.text import Text

from style_a_manuscript_core import group_cells, group_profiles

PANEL_NAMES = dict(zip(study_value('current.style_a_manuscript.l23c23'), "abcdefg"))
# Shared guides, signal classes and warning fills have a separate luminance.
PALETTE = {
    **dict.fromkeys("#16363b #182e35 #1c373b #18333a #182f36 #20363b".split(), "#222222"),
    **dict.fromkeys("#46595d #465d65 #485f62 #405862 #41565d #475d64".split(), "#515151"),
    **dict.fromkeys("#d7dfdf #d8e1e1 #d5e0df #d7e1e1 #d6dfe0 #d7e0e0 #e1e7e7".split(), "#dddddd"),
    **dict.fromkeys("#819798 #789090 #8fa4a3 #7f9696 #648185 #7d9293 #839497 #869799 #789396 #71898c #879999".split(), "#828282"),
    **dict.fromkeys("#235e66 #176467 #166768 #11696e #186b70 #1d6f73".split(), "#262626"),
    **dict.fromkeys("#cfa46e #ab682f #a8612e #c79552".split(), "#56797c"),
    "#72ada6":"#a6a6a6", "#546a80":"#777777", "#955021":"#3f696e",
    "#e7eceb":"#e8e8e8", "#e5f1ef":"#eeeeee", "#ebefef":"#eaeaea",
    "#285f67":"#323232", "#ca955d":"#a2a2a2", "#71afac":"#5f8285", "#dfe5e6":"#e2e2e2",
    "#f0f5f4":"#f3f3f3", "#a5b5b7":"#acacac", "#677d80":"#646464", "#cbd8d8":"#d2d2d2",
    "#b6c6c8":"#c3c3c3", "#c8d4d5":"#d0d0d0", "#875d31":"#3f696e",
    "#ecefee":"#eeeeee","#9ca9a8":"#a4a4a4","#f0f4f3":"#f3f3f3","#965424":"#426e71",
    "#96501f":"#3f696e","#f3f5f5":"#f4f4f4","#edf4f3":"#f2f2f2",
    "#edf2f4":"#f0f0f0","#f8ebe2":"#d6e2e1","#faebe5":"#d6e2e1",
    "#336f71":"#444444","#c78b57":"#729294","#d2dbde":"#dddddd","#a7cfca":"#bfbfbf",
    "#253235":"#262626","#6b5486":"#515151",
    "#a24527":"#252525","#156d72":"#626262","#665391":"#3f696e",
    # These four colours identify masks or compartments on actual microscopy.
    # Retain their correspondence to legends already embedded in native crops.
    **{v:v for v in "#49d5d0 #ffb548 #ffab7d #77e6d4 #d7aeff".split()},
}


def shade(value):
    if isinstance(value, str) and value.lower() in {"none", "auto"}:
        return value
    rgba = to_rgba(value)
    original = to_hex(rgba)
    return to_rgba(PALETTE.get(original,original), rgba[-1])


def style(fig):
    original_width = fig.get_figwidth()
    height = fig.get_figheight() / original_width * 180
    fig.set_size_inches(180 / 25.4, height / 25.4)
    for obj in fig.findobj():
        if isinstance(obj, Text):
            text = obj.get_text()
            if not text:
                continue
            size = obj.get_fontsize()
            # Arial fits the tight specimen and threshold annotations at this print width.
            obj.set_family(["Arial", "DejaVu Sans"])
            obj.set_color(shade(obj.get_color()))
            if text in PANEL_NAMES:
                obj.set_text("("+PANEL_NAMES[text]+")")
                obj.set_fontsize(8.3)
                obj.set_fontweight("bold")
            else:
                obj.set_fontsize(10.3 if size >= study_value('current.style_a_manuscript.l75c49') else min(8.6,max(7.2,size)))
                if re.match(study_value('current.style_a_manuscript.l76c28'),text):
                    obj.set_text("("+PANEL_NAMES[text[0]]+") "+text[1:].lstrip())
        elif isinstance(obj, Line2D):
            obj.set_color(shade(obj.get_color()))
            for get, put in [(obj.get_markeredgecolor,obj.set_markeredgecolor),
                             (obj.get_markerfacecolor,obj.set_markerfacecolor)]:
                put(shade(get()))
            if obj.get_marker() not in (None,"","None"," "):
                obj.set_markeredgewidth(max(.85,obj.get_markeredgewidth()))
        elif isinstance(obj, Patch):
            obj.set_facecolor(shade(obj.get_facecolor()))
            obj.set_edgecolor(shade(obj.get_edgecolor()))
        elif isinstance(obj, Collection):
            fc, ec = obj.get_facecolors(),obj.get_edgecolors()
            if len(fc):
                obj.set_facecolors(np.array([shade(v) for v in fc]))
            if len(ec):
                obj.set_edgecolors(np.array([shade(v) for v in ec]))
    return fig


def captured(writer):
    # A few original writers save and close their figure internally. Use only their
    # data-loading and drawing phases, without rewriting the archived pair of files.
    found = []
    with patch.object(Figure,"savefig",lambda self,*args,**kwargs:found.append(self)):
        writer()
    if len({id(fig) for fig in found}) != 1:
        raise RuntimeError("Expected one publication figure from the original renderer")
    return found[0]


def make(number):
    if number == "7":
        from plot_nearest_between_mice import draw, read_verified
        return draw(*read_verified())
    if number in {"S16", "S17"}:
        from plot_four_nearest_neighbors import draw, draw_thinning, load
        return draw(load()) if number == "S16" else draw_thinning()
    if number == "S18":
        from nearest_shared_fields import DATA as nearest, draw
        import pandas as pd
        return draw(pd.read_csv(nearest / "shared_fields.csv", float_precision="round_trip"))
    if number == "1":
        return group_profiles()
    if number == "2":
        return group_cells()
    if number == "3":
        from style_a_dapi_significance import render_dapi
        return render_dapi()
    if number == "6":
        from style_a_th_recall import group_th_recall
        return group_th_recall()
    import four_th_in_neun_figure_20261128 as th_neun
    import four_th_neun_radial_figure as radial
    import plot_four_three_z_20261128 as depth
    import plot_group_accuracy as accuracy
    import plot_group_associations as associations
    import plot_group_donor_density as donors
    import plot_group_fluorescence as brightness
    import plot_group_neun_xy_ablation as ablation
    import plot_group_profile_transfer as transfer
    import plot_group_sampling_design as sampling
    import plot_results_animals as animals
    builders = {
        "4":associations.build_figure, "5":th_neun.figure,
        "S1":lambda: captured(animals.render),
        "S2":lambda:donors.build(donors.values()), "S9":ablation.render, "S10":transfer.render,
        "S11":sampling.draw, "S12":depth.render_neun, "S13":lambda:captured(brightness.render),
        "S14":accuracy.make_figure, "S15":radial.figure,
    }
    result = builders[number]()
    return style(result[0] if isinstance(result,tuple) else result)
