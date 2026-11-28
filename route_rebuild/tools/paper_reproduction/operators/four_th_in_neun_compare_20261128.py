"""Four-mouse TH photometry inside NeuN somata: same field, exact acquired depth.

All scopes reuse the object-level measurements of the LOCAL branch. The primary
index is the common-language rank probability, using the mean of equally weighted
depth strata, fields within CZI, and CZI within each mouse.
"""
from study_inputs import study_value
import csv
import hashlib
import json
import math
import statistics as stats
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

DATA = Path(__file__).resolve().parents[1] / "07_tables/data"
OUT = DATA / "four_th_in_neun_20261128"
MANIFEST = DATA / "four_sampling_inputs/fields.csv"
SPATIAL = DATA / "four_biology_20261128/spatial_associations.csv"
STATES = ("qualified", "zero", "weak", "ambiguous")
COMPARATORS = {
    "zero": {"zero"}, "not_qualified": {"zero", "weak", "ambiguous"},
    "weak": {"weak"}, "ambiguous": {"ambiguous"},
}
SCOPES = ("ge3", "eq3", "ge3_unsaturated", "ge3_alt_common_primary", "ge3_alt_common_neun_dapi")
SIGNALS = {"net": "net_th", "raw": "raw_th_mean", "background": "background"}
PROBABILITIES = ["p_" + key for key in SIGNALS]
# These summaries are identifiable across fields without an absolute photometric scale.
PROBABILITIES += ["fraction_net_positive_qualified", "fraction_net_positive_reference"]


def read(path):
    with path.open(encoding="utf-8-sig", newline="") as src:
        return list(csv.DictReader(src))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, rows):
    if not rows:
        raise ValueError(f"No summary rows in {path.name}")
    with path.open("w", newline="", encoding="utf-8") as out:
        writer = csv.DictWriter(out, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def optional_number(value):
    if value is None or not value.strip():
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def prepare():
    manifest = {}
    by_mouse = defaultdict(list)
    for r in read(MANIFEST):
        k = r["animal"], r["field"]
        assert k not in manifest
        manifest[k] = {c: r[c] for c in ("week", "animal", "field", "czi", "mode_TH")}
        by_mouse[r["animal"]].append(manifest[k])

    objects = defaultdict(list)
    counts = Counter()
    ids = set()
    for r in read(OUT / "object.csv"):
        k = r["animal"], r["field"]
        assert k in manifest and manifest[k]["czi"] == r["czi"] and manifest[k]["week"] == r["week"]
        uid = k + (r["object_key"],)
        assert uid not in ids and all(uid), uid
        ids.add(uid)
        assert r["state"] in STATES
        counts[r["animal"], r["state"]] += 1
        occupied = int(r["acquired_z"])
        if occupied < 1 or occupied > study_value('four_th_in_neun_compare_20261128.l78c38'):
            raise ValueError(f"Impossible acquired depth for {uid}: {occupied}")
        o = {"state": r["state"], "z": occupied,
             "saturated": int(r["saturated_grid_pixels"]) > 0 if r["saturated_grid_pixels"] else None}
        for key, column in SIGNALS.items():
            o[key] = optional_number(r[column])
        o["valid"] = all(o[c] is not None for c in SIGNALS)
        if o["net"] is not None:
            if not o["valid"] or not math.isclose(o["net"], o["raw"] - o["background"], abs_tol=1e-6, rel_tol=1e-9):
                raise ValueError(f"Object-level net differs from raw minus background for {uid}")
        o["alt_background"] = optional_number(r["background_neun_dapi"])
        o["alt_net"] = optional_number(r["net_th_neun_dapi"])
        o["alt_valid"] = o["valid"] and o["alt_background"] is not None and o["alt_net"] is not None
        if o["alt_valid"] and not math.isclose(o["alt_net"], o["raw"] - o["alt_background"], abs_tol=1e-6, rel_tol=1e-9):
            raise ValueError(f"Alternate corrected TH signal mismatch for {uid}")
        objects[k].append(o)

    expected = {(r["animal"], r["state"]): int(r["n"]) for r in read(SPATIAL)
                if (r["measure"], r["branch"], r["zone"], r["stage"]) ==
                ("NeuN_to_TH", "LOCAL", "inner", "strict_anchors_all_partners")}
    assert dict(counts) == expected, (counts, expected)
    assert len(manifest) == study_value('four_th_in_neun_compare_20261128.l99c28') and len(by_mouse) == study_value('four_th_in_neun_compare_20261128.l99c53') and sum(len({x["czi"] for x in vals}) for vals in by_mouse.values()) == study_value('four_th_in_neun_compare_20261128.l99c127')
    return objects, by_mouse


def allowed(obj, scope):
    if obj["z"] < 3 or (scope == "eq3" and obj["z"] != 3):
        return False
    return scope != "ge3_unsaturated" or obj["saturated"] is False


def pair_score(first, second):
    higher = sum(a > b for a in first for b in second)
    tied = sum(a == b for a in first for b in second)
    total = len(first) * len(second)
    return higher, tied, (higher + tied / 2) / total


def stratum_metrics(qualified, reference):
    result = {"n_qualified": len(qualified), "n_reference": len(reference),
              "pairs": len(qualified) * len(reference)}
    for key in SIGNALS:
        a = [r[key] for r in qualified]
        b = [r[key] for r in reference]
        higher, ties, prob = pair_score(a, b)
        result.update({f"higher_{key}": higher, f"ties_{key}": ties, f"p_{key}": prob,
                       f"median_{key}_qualified_adu": stats.median(a),
                       f"median_{key}_reference_adu": stats.median(b),
                       f"diff_medians_{key}_adu": stats.median(a) - stats.median(b)})
    for name, subset in (("qualified", qualified), ("reference", reference)):
        result["fraction_net_positive_" + name] = stats.mean(r["net"] > 0 for r in subset)
    return result


def combine(rows):
    result = {k: sum(r[k] for r in rows) for k in ("n_qualified", "n_reference", "pairs")}
    for key in PROBABILITIES:
        result[key] = stats.mean(r[key] for r in rows) if rows else None
    return result


def compute(objects, by_mouse):
    strata, field_rows, czi_rows, animal_rows, loo_rows, coverage = [], [], [], [], [], []
    for animal, file_list in sorted(by_mouse.items(), key=lambda item: int(item[1][0]["week"])):
        week = int(file_list[0]["week"])
        for scope in SCOPES:
            by_field, total, eligible, all_counts = {}, Counter(), Counter(), Counter()
            fields_by_state, czis_by_state = defaultdict(set), defaultdict(set)
            for f in file_list:
                o_list = objects.get((animal, f["field"]), [])
                all_counts.update(o["state"] for o in o_list)
                candidates = [o for o in o_list if allowed(o, scope)]
                valid = [o for o in candidates if o["valid"]]
                if scope.startswith("ge3_alt_common_"):
                    valid = [o for o in valid if o["alt_valid"]]
                    if scope == "ge3_alt_common_neun_dapi":
                        valid = [dict(o, net=o["alt_net"], background=o["alt_background"]) for o in valid]
                total.update(o["state"] for o in candidates)
                eligible.update(o["state"] for o in valid)
                for o in valid:
                    fields_by_state[o["state"]].add(f["field"])
                    czis_by_state[o["state"]].add(f["czi"])
                bins = defaultdict(list)
                for o in valid:
                    bins[o["z"]].append(o)
                by_field[f["field"]] = bins
            for state in STATES:
                coverage.append(dict(week=week, animal=animal, scope=scope, state=state,
                                     all_strict_anchors=all_counts[state], n_scope=total[state],
                                     local_photometry=eligible[state], missing_photometry=total[state] - eligible[state],
                                     fields_with_valid=len(fields_by_state[state]), czi_with_valid=len(czis_by_state[state])))

            for comparator, ref_states in COMPARATORS.items():
                key = dict(week=week, animal=animal, comparator=comparator, scope=scope)
                fvalid = []
                shared_fields = shared_z_strata = 0
                for f in file_list:
                    fg = []
                    bins = by_field[f["field"]]
                    state_set = {o["state"] for obs in bins.values() for o in obs}
                    shared_fields += "qualified" in state_set and bool(ref_states.intersection(state_set))
                    for z, obs in sorted(bins.items()):
                        a = [o for o in obs if o["state"] == "qualified"]
                        b = [o for o in obs if o["state"] in ref_states]
                        if not a or not b:
                            continue
                        item = dict(**key, field=f["field"], czi=f["czi"], mode_TH=f["mode_TH"],
                                    acquired_z=z, **stratum_metrics(a, b))
                        strata.append(item)
                        fg.append(item)
                    if fg:
                        shared_z_strata += len(fg)
                        result = dict(**key, field=f["field"], czi=f["czi"], mode_TH=f["mode_TH"],
                                      strata=len(fg), **combine(fg))
                        field_rows.append(result)
                        fvalid.append(result)
                groups = defaultdict(list)
                for r in fvalid:
                    groups[r["czi"]].append(r)
                relevant = []
                for source, rows in sorted(groups.items()):
                    counts = dict(fields=len(rows), strata=sum(r["strata"] for r in rows))
                    result = dict(**key, czi=source, **counts, **combine(rows))
                    czi_rows.append(result)
                    relevant.append(result)
                loo = []
                if len(relevant) > 1:
                    for omit in relevant:
                        others = [r for r in relevant if r["czi"] != omit["czi"]]
                        s = combine(others)
                        loo_rows.append(dict(**key, omitted_czi=omit["czi"], remaining_czi=len(others), **s))
                        loo.append(s["p_net"])
                final = dict(**key, n_anchors=sum(all_counts.values()), n_fields_total=len(file_list),
                             n_czi_total=len({f["czi"] for f in file_list}), eligible_qualified=eligible["qualified"],
                             eligible_reference=sum(eligible[s] for s in ref_states),
                             shared_fields_before_z=shared_fields, czi=len(relevant), fields=len(fvalid),
                             strata=shared_z_strata, **combine(relevant),
                             p_net_loo_min=min(loo) if loo else None, p_net_loo_max=max(loo) if loo else None)
                assert 0 <= final["n_qualified"] <= final["eligible_qualified"]
                assert 0 <= final["n_reference"] <= final["eligible_reference"]
                assert final["czi"] <= final["fields"] <= shared_fields <= final["n_fields_total"]
                animal_rows.append(final)
    return {"strata.csv": strata, "field_comparison.csv": field_rows, "czi.csv": czi_rows,
            "animal.csv": animal_rows, "leave_one_czi.csv": loo_rows, "coverage.csv": coverage,
            "mode.csv": summarize_modes(strata)}


def summarize_modes(strata):
    """Keep quantitative ADU levels within animal and TH acquisition settings."""
    modes = defaultdict(list)
    for s in strata:
        key = tuple(s[k] for k in ("week", "animal", "comparator", "scope", "mode_TH"))
        modes[key].append(s)
    result = []
    columns = [f"median_{sig}_{state}_adu" for sig in SIGNALS for state in ("qualified", "reference")]
    columns += [f"diff_medians_{sig}_adu" for sig in SIGNALS]
    for key, group in sorted(modes.items()):
        by_field = defaultdict(list)
        for s in group:
            by_field[s["czi"], s["field"]].append(s)
        czi = defaultdict(list)
        for (source, _), strata_in_field in by_field.items():
            czi[source].append({k: stats.mean(r[k] for r in strata_in_field) for k in columns})
        row = dict(zip(("week", "animal", "comparator", "scope", "mode_TH"), key))
        row.update(czi=len(czi), fields=len(by_field), strata=len(group),
                   n_qualified=sum(s["n_qualified"] for s in group), n_reference=sum(s["n_reference"] for s in group))
        for k in columns:
            row["mean_of_" + k] = stats.mean(stats.mean(f[k] for f in fields) for fields in czi.values())
        result.append(row)
    return result


def main():
    if pair_score([1., study_value('four_th_in_neun_compare_20261128.l251c23')], [2., study_value('four_th_in_neun_compare_20261128.l251c33')]) != (1, 1, .375):
        raise RuntimeError("Concordance test did not pass")
    objects, by_mouse = prepare()
    summaries = compute(objects, by_mouse)
    expected_labels = {(w, s, c) for w in (1, study_value('four_th_in_neun_compare_20261128.l255c46'), study_value('four_th_in_neun_compare_20261128.l255c49'), study_value('four_th_in_neun_compare_20261128.l255c52')) for s in SCOPES for c in COMPARATORS}
    animals = summaries["animal.csv"]
    assert {(r["week"], r["scope"], r["comparator"]) for r in animals} == expected_labels
    with TemporaryDirectory(prefix=".th-neun-comparison-", dir=OUT) as d:
        staging = Path(d)
        for name, rows in summaries.items():
            write(staging / name, rows)
        note = {
            "schema": "compass.article.th-in-neun-same-field-exact-z/1", "branch": "LOCAL",
            "source_manifest_sha256": sha(MANIFEST), "source_spatial_animal_sha256": sha(SPATIAL),
            "source_object_sha256": sha(OUT / "object.csv"), "implementation_sha256": sha(Path(__file__)),
            "analysis": "Strict complete inner P10 NeuN anchors with qualifying or absent TH partner. Equal native Z within identical field. Primary qualified vs zero geometric overlap; not_qualified includes weak, ambiguous and zero.",
            "photometry": "Raw TH mean and local background come from each NeuN mask. Net is the difference in ADU. All contrast measures require both source values to be finite; negative net values are retained.",
            "scopes": {"ge3": "At least three acquired Z, paired at each exact depth", "eq3": "Exactly three acquired Z",
                       "ge3_unsaturated": "ge3 after excluding NeuN masks containing contributions from raw TH detector pixels at the uint16 upper limit",
                       "ge3_alt_common_primary": "Primary correction on masks with both backgrounds measured",
                       "ge3_alt_common_neun_dapi": "On the same set, allow TH masks in the 1–3 um background shell; still exclude all NeuN/DAPI masks"},
            "units": "p values in column names denote probabilities of higher fluorescence in qualified somata, not significance tests. Score ties as one half. Each matched object counts once in its class denominator per scope. Each qualified object is compared to every reference object in its own field and exact acquired depth. Pair counts and cells are bookkeeping only.",
            "mode_levels": "mode.csv retains the mean of within-stratum medians in instrument ADU (and their differences), equal exact depths, fields and CZI, only within the same mouse and TH acquisition mode. No ADU levels are combined across modes or animals.",
            "weighting": "Equal pairs per depth within field, equal eligible depths per field, equal paired fields per CZI, equal paired CZI per animal. No between-format ADU pooling. Positive fraction is the fraction with object mean exceeding its own local background, using the same hierarchy.",
            "leave_one_czi": "Range of the mouse-level estimate after omitting each contributing CZI, blank for <2 CZI. Descriptive influence, not a confidence interval.",
            "common_support": "Counts in animal.csv are same-field, same-exact-Z matched counts; eligible_* totals include valid objects in unmatched strata.",
            "artifacts": {n: sha(staging / n) for n in sorted(summaries)},
        }
        (staging / "receipt_compare.json").write_text(json.dumps(note, ensure_ascii=False, indent=2) + "\n")
        for p in staging.iterdir():
            p.replace(OUT / p.name)
    print(f"Four animals, {len(summaries['strata.csv'])} exact-Z comparison strata across reported scopes")


if __name__ == "__main__":
    main()
