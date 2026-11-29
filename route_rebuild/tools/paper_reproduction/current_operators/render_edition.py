"""Render both output formats from the calculated tables and the edition's figure metadata."""
import json
import os
from pathlib import Path

import matplotlib as mpl
from matplotlib import pyplot as plt
from matplotlib.text import Text

import nearest_shared_fields as shared
from style_a_manuscript import make


def main():
    root = Path(__file__).resolve().parents[1]
    layout = json.loads((Path(os.environ["COMPASS_PAPER_EDITION"]) / "panel-inputs.json").read_bytes())
    estimates = shared.estimate()
    estimates.to_csv(shared.DATA / "shared_fields.csv", index=False, float_format="%.17g")
    originals = {"7": "COMPASS-mice-distances", "S16": "COMPASS-nearest-neighbors",
                 "S17": "COMPASS-nearest-neighbors", "S18": "COMPASS-nearest-shared-S18"}
    for row in layout["figures"]:
        number = row["id"]
        if number not in layout["changed"]:
            continue
        output = root / "figures" / ("Figure-" + number)
        if number in originals:
            with mpl.rc_context({"svg.fonttype": "none", "svg.hashsalt": originals[number]}):
                fig = shared.draw(estimates) if number == "S18" else make(number)
                fig.savefig(output.with_suffix(".svg"), metadata={"Date": None})
                plt.close(fig)
        with mpl.rc_context({"font.family": "Arial", "svg.hashsalt": "style-a-" + number,
                             "svg.fonttype": "none", "pdf.fonttype": 42}):
            fig = make(number)
            if number not in originals:
                for label in fig.findobj(match=Text):
                    label.set_family(["Arial", "DejaVu Sans"])
                    label.set_text(label.get_text().replace("\u202f", "\u00a0"))
                fig.savefig(output.with_suffix(".svg"), dpi=250, facecolor="white",
                            metadata={"Title": row["title"], "Date": None})
            fig.savefig(output.with_suffix(".pdf"), dpi=250, facecolor="white",
                        metadata={"Title": row["title"], "CreationDate": None})
            plt.close(fig)


if __name__ == "__main__":
    main()
