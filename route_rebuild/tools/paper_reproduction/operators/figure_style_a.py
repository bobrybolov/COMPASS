"""Render the four-control comparative sample at its intended journal size."""
import csv
import json
from hashlib import sha256

import numpy as np
from pathlib import Path

import matplotlib as mpl
mpl.use("Agg")
from matplotlib import pyplot as plt
from matplotlib import patheffects


WIDTH_MM, HEIGHT_MM = 180, 168
TYPE_PT = 8
STROKE_PT = 1
INK = "#222222"
LABEL = "#515151"
AXIS = "#797979"
GUIDE = "#E4E4E4"
C2_INK = "#3F696E"
C2_ON_IMAGE = "#A9CECF"
PROFILE_SYMBOLS = (
    ("o", "white", INK),
    ("o", INK, INK),
    ("s", "white", C2_INK),
    ("x", LABEL, LABEL),
)
STEM = "A_comparative"


def decimal(value):
    return f"{value:.1f}".replace(".", ",")


class Plate:
    """Use mm for positions and points for type and strokes throughout the plate."""

    def __init__(self):
        self.fig = plt.figure(figsize=(WIDTH_MM / 25.4, HEIGHT_MM / 25.4), facecolor="white")
        self.ax = self.fig.add_axes([0, 0, 1, 1])
        self.ax.set(xlim=(0, WIDTH_MM), ylim=(HEIGHT_MM, 0), aspect="equal")
        self.ax.set_axis_off()

    def text(self, x, y, value, *, align="left", bold=False, italic=False, color=INK, rotation=0):
        return self.ax.text(x, y, str(value), ha=align, va="center", color=color,
                            fontsize=TYPE_PT, fontfamily="Arial",
                            fontweight="bold" if bold else "normal",
                            fontstyle="italic" if italic else "normal", rotation=rotation, zorder=5)

    def panel(self, x, y, letter, topic):
        self.text(x, y, f"({letter})", bold=True)
        self.text(x+6.6, y, topic, bold=True)

    def line(self, x1, y1, x2, y2, *, color=AXIS, style="-", width=STROKE_PT):
        self.ax.plot([x1, x2], [y1, y2], color=color, lw=width, ls=style,
                     solid_capstyle="butt", dash_capstyle="butt", zorder=1)

    def mark(self, x, y, shape, face, size=4.1, *, edge=INK):
        self.ax.plot(x, y, marker=shape, linestyle="none", markersize=size,
                     markeredgewidth=STROKE_PT, markeredgecolor=edge, markerfacecolor=face, zorder=4)

    def scale(self, x0, x1, y, values):
        self.line(x0, y, x1, y)
        for value in values:
            x = x0 + (x1-x0)*(value-values[0])/(values[-1]-values[0])
            self.line(x, y, x, y+1.4)
            self.text(x, y+3.9, value, align="center", color=LABEL)
