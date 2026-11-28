"""Within-soma TH localization and same-field, same-acquired-Z contrasts in four control mice."""
from study_inputs import study_value
import json
import math
import statistics as st
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from four_th_in_neun_compare_20261128 import DATA, MANIFEST, STATES, COMPARATORS, read, sha, write, pair_score

OUT = DATA / "four_th_neun_radial"
WHOLE = DATA / "four_th_in_neun_20261128" / "object.csv"
SCOPES = {"ge3": (1, "mean"), "eq3": (1, "mean"), "ge3_unsaturated": (1, "mean"),
          "ge3_rim2": (2, "mean"), "ge3_rim1_common_2": (1, "mean"), "ge3_median": (1, "median")}
PARTITION = ("fraction_center_rim_bg", "fraction_rim_center_bg", "fraction_both_above_equal_signal",
             "fraction_center_only", "fraction_rim_only", "fraction_neither_above_bg")
SINGLES = ("p_core_gt_rim", "fraction_core_above_bg", "fraction_rim_above_bg",
           "fraction_both_above_bg", *PARTITION)
PAIR_SIGNALS = ("gradient", "core", "rim")
PAIR_METRICS = tuple(f"p_{k}_qualified_gt_reference" for k in PAIR_SIGNALS)
ALL_METRICS = [f"{k}_{state}" for state in ("qualified", "reference") for k in SINGLES] + list(PAIR_METRICS)
LOO = ("p_core_gt_rim_qualified", "p_core_gt_rim_reference", *PAIR_METRICS)
LEVELS = ["background_adu", "core_raw_adu", "rim_raw_adu", "core_net_adu", "rim_net_adu", "gradient_adu"]


def verify_input():
    fields = {(r["animal"], r["field"]): r for r in read(MANIFEST)}
    whole = {r["object_key"]: r for r in read(WHOLE)}
    measurements = read(OUT / "object.csv")
    detected, both_widths = set(), set()
    by_field = defaultdict(list)
    for row in measurements:
        objkey = row["object_key"]
        anchor = whole[objkey]
        width = int(float(row["rim_width_um"]))
        if width not in (1, 2) or (objkey, width) in detected:
            raise ValueError("Unexpected erosion width or duplicate object")
        detected.add((objkey, width))
        for k in ("field", "czi", "animal", "week", "state"):
            assert row[k] == anchor[k], (objkey, k)
        for k in ("acquired_z", "saturated_grid_pixels", "voxels", "neun_id"):
            assert int(row[k]) == int(anchor[k]), (objkey, k)
        assert row["state"] in STATES
        for k in ("raw_th_mean", "background", "volume_um3"):
            assert math.isclose(float(row[k]), float(anchor[k]), rel_tol=1e-8, abs_tol=1e-5), (objkey, k)
        n, m = int(row["core_voxels"]), int(row["rim_voxels"])
        assert n >= 0 and m >= 0 and n+m == int(row["voxels"])
        expected = sum(size * float(row[f"{zone}_raw_mean"]) for size,zone in ((n,"core"),(m,"rim")) if size) / (n+m)
        assert math.isclose(expected, float(row["raw_th_mean"]), rel_tol=1e-7, abs_tol=1e-4), objkey
        bg = float(row["background"])
        values = {}
        for statistic in ("mean", "median"):
            for zone in ("core", "rim"):
                raw, net = row[f"{zone}_raw_{statistic}"], row[f"{zone}_net_{statistic}"]
                if (not n and zone == "core") or (not m and zone == "rim"):
                    assert not raw and not net
                else:
                    assert math.isclose(float(raw)-bg, float(net), rel_tol=1e-8, abs_tol=1e-5), (objkey, zone)
                    values[zone, statistic] = float(net)
        if width == 2 and n and m:
            both_widths.add(objkey)
        by_field[row["animal"], row["field"], width].append(
            dict(key=objkey, z=int(row["acquired_z"]), state=row["state"], valid=bool(n and m),
                 sat=int(row["saturated_grid_pixels"]) > 0, bg=bg, values=values))
    assert detected == {(key, width) for key in whole for width in (1,2)}
    assert len(whole) == study_value('four_th_neun_radial_compare.l66c25') and len(fields) == study_value('four_th_neun_radial_compare.l66c49')
    for objects in by_field.values():
        for o in objects:
            o["both_widths"] = o["key"] in both_widths
    return fields, by_field


def soma_scores(row, statistic):
    core, rim, bg = row["values"]["core",statistic], row["values"]["rim",statistic], row["bg"]
    both = core > 0 and rim > 0
    sums = dict(p_core_gt_rim=float(core>rim)+.5*(core==rim), fraction_core_above_bg=core>0,
                fraction_rim_above_bg=rim>0, fraction_both_above_bg=both,
                fraction_center_rim_bg=both and core>rim, fraction_rim_center_bg=both and rim>core,
                fraction_both_above_equal_signal=both and core==rim, fraction_center_only=core>0 and rim<=0,
                fraction_rim_only=rim>0 and core<=0, fraction_neither_above_bg=core<=0 and rim<=0)
    assert sum(sums[k] for k in PARTITION) == 1
    return dict(**sums, gradient=core-rim, core=core, rim=rim, background_adu=bg, core_raw_adu=core+bg,
                rim_raw_adu=rim+bg, core_net_adu=core, rim_net_adu=rim, gradient_adu=core-rim)


def stratum(qualified, reference):
    val = dict(n_qualified=len(qualified), n_reference=len(reference), pairs=len(qualified)*len(reference))
    for state, group in (("qualified", qualified), ("reference", reference)):
        for k in SINGLES:
            val[f"{k}_{state}"] = st.mean(x[k] for x in group)
        for k in LEVELS:
            val[f"median_{k}_{state}"] = st.median(x[k] for x in group)
    for k, metric in zip(PAIR_SIGNALS, PAIR_METRICS):
        a = [x[k] for x in qualified]
        b = [x[k] for x in reference]
        higher, tied, prob = pair_score(a,b)
        val.update({metric:prob, f"higher_{k}":higher, f"tied_{k}":tied})
    return val


def combine(rows):
    v = {k:sum(r[k] for r in rows) for k in ("n_qualified", "n_reference", "pairs")}
    return dict(**v, **{k:(st.mean(r[k] for r in rows) if rows else None) for k in ALL_METRICS})


def mode_rows(strata):
    groups = defaultdict(list)
    for r in strata:
        groups[tuple(r[k] for k in ("week","animal","scope","comparator","mode_TH"))].append(r)
    result = []
    for key, rows in sorted(groups.items()):
        byfield = defaultdict(list)
        for r in rows:
            byfield[r["czi"], r["field"]].append(r)
        out = dict(zip(("week","animal","scope","comparator","mode_TH"),key),
                   czi=len({c for c,f in byfield}), fields=len(byfield), strata=len(rows),
                   n_qualified=sum(r["n_qualified"] for r in rows), n_reference=sum(r["n_reference"] for r in rows))
        for state in ("qualified", "reference"):
            for k in LEVELS:
                column = f"median_{k}_{state}"
                byczi = defaultdict(list)
                for (czi,_), data in byfield.items():
                    byczi[czi].append(st.mean(r[column] for r in data))
                out[f"mean_of_{column}"] = st.mean(st.mean(x) for x in byczi.values())
        result.append(out)
    return result


def calculate(fields, obj):
    animals, czis, field_rows, strata, coverage, loo = [], [], [], [], [], []
    for animal in sorted({a for a,f in fields}, key=lambda a:int(next(r["week"] for (i,f),r in fields.items() if i==a))):
        all_fields = [r for (a,f),r in fields.items() if a==animal]
        week = int(all_fields[0]["week"])
        for scope,(width,statistic) in SCOPES.items():
            available, source, before = Counter(), Counter(), Counter()
            field_bins = {}
            for f in all_fields:
                bins = defaultdict(list)
                for o in obj.get((animal,f["field"],width),[]):
                    source[o["state"]] += 1
                    if o["z"]<3 or (scope=="eq3" and o["z"]!=3) or (scope=="ge3_unsaturated" and o["sat"]):
                        continue
                    before[o["state"]] += 1
                    if not o["valid"] or (scope=="ge3_rim1_common_2" and not o["both_widths"]):
                        continue
                    available[o["state"]] += 1
                    bins[o["z"]].append((o["state"],soma_scores(o,statistic)))
                field_bins[f["field"]] = bins
            for state in STATES:
                coverage.append(dict(week=week,animal=animal,scope=scope,state=state,
                                     strict_anchors=source[state],scope_anchors=before[state],
                                     finite_core_rim=available[state],missing_core_rim=before[state]-available[state]))
            for comparator, ref_states in COMPARATORS.items():
                key = dict(week=week, animal=animal, comparator=comparator, scope=scope)
                fieldset = []
                field_overlap = 0
                for f in all_fields:
                    bins = field_bins[f["field"]]
                    distinct = {s for objs in bins.values() for s,_ in objs}
                    field_overlap += ("qualified" in distinct and bool(distinct & ref_states))
                    matched = []
                    for z, items in sorted(bins.items()):
                        q = [v for s,v in items if s=="qualified"]
                        r = [v for s,v in items if s in ref_states]
                        if q and r:
                            row = dict(**key, field=f["field"], czi=f["czi"], mode_TH=f["mode_TH"], acquired_z=z, **stratum(q,r))
                            matched.append(row)
                            strata.append(row)
                    if matched:
                        row = dict(**key, field=f["field"], czi=f["czi"], mode_TH=f["mode_TH"],
                                   strata=len(matched),**combine(matched))
                        fieldset.append(row)
                        field_rows.append(row)
                groups = defaultdict(list)
                for r in fieldset:
                    groups[r["czi"]].append(r)
                summary = []
                for czi, data in sorted(groups.items()):
                    r = dict(**key, czi=czi, fields=len(data), strata=sum(d["strata"] for d in data), **combine(data))
                    summary.append(r)
                    czis.append(r)
                skipped = []
                if len(summary)>1:
                    for omitted in summary:
                        remaining = [r for r in summary if r["czi"]!=omitted["czi"]]
                        l = dict(**key, omitted_czi=omitted["czi"], remaining_czi=len(remaining),
                                 **{k:st.mean(r[k] for r in remaining) for k in LOO})
                        skipped.append(l)
                        loo.append(l)
                result = dict(**key, n_anchors=sum(source.values()), n_fields_total=len(all_fields),
                              n_czi_total=len({r["czi"] for r in all_fields}), eligible_qualified=available["qualified"],
                              eligible_reference=sum(available[s] for s in ref_states), shared_fields_before_z=field_overlap,
                              czi=len(summary), fields=len(fieldset), strata=sum(r["strata"] for r in fieldset), **combine(summary))
                for k in LOO:
                    result[f"{k}_loo_min"] = min(r[k] for r in skipped) if skipped else None
                    result[f"{k}_loo_max"] = max(r[k] for r in skipped) if skipped else None
                for state in ("qualified","reference"):
                    assert result["n_"+state] <= result["eligible_"+state]
                    if summary:
                        assert math.isclose(sum(result[k+"_"+state] for k in PARTITION),1.,abs_tol=1e-12)
                animals.append(result)
    return {"animal.csv":animals, "strata.csv":strata, "field_comparison.csv":field_rows, "czi.csv":czis,
            "leave_one_czi.csv":loo, "mode.csv":mode_rows(strata), "coverage.csv":coverage}


def main():
    fields, objects = verify_input()
    results = calculate(fields, objects)
    assert len(results["animal.csv"]) == len(SCOPES)*len(COMPARATORS)*study_value('four_th_neun_radial_compare.l209c70')
    prior = {(r["week"],r["comparator"]):r for r in results["animal.csv"] if r["scope"]=="ge3_rim1_common_2"}
    for r in results["animal.csv"]:
        if r["scope"]=="ge3_rim2":
            assert all(r[k]==prior[r["week"],r["comparator"]][k] for k in ("eligible_qualified","eligible_reference","n_qualified","n_reference","pairs","fields","czi","strata"))
    with TemporaryDirectory(dir=OUT, prefix=".compare-") as temp:
        stage=Path(temp)
        for name,rows in results.items():
            write(stage/name,rows)
        note=dict(schema="compass.article.th-within-neun-radial/1",branch="LOCAL",animals=study_value('four_th_neun_radial_compare.l218c90'),fields=study_value('four_th_neun_radial_compare.l218c99'),czi=study_value('four_th_neun_radial_compare.l218c107'),
                  anchors=study_value('four_th_neun_radial_compare.l219c26'),source_manifest_sha256=sha(MANIFEST),source_radial_object_sha256=sha(OUT/"object.csv"),
                  source_whole_object_sha256=sha(WHOLE),implementation_sha256=sha(Path(__file__)),
                  inputs="Full complete P10 NeuN anchors after strict exclusion. CZI RAW TH integrated on XY mask grid. Shell background is common to core and rim of a soma.",
                  scopes=SCOPES,role="Primary ge3, qualified vs zero TH overlap. Match exact occupied native Z and identical field before all contrasts. Empty core has no location estimate, finite core and rim required in both groups. Secondary comparisons include all unqualified and separate weak/ambiguous groups. ge3_rim1_common_2 repeats the 1 um comparison on the same objects with existing 2 um centres; ge3_rim2 provides its exactly matched counterpart.",
                  statistic="Within-soma center predominance is 1 for core>rim, 0.5 for ties. Paired group probability is fraction of qualified/reference pairs with larger core-minus-rim difference for qualified, ties halfway. Above background is a strict inequality. Six exclusive categories partition all cells including ties; none is an expression threshold.",
                  measurement_units="Signed corrected core/rim TH and gradient in detector ADU. Magnitudes in mode.csv are means of within-stratum medians only within animal and a single TH acquisition mode. Inside-object center-minus-rim cancels the common local background.",
                  weighting="Equal objects within depth, equal depths per field, equal paired fields per CZI, equal CZI per animal. For two-class comparisons equal all object pairs within exact-Z strata. LOO ranges omit each contributing CZI once.",
                  artifacts={name:sha(stage/name) for name in sorted(results)})
        (stage/"receipt_compare.json").write_text(json.dumps(note,indent=2,ensure_ascii=False)+"\n")
        for f in stage.iterdir():
            f.replace(OUT/f.name)
    print(len(results["animal.csv"]), "mouse endpoint summaries")


if __name__=="__main__":
    main()
