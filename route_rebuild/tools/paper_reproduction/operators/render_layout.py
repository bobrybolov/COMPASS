"""Render the manuscript-linked vector and print plates using the approved layout."""
import argparse
import json
import os
from pathlib import Path
from unittest.mock import patch

import matplotlib as mpl
from matplotlib import pyplot as plt
from matplotlib.text import Text
from matplotlib.backends.backend_pdf import PdfFile

from paper_pdf import write_in_reference_order

from style_a_manuscript import make


def draw(layout, destination, target):
    for record in layout:
        ref = record["id"]
        if target == "figure5" and ref != "5":
            continue
        name = Path(record["filename"])
        if name.name != record["filename"] or name.suffix != ".svg":
            raise ValueError("Invalid layout filename")
        with mpl.rc_context({"font.family": "Arial", "svg.hashsalt": "style-a-" + ref,
                             "svg.fonttype": "none", "pdf.fonttype": 42}):
            fig = make(ref)
            try:
                for label in fig.findobj(match=Text):
                    label.set_family(["Arial", "DejaVu Sans"])
                    label.set_text(label.get_text().replace("\u202f", "\u00a0"))
                for extension, key in (("svg", "Date"), ("pdf", "CreationDate")):
                    base = destination / ("06_figures/style_a" if extension == "svg" else "build/style_a")
                    base.mkdir(exist_ok=True, parents=True)
                    fig.savefig(base / name.with_suffix("." + extension), dpi=250, facecolor="white",
                                metadata={"Title": record["title"], key: None})
            finally:
                plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=["article", "figure5"])
    args = parser.parse_args()
    dataset = Path(os.environ["COMPASS_PAPER_DATASET"])
    current_writer = PdfFile.writeFonts
    with patch.object(PdfFile, "writeFonts", lambda doc: write_in_reference_order(current_writer, doc)):
        draw(json.loads((dataset / "manuscript-layout.json").read_bytes()), Path.cwd(), args.target)
