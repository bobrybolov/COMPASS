"""Apply frozen NeuN profiles to two DAPI domains, without refitting either model."""
from study_inputs import study_value

import csv
import gzip
import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from scipy.stats import chi2

from pair_guard_profiles import score
from pair_volume_domains import (
    ASSETS,
    GUARDS,
    PAIR,
    SCRATCH,
    SNAPS,
    checked,
    close,
    donor_frame,
    projection_factor,
    read,
    read_mask,
    snapshots,
)

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "07_tables/data/pair_profile_domains_20261125.csv"
FOLLOW = SCRATCH / "COMPASS-SNc-followup-20261124.N3I3Pv"
TARGET, DONOR = "647_soma", "DAPI_nucleus"
DOMAINS = ("FRAME_DAPI", "MASK_DAPI")
PROFILES = ("all", "union4")


def inputs():
    receipt = read(PAIR / "source-receipt.json")["files"]
    frozen_name = "Frozen-profiles.json"
    manifest = read(FOLLOW / study_value('pair_profile_domains.l39c29'))["files"]
    frozen = json.loads(checked(FOLLOW / frozen_name, manifest[frozen_name]))
    assert frozen["ledger_source_sha"] == receipt["objects.jsonl.gz"]
    named = json.loads(checked(PAIR / "fields.json", receipt["fields.json"]))
    fields = {(r["animal"], r["scene"], r["target"]): r for r in named}
    objects = defaultdict(list)
    data = checked(PAIR / "objects.jsonl.gz", receipt["objects.jsonl.gz"])
    for obj in map(json.loads, gzip.decompress(data).splitlines()):
        if obj["target"] in (TARGET, DONOR):
            objects[obj["animal"], obj["scene"], obj["target"]].append(obj)
    return [t for t in frozen["profiles"] if t["target"] == TARGET], fields, objects


def summarize(animal, templates, fields, objects, reference):
    target_templates = [t for t in templates if t["animal"] == animal]
    [mode] = {t["mode"] for t in target_templates}
    assert {t["basis"] for t in target_templates} == {
        "MORPHOLOGY",
        "RELATIVE_RAW_RANKS",
    }
    for template in target_templates:
        assert len(template["candidate_components"]) == 1
        template["max_dist"] = chi2.ppf(
            template["mahalanobis_quantile"], len(template["features"])
        )
    summary = read(GUARDS / (animal + "-common-P10.json"))["summary"]
    units = {
        u["unit_key"]: u
        for u in snapshots(SNAPS / animal / "snapshot", "MODEL_PROVENANCE")
    }
    counters, volumes = defaultdict(Counter), Counter()
    projected_volumes, projected_counts = Counter(), defaultdict(Counter)
    field_ids, file_ids = defaultdict(set), defaultdict(set)
    candidate_fields, candidate_files = defaultdict(set), defaultdict(set)
    frames_total = len(summary["fields"])
    for scene, fld in summary["fields"].items():
        named = fields[animal, scene, TARGET]
        if named["mode"] != mode:
            continue
        donor = fld["source_channels"][DONOR]
        assert donor["grid"] == fld["source_channels"][TARGET]["grid"]
        grid = donor["grid"]
        pitch = np.asarray(grid["spacing_zyx_um"])[::-1]
        origin = np.asarray(grid["origin_xyz_um"])
        unit = units[donor["unit_key"]]
        lo, hi = donor_frame(
            unit, grid, summary["input"]["guard_profile"]["D95_xyz_um"][DONOR]
        )
        frame_volume = float(np.prod(hi - lo))
        projections = {
            domain: projection_factor(
                domain.split("_")[0], hi[2] - lo[2], fld["parent"]["effective_depth_um"]
            )
            for domain in DOMAINS
        }
        field_counts = defaultdict(Counter)
        close(frame_volume, fields[animal, scene, DONOR]["channel_frame_um3"])
        mask = read_mask(animal, unit)
        assert mask.shape == (len(grid["context_source_z"]), *grid["shape_yx"])
        core = {z: grid["context_source_z"].index(z) for z in grid["core_source_z"]}
        voxels = np.bincount(mask[list(core.values())].ravel())
        donor_ok = {
            o["object_id"]
            for o in objects[animal, scene, DONOR]
            if "TRUE" not in o["rule"].values()
        }
        all_mask_volume = voxels[1:].sum() * pitch.prod()
        strict_mask_volume = (
            sum(voxels[i] for i in donor_ok if i < len(voxels)) * pitch.prod()
        )
        by_target = fld["variants"]["ALL_IDS|ALL_IDS"]["rows"]
        observed = next(
            r for r in by_target if (r["target"], r["donor"]) == (TARGET, DONOR)
        )["values"]["WHOLE"]
        close(all_mask_volume, observed["V_um3"])
        for qc, vmask in zip(PROFILES, (all_mask_volume, strict_mask_volume)):
            for domain, volume in zip(DOMAINS, (frame_volume, vmask)):
                volumes[domain, qc] += volume
                projected_volumes[domain, qc] += volume * projections[domain][1]
                field_ids[domain, qc].add(scene)
                file_ids[domain, qc].add(named["source_sha"])
        all_mask_anchors = 0
        for target in objects[animal, scene, TARGET]:
            assert target["mode"] == mode
            point = np.asarray(target["point"])
            ix, iy, iz = np.floor((point - origin) / pitch).astype(int)
            if iz not in core or not (
                0 <= iy < mask.shape[1] and 0 <= ix < mask.shape[2]
            ):
                continue
            idx = int(mask[core[iz], iy, ix])
            all_mask_anchors += idx > 0
            in_frame = bool(np.all(point >= lo) and np.all(point < hi))
            modes = PROFILES if "TRUE" not in target["rule"].values() else PROFILES[:1]
            for template in target_templates:
                comp = score(template, target["values"])
                candidate = comp == template["candidate_components"][0]
                for qc in modes:
                    accept = idx > 0 and (qc == "all" or idx in donor_ok)
                    for domain, ok in zip(
                        ("CORE_anchor", *DOMAINS), (True, in_frame, accept)
                    ):
                        if not ok:
                            continue
                        key = template["basis"], domain, qc
                        totals = field_counts[key]
                        totals["N_retained"] += 1
                        totals["N_assigned"] += comp is not None
                        totals["N_profile"] += candidate
                        if candidate:
                            candidate_fields[key].add(scene)
                            candidate_files[key].add(named["source_sha"])
        close(all_mask_anchors, observed["N_anchor"])
        for key, local in field_counts.items():
            basis, domain, qc = key
            counters[key].update(local)
            if domain != "CORE_anchor":
                for measure, count in local.items():
                    projected_counts[key][measure] += count * projections[domain][1]
    for tm in target_templates:
        basis = tm["basis"]
        for qc in PROFILES:
            expected = reference[animal, basis, qc]
            for n in ("N_retained", "N_assigned", "N_profile"):
                assert counters[basis, "CORE_anchor", qc][n] == int(expected[n])
            for domain in DOMAINS:
                key = basis, domain, qc
                counter = counters[key]
                kept, assigned, match = (
                    counter[n] for n in ("N_retained", "N_assigned", "N_profile")
                )
                v = volumes[domain, qc] / 1e9
                measured = dict(
                    animal=animal,
                    channel="NeuN",
                    donor="DAPI",
                    basis=basis,
                    candidate_pair=1,
                    local_component=tm["candidate_components"][0],
                    mode=mode,
                    domain=domain,
                    depth="OBSERVED_CORE",
                    qc=qc,
                    project_fields=frames_total,
                    compatible_fields=len(field_ids[domain, qc]),
                    compatible_CZI=len(file_ids[domain, qc]),
                    candidate_fields=len(candidate_fields[key]),
                    candidate_CZI=len(candidate_files[key]),
                    N_profile=match,
                    N_assigned=assigned,
                    N_retained=kept,
                    volume_mm3=v,
                    density_profile_per_mm3=match / v if v else None,
                    fraction_of_assigned=match / assigned if assigned else None,
                    fraction_of_retained=match / kept if kept else None,
                    status="OBSERVED",
                    conditional_N_profile=None,
                    conditional_N_assigned=None,
                    conditional_N_retained=None,
                )
                yield measured
                projected_volume = projected_volumes[domain, qc] / 1e9
                counts = projected_counts[key]
                yield dict(
                    measured,
                    depth=projections[domain][0],
                    status="EXTRAPOLATED",
                    candidate_fields=None,
                    candidate_CZI=None,
                    N_profile=None,
                    N_assigned=None,
                    N_retained=None,
                    fraction_of_assigned=None,
                    fraction_of_retained=None,
                    volume_mm3=projected_volume,
                    conditional_N_profile=counts["N_profile"],
                    conditional_N_assigned=counts["N_assigned"],
                    conditional_N_retained=counts["N_retained"],
                    density_profile_per_mm3=counts["N_profile"] / projected_volume
                    if projected_volume
                    else None,
                )


def main():
    templates, fields, objects = inputs()
    with (OUT.parent / "pair_guard_profiles_20261125.csv").open() as f:
        reference = {
            (r["animal"], r["basis"], r["qc"]): r
            for r in csv.DictReader(f)
            if r["channel"] == "NeuN" and r["frame"] == "CORE_anchor"
        }
    rows = []
    for animal in ASSETS:
        rows.extend(summarize(animal, templates, fields, objects, reference))
    assert len(rows) == study_value('pair_profile_domains.l234c24')
    with OUT.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
