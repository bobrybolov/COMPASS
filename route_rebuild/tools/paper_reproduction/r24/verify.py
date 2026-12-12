"""Read back the TRAIN decisions, signed counts and denominators from the deposited results."""
from statistics import mean
import csv
import hashlib
import json
import math
import openpyxl


def read(path):
    return json.loads(path.read_bytes())


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def eq(x, y):
    if not math.isclose(float(x), float(y), abs_tol=1e-8, rel_tol=1e-11):
        raise ValueError(f"{x} differs from {y}")


def assembly(data):
    card = read(data / "checks/train_provenance.json")
    assert not card["CHECK_used_in_assembly_choice"]
    root = data / "assembly"
    markers = {v: k for k, v in card["target"].items()}
    mice = {v: k for k, v in card["animal"].items()}
    frozen = read(root / "pooled/frozen/selected-set.extract.json")
    assert frozen["original_sha256"] == card["pooled"]["selected_set_sha256"]
    assert not frozen["CHECK_used"]
    limits = card["admission_per_TRAIN"]
    summary = {}
    for group in ("individual", "pooled"):
        tested = admitted = 0
        pooled = group == "pooled"
        for c in card[group]["choices"]:
            marker = markers[c["marker"]]
            folder = root / group
            if not pooled:
                folder = folder / mice[c["mouse"]]
            report = read(folder / marker / "method-report.extract.json")
            assert not report["CHECK_used"] and report["original_sha256"] == c["method_report_sha256"]
            if pooled:
                profile = frozen["profiles"][marker]
                assert len(profile["sources"]) == 8 and profile["method"] == "G0"
                eq(profile["parameters"]["L_max_um"], c["distance_q90_q95_max_um"][1])
                eq(profile["parameters"]["tau_iou"], c["tau_iou"])
            else:
                profile = read(folder / marker / "profile.extract.json")
                assert not profile["CHECK_used"] and profile["original_sha256"] == c["profile_sha256"]
                assert len(profile["TRAIN"]) == 2
                for binding in profile["TRAIN"]:
                    assert (binding["role"], binding["mode"]) == ("TRAIN", "BASE")
                    assert binding["weights_sha256"] == card["weights_sha256"]
                    assert binding["support_origin"] == "REGISTERED_FINITE_FULL_W_RECTANGLE"
            scores = {}
            for method, block in report["methods"].items():
                guards = report["guards"] if pooled else report["guards"][method]
                assert len(guards) == card[group]["TRAIN_per_channel"]
                assert len(block["results"]) == card["candidates_per_decision"][method]
                accepted = {}
                for r in block["results"]:
                    tested += 1
                    points = [x["score"] for x in r["observations"]] if pooled else r["scores"]
                    assert len(points) == len(guards)
                    ok = all(x["AP75"] >= b["AP75"] - limits["max_AP75_regression"]
                             and all(x[k] <= b[k] * limits["topology_multiplier"] + limits["topology_additive"]
                                     for k in ("split", "merge", "count"))
                             for x, b in zip(points, guards))
                    assert ok == r["admitted"]
                    # Every pooled mouse contributed exactly two TRAIN stacks.
                    eq(mean(x["AP50"] for x in points), r["mean_AP50"])
                    if ok:
                        accepted[r["candidate"]] = r["mean_AP50"]
                        admitted += 1
                assert len(accepted) == c["admitted"][method]
                if accepted:
                    scores[method] = max(accepted.values())
                    assert block["chosen"] == min(i for i, v in accepted.items() if scores[method] - v <= 1e-8)
            best = next(m for m in ("G0", "G1", "U0") if m in scores and max(scores.values()) - scores[m] <= 1e-8)
            assert profile["method"] == best == c["selected"] == report["winner"]
            eq(scores[best], c["mean_AP50"])
        assert (tested, admitted) == (card[group]["candidates"], card[group]["admitted"])
        summary[group] = dict(tested=tested, admitted=admitted)
    ref = root / "check-methods/selected-local-comparison.json"
    assert hashlib.sha256(ref.read_bytes()).hexdigest() == card["comparison_files_sha256"][ref.name]
    test = read(ref)
    assert not test["method_selection_uses_CHECK"]
    assert test["comparison"] == "IDENTICAL_LOCAL_W_XY_ON_NINE_SHARED_GT_Z"
    assert len(test["fields"]) == test["verified_fields"] == 48
    summary["paired_CHECK"] = test["verified_fields"]
    return summary


def check(data):
    def sheet(name):
        values = w[name].values
        header = next(values)
        return [dict(zip(header, row)) for row in values if row[0] is not None]

    result = {"assembly": assembly(data)}
    books = read(data / "checks/workbooks.json")
    for filename, record in books["books"].items():
        assert hashlib.sha256((data / filename).read_bytes()).hexdigest() == record["sha256"]
    w = openpyxl.load_workbook(data / "table_S16.xlsx", read_only=True, data_only=True)
    a5 = list(w["A5 Счёт и отбор"].values)[8:20]
    den = rows(data / "figures/Fig6/data/Fig6_E.csv")
    assert len(den) == len(a5) == 12
    for r in a5:
        d, = [v for v in den if (v["marker"], v["mouse_id"]) == (r[1], r[2])]
        for j, k in enumerate(("week", "fields", "V_mm3", "N_all", "density_all_mm3",
                               "N_accepted", "density_accepted_mm3"), 3):
            eq(r[j], d[k])
        eq(r[6] / r[5], r[7])
        eq(r[8] / r[5], r[9])
        eq(r[6] - r[8], r[11])
    w.close()
    fields = rows(data / "figures/Fig6/data/Fig6_ABC.csv")
    assert sum(int(x["all_fields"]) for x in fields) == 714
    assert sum(int(x["retained_fields"]) for x in fields) == 654
    for x in fields:
        for n in ("714", "654"):
            eq(float(x["accepted_" + n]) / float(x["V" + n + "_mm3"]), x["density" + n])
    w = openpyxl.load_workbook(data / "tables_S17_S18.xlsx", read_only=True, data_only=True)
    matrix = rows(data / "figures/Fig1/data/panel_e.csv")
    assert len(matrix) == 12
    fs, mm, ep = map(sheet, ("S17C_fields", "S17D_by_mouse", "S17B_epochs"))
    assert (len(fs), len(mm), len(ep)) == (144, 36, 216)
    for r in ep:
        for m in ("AP50", "AP75"):
            eq(r[m] - r[m + "_base"], r["delta_" + m])
    for r in mm:
        xs = [u for u in fs if all(u[k] == r[k] for k in ("variant", "week", "marker"))]
        assert len(xs) == 4
        for m in ("AP50", "AP75"):
            t, p, n = [sum(u[m + "_" + j] for u in xs) for j in ("TP", "FP", "FN")]
            eq(t / (t + p + n), r[m])
        for area, n, g in [("FULL_9Z", "N_pred", "N_GT"), ("P10", "P10_pred", "P10_GT")]:
            eq(mean(abs(u[n] - u[g]) for u in xs), r["MAE_" + area])
            eq(sum(u[n] - u[g] for u in xs), r["signed_error_" + area])
        model = r["variant"]
        if model in ("LOCAL", "FIXED100"):
            row, = [v for v in matrix if int(v["week"]) == r["week"] and v["marker"] == r["marker"]]
            gt = sum(u["N_GT"] for u in xs)
            eq(row["N_GT"], gt)
            eq(row[model + "_N"], sum(u["N_pred"] for u in xs))
            eq(row[model + "_signed_pct"], 100 * r["signed_error_FULL_9Z"] / gt)
    s18, pairs = sheet("S18D_density"), sheet("S18E_density_pairs")
    assert len(s18) == len(pairs) == 48
    for r in s18:
        for pref in ("", "GT_"):
            eq(1e9 * r[pref + "N"] / r[pref + "donor_um3"], r[pref + "density_mm3"])
        eq(100 * (r["density_mm3"] / r["GT_density_mm3"] - 1), r["density_relative_error_pct"])
    errors = {}
    for d in books["results"]:
        model = "COMMON" if d["model"] == "FIXED100" else d["model"]
        def subset(items):
            return [r for r in items if (r["domain"], r["pair"], r["branch"]) == (d["domain"], d["indicator"], model)]
        rr = {r["week"]: r for r in subset(s18)}
        cc = subset(pairs)
        assert len(rr) == 4 and len(cc) == 6
        for r in cc:
            a, b = rr[r["week_a"]], rr[r["week_b"]]
            for pref in ("", "GT_"):
                eq(b[pref + "density_mm3"] - a[pref + "density_mm3"], r[pref + "difference_mm3"])
            eq(abs(r["difference_mm3"] - r["GT_difference_mm3"]), r["absolute_error_mm3"])
        mape = mean(abs(r["density_relative_error_pct"]) for r in rr.values())
        eq(mape, d["individual_MAPE_pct"])
        eq(mean(r["absolute_error_mm3"] for r in cc), d["pair_MAE_per_mm3"])
        if (d["domain"], d["indicator"]) == ("P10", "TH|NeuN"):
            errors[d["model"]] = mape
    w.close()
    assert set(errors) == {"LOCAL", "FIXED100"}
    result.update(S16A5=len(a5), S17B=len(ep), S17C=len(fs), S17D=len(mm),
                  S18D=len(s18), S18E=len(pairs), P10_TH_in_NeuN_MAPE_pct=errors)
    return result
