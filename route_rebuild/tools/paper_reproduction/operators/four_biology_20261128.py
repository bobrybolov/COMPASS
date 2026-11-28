"Study-dependent module description is in the Dataset."
from study_inputs import study_value

import argparse
import csv
import gzip
import hashlib
import json
from math import isclose
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "07_tables/data"
OUTPUT = INPUT / "four_biology_20261128"
RETURNED = Path(
    study_value('four_biology_20261128.l21c4')
)
WEEKS = {study_value('four_biology_20261128.l23c9'): 1, study_value('four_biology_20261128.l23c22'): 4, study_value('four_biology_20261128.l23c35'): 6, study_value('four_biology_20261128.l23c50'): 8}
N_FIELDS = dict(zip(WEEKS, (191, 155, 198, 170)))
COLORS = ["#784783", "#0d6374", "#b95023", "#516e35"]


def read_table(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_csv(name, rows):
    with (OUTPUT / name).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def source_table(root, branch):
    path = root / "association-fields" / branch / study_value('four_biology_20261128.l41c50')
    receipt = json.loads((path / "receipt.json").read_bytes())
    csv_file = path / "animals.csv"
    digest = hashlib.sha256(csv_file.read_bytes()).hexdigest()
    assert receipt["fields"] == len(receipt["masks_and_measurements"]) == study_value('four_biology_20261128.l45c74')
    assert receipt["branch"] == branch and receipt["sha256"] == digest
    if branch == "LOCAL":
        project_copy = INPUT / study_value('four_biology_20261128.l48c31')
        assert hashlib.sha256(project_copy.read_bytes()).hexdigest() == digest
    return read_table(csv_file)


def record(
    animal, branch, zone, stage, measure, state, anchor, numerator, denominator, volume
):
    assert 0 <= numerator <= denominator
    return dict(
        animal=animal,
        week=WEEKS[animal],
        branch=branch,
        fields=N_FIELDS[animal],
        zone=zone,
        stage=stage,
        anchor=anchor,
        measure=measure,
        state=state,
        n=numerator,
        n_anchor=denominator,
        volume_mm3=volume,
        fraction=numerator / denominator,
        density_mm3=numerator / volume,
    )


def spatial(rows, branch):
    data = {
        (r["animal"], r["zone"], r["stage"], r["measure"], r["state"]): r for r in rows
    }
    assert len(data) == len(rows)
    out = []
    for animal in WEEKS:
        for zone in ("inner", "whole", "edge"):
            for stage in (
                "strict_anchors_all_partners",
                "all_anchors_all_partners",
                "strict_anchors_qc_partners",
            ):
                base = (animal, zone, stage)
                groups = {}
                for (a, z, s, measure, state), r in data.items():
                    if (a, z, s) != base:
                        continue
                    n, denom, v = (
                        int(r["n"]),
                        int(r["n_anchor"]),
                        float(r["volume_um3"]) / 1e9,
                    )
                    assert int(r["fields"]) == N_FIELDS[a]
                    assert isclose(n / v, float(r["density_mm3"])) and isclose(
                        n / denom, float(r["fraction"])
                    )
                    anchor = measure.split("_")[0]
                    groups.setdefault(measure, []).append(n)
                    out.append(
                        record(a, branch, z, s, measure, state, anchor, n, denom, v)
                    )
                assert len(groups) == study_value('four_biology_20261128.l107c38')
                for m, values in groups.items():
                    den = next(
                        int(r["n_anchor"])
                        for k, r in data.items()
                        if k[:study_value('four_biology_20261128.l112c30')] == (*base, m)
                    )
                    assert sum(values) == den
                ref = data[(*base, "DAPI_both", "zero_both")]
                den = int(ref["n_anchor"])
                v = float(ref["volume_um3"]) / 1e9

                def n(m, s):
                    row = data[(*base, m, s)]
                    assert den == int(row["n_anchor"])
                    return int(row["n"])

                zero_th = n("DAPI_to_TH", "zero")
                zero_neun = n("DAPI_to_NeuN", "zero")
                zero_both = n("DAPI_both", "zero_both")
                double_accept = n("DAPI_both", "qualified_both")
                # The two nonzero contacts can lie in distinct voxels of one nucleus.
                any_th_neun = den - zero_th - zero_neun + zero_both
                partition = {
                    "zero_both": zero_both,
                    "only_TH_touched": zero_neun - zero_both,
                    "only_NeuN_touched": zero_th - zero_both,
                    "both_touched": any_th_neun,
                }
                assert sum(partition.values()) == den and any_th_neun >= double_accept
                for state, count in partition.items():
                    out.append(
                        record(
                            animal,
                            branch,
                            zone,
                            stage,
                            "DAPI_nonzero_contacts",
                            state,
                            "DAPI",
                            count,
                            den,
                            v,
                        )
                    )
                assert (
                    n("DAPI_to_TH", "qualified")
                    == n("DAPI_both", "qualified_only_TH") + double_accept
                )
                assert (
                    n("DAPI_to_NeuN", "qualified")
                    == n("DAPI_both", "qualified_only_NeuN") + double_accept
                )
                for target in ("TH", "NeuN"):
                    count = den - n("DAPI_to_" + target, "qualified")
                    out.append(
                        record(
                            animal,
                            branch,
                            zone,
                            stage,
                            "DAPI_to_" + target,
                            "no_accepted_partner",
                            "DAPI",
                            count,
                            den,
                            v,
                        )
                    )
                count = zero_both + n("DAPI_both", "neither_qualified_but_overlap")
                out.append(
                    record(
                        animal,
                        branch,
                        zone,
                        stage,
                        "DAPI_both",
                        "neither_accepted",
                        "DAPI",
                        count,
                        den,
                        v,
                    )
                )
    return out


def channel_summaries(branch):
    domain_dir = INPUT / f"four_domains_{branch}_714"
    domain_path = domain_dir / "animal-domains.csv"
    receipt = json.loads((domain_dir / "receipt.json").read_bytes())
    assert (
        receipt["fields"] == study_value('four_biology_20261128.l199c29')
        and receipt["files"][domain_path.name]
        == hashlib.sha256(domain_path.read_bytes()).hexdigest()
    )
    result = []
    for row in read_table(domain_path):
        if (
            row["min_z"] != "3"
            or row["qc"] not in ("ALL_IDS", "UNION_4")
            or row["state"] != "OBSERVED"
        ):
            continue
        donor_qc = row["qc"] if row["domain"] == "DONOR_MASK" else "ALL_IDS"
        if row["donor_qc"] != donor_qc:
            continue
        n, v = int(row["N"]), float(row["V_um3"]) / 1e9
        assert int(row["fields_observed"]) == N_FIELDS[row["animal"]] and isclose(
            n / v, float(row["density_mm3"])
        )
        result.append(
            dict(
                branch=branch,
                animal=row["animal"],
                week=row["week"],
                marker=row["channel"],
                domain=row["domain"],
                donor=row["donor"],
                zone=row["zone"],
                qc=row["qc"],
                donor_qc=donor_qc,
                fields=row["fields_observed"],
                n=n,
                complete_objects=row["complete_objects"],
                volume_mm3=v,
                density_mm3=n / v,
            )
        )
    profile_dir = INPUT / ("four_profiles_" + branch + study_value('four_biology_20261128.l236c55'))
    path = profile_dir / "TH-axial-shape.csv.gz"
    with gzip.open(path, "rt") as stream:
        records = list(csv.DictReader(stream))
    shape = []
    for animal, week in WEEKS.items():
        all_animal = [r for r in records if r["animal"] == animal]
        for zone in ("inner", "edge", "whole"):
            cells = [r for r in all_animal if zone == "whole" or r["zone"] == zone]
            ref = next(
                r
                for r in result
                if r["animal"] == animal
                and r["domain"] == "GEOMETRIC"
                and r["marker"] == "TH"
                and r["zone"] == zone
                and r["qc"] == "UNION_4"
            )
            assert len(cells) == int(ref["complete_objects"])
            for group in ("all", "3", "4", "5+"):
                selected = [r for r in cells if group == "all" or r["z_group"] == group]
                for feature in (
                    "volume_um3",
                    "sphericity",
                    "axis_ratio_L1_L2",
                    "axis_ratio_L2_L3",
                ):
                    vals = [float(r[feature]) for r in selected if r[feature]]
                    q = np.quantile(vals, [0.25, 0.5, 0.75]) if vals else ("", "", "")
                    shape.append(
                        dict(
                            branch=branch,
                            animal=animal,
                            week=week,
                            zone=zone,
                            z_support=group,
                            feature=feature,
                            total=len(selected),
                            measured=len(vals),
                            q25=q[0],
                            median=q[1],
                            q75=q[2],
                        )
                    )
    return result, shape


def figure(rows):
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 10,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "svg.fonttype": "none",
            "svg.hashsalt": "compass-spatial4",
        }
    )
    fig, axes = plt.subplots(2, 2, figsize=(12, 8))
    fig.subplots_adjust(
        top=0.83, bottom=0.14, left=0.09, right=0.97, hspace=0.63, wspace=0.27
    )
    fig.suptitle(
        study_value('four_biology_20261128.l299c8'),
        x=0.07,
        y=0.97,
        ha="left",
        fontsize=17,
        fontweight="bold",
    )
    from matplotlib.lines import Line2D

    handles = [
        Line2D(
            [],
            [],
            marker="o",
            color=c,
            linestyle="none",
            label=(f'{w}' + study_value('four_biology_20261128.l315c18part1') + f'{N_FIELDS[a]}' + study_value('four_biology_20261128.l315c18part3')),
        )
        for (a, w), c in zip(WEEKS.items(), COLORS)
    ]
    fig.legend(
        handles=handles,
        loc="upper left",
        bbox_to_anchor=(0.064, 0.923),
        ncol=4,
        frameon=False,
    )
    group = "strict_anchors_all_partners"
    panels = [
        (
            study_value('four_biology_20261128.l329c12'),
            study_value('four_biology_20261128.l330c12'),
            [
                (
                    "LOCAL",
                    "all_anchors_all_partners",
                    "TH_to_NeuN",
                    "qualified",
                    study_value('four_biology_20261128.l337c20'),
                ),
                ("LOCAL", group, "TH_to_NeuN", "qualified", study_value('four_biology_20261128.l339c60')),
                ("BASE", group, "TH_to_NeuN", "qualified", study_value('four_biology_20261128.l340c59')),
            ],
            False,
        ),
        (
            study_value('four_biology_20261128.l345c12'),
            study_value('four_biology_20261128.l346c12'),
            [
                ("LOCAL", group, "DAPI_to_TH", "qualified", study_value('four_biology_20261128.l348c60')),
                ("LOCAL", group, "DAPI_to_NeuN", "qualified", study_value('four_biology_20261128.l349c62')),
                ("LOCAL", group, "DAPI_both", "qualified_both", study_value('four_biology_20261128.l350c64')),
            ],
            False,
        ),
        (
            study_value('four_biology_20261128.l355c12'),
            study_value('four_biology_20261128.l356c12'),
            [
                (
                    "LOCAL",
                    group,
                    "DAPI_both",
                    "zero_both",
                    study_value('four_biology_20261128.l363c20'),
                ),
                (
                    "LOCAL",
                    group,
                    "DAPI_both",
                    "neither_qualified_but_overlap",
                    study_value('four_biology_20261128.l370c20'),
                ),
                (
                    "LOCAL",
                    "strict_anchors_qc_partners",
                    "DAPI_both",
                    "zero_both",
                    study_value('four_biology_20261128.l377c20'),
                ),
            ],
            False,
        ),
        (
            study_value('four_biology_20261128.l383c12'),
            study_value('four_biology_20261128.l384c12'),
            [
                (
                    "LOCAL",
                    group,
                    "DAPI_both",
                    "qualified_both",
                    study_value('four_biology_20261128.l391c20'),
                ),
                (
                    "LOCAL",
                    group,
                    "NeuN_TH_and_one_DAPI",
                    "yes",
                    study_value('four_biology_20261128.l398c20'),
                ),
            ],
            True,
        ),
    ]
    index = {
        (r["branch"], r["stage"], r["measure"], r["state"], r["animal"]): r
        for r in rows
        if r["zone"] == "inner"
    }
    for ax, (title, ylabel, spec, is_density) in zip(axes.flat, panels):
        for j, (a, color) in enumerate(zip(WEEKS, COLORS)):
            for i, (b, stage, m, s, label) in enumerate(spec):
                r = index[b, stage, m, s, a]
                y = r["density_mm3"] / 1000 if is_density else 100 * r["fraction"]
                ax.scatter(
                    i + (0.15 * (j - 1.5)),
                    y,
                    s=48,
                    color=color,
                    zorder=3,
                    edgecolors="white",
                    linewidths=0.6,
                )
        ax.set_title(title, loc="left", fontsize=11.5, fontweight="bold")
        ax.set_ylabel(ylabel, fontsize=9)
        ax.set_xticks(np.arange(len(spec)), [x[-1] for x in spec], fontsize=9)
        ax.set_xlim(-0.5, len(spec) - 0.5)
        ax.set_ylim(0, 20 if is_density else 100)
        ax.grid(axis="y", alpha=0.2)
    fig.text(
        0.07,
        0.025,
        study_value('four_biology_20261128.l432c8'),
        fontsize=9,
        color="#34434b",
    )
    fig.savefig(
        ROOT / "06_figures/export/four_association_synthesis_20261128.svg",
        metadata={"Date": None},
    )
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--returned", type=Path, default=RETURNED)
    args = parser.parse_args()
    OUTPUT.mkdir(exist_ok=True, parents=True)
    all_rows = []
    domains = []
    shapes = []
    for branch in ("LOCAL", "BASE"):
        all_rows.extend(spatial(source_table(args.returned, branch), branch))
        d, s = channel_summaries(branch)
        domains.extend(d)
        shapes.extend(s)
    write_csv("marker_densities.csv", domains)
    write_csv("th_shape.csv", shapes)
    write_csv("spatial_associations.csv", all_rows)
    figure(all_rows)


if __name__ == "__main__":
    main()
