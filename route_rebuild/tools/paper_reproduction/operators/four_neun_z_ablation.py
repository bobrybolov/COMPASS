"""Refit the frozen four-mouse NeuN reference with and without Z and with XY features alone."""
from study_inputs import study_value
import argparse
import csv
import gzip
import hashlib
import importlib.util
import json
import sys
from collections import Counter, defaultdict
from importlib.metadata import version
from pathlib import Path
from statistics import median

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
TABLES = ROOT / "07_tables/data"
ARCHIVE = Path(study_value('four_neun_z_ablation.l19c15'))
DEFAULT_COMPASS = Path(study_value('four_neun_z_ablation.l20c23'))
FROZEN = TABLES / study_value('four_neun_z_ablation.l21c18')
OUTPUT = TABLES / "four_neun_z_ablation"
TARGET = "647_soma"
SPACE = "MORPHOLOGY_PLUS_RELATIVE_PERCENTILE"
MARKER = "relative_q_net_percentile"
WEEKS = {study_value('four_neun_z_ablation.l26c9'): 1, study_value('four_neun_z_ablation.l26c22'): 4, study_value('four_neun_z_ablation.l26c35'): 6, study_value('four_neun_z_ablation.l26c50'): 8}
XY = (("max_xy_area_um2", "um2", "log", 1.0), ("xy_axis_ratio", "1", "identity", 1.0))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


def require(expr, msg):
    if not expr:
        raise ValueError(msg)


def read_csv(path):
    with (gzip.open(path, "rt") if path.suffix == ".gz" else path.open()) as f:
        return list(csv.DictReader(f))


def save_csv(name, rows):
    path = OUTPUT/name
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def read_json(path):
    return json.loads(path.read_bytes())


def save_json(name, data):
    (OUTPUT/name).write_text(json.dumps(data, ensure_ascii=False, sort_keys=True,
                                        indent=2, allow_nan=False) + "\n")


def check_model(source, candidate):
    """Parameters on Intel macOS may differ by floating-point rounding from archived Linux."""
    require(source["state"] == candidate["state"] == "FITTED", "Baseline did not fit")
    require(source["fitted_with"] == candidate["fitted_with"], "Mismatched packages")
    require(source["model"]["components"] == candidate["model"]["components"], "Baseline component count differs")
    require(source["model"]["definitions"] == candidate["model"]["definitions"], "Different features")
    require(source["model"]["dimension"] == candidate["model"]["dimension"], "Different PCA dimension")
    require(len(source["candidates"]) == len(candidate["candidates"]), "Missing BIC candidate")
    parameter_errors = {}
    for key in ["basis", "center", "scale", "means", "variances", "weights", "lower", "upper", "explained"]:
        delta = float(np.max(np.abs(np.asarray(source["model"][key]) - candidate["model"][key])))
        parameter_errors[key] = delta
        require(delta < 1e-7, f"Baseline parameter {key} differs by {delta}")
    bic_errors = []
    for archived, fresh in zip(source["candidates"], candidate["candidates"]):
        require((archived["components"], archived["reason"]) == (fresh["components"], fresh["reason"]),
                "Different component-selection candidates")
        bic_errors.append(abs(archived["bic"] - fresh["bic"]))
        require(sorted(archived["counts"]) == sorted(fresh["counts"]), "Different BIC candidate counts")
    require(max(bic_errors) < 1e-6, "Candidate BIC deviates from archive")
    return dict(max_abs_parameter_difference=parameter_errors, max_abs_BIC_difference=max(bic_errors))


def reference_data(archive):
    receipt = read_json(FROZEN/"receipt.json")
    model_name = f"{TARGET}-{SPACE}.json"
    needed = [model_name, "assignments.csv.gz", "rank-reference.json", "field-split.json", "training-balance.csv"]
    for name in needed:
        require(sha(FROZEN/name) == receipt["artifacts"][name], f"Changed archive {name}")
    card = read_json(FROZEN/model_name)
    split = read_json(FROZEN/"field-split.json")
    excluded = set(split["excludes_check_CZI"])
    reference_sources = {czi for g in split["groups"] if g["target"] == TARGET for czi in g["reference"]}
    ranks = {(r["animal"],r["mode"]): np.array(r["values"]) for r in read_json(FROZEN/"rank-reference.json")["groups"]
             if r["target"] == TARGET and r["qualified"]}
    assignment_rows = [r for r in read_csv(FROZEN/"assignments.csv.gz") if r["target"] == TARGET and r["space"] == SPACE]
    signed = {r["key"]:r for r in assignment_rows}
    require(len(signed) == len(assignment_rows), "Duplicate NeuN objects")
    pool = []
    files = receipt["field_files"]
    visited = set()
    for rec in files:
        animal, field = rec["animal"], rec["scene"]
        fn = Path(animal)/(field + ".json.gz")
        candidates = [d/fn for d in (archive/"common/biology", archive/"extra-biology/BASE") if (d/fn).is_file()]
        require(len(candidates) == 1 and sha(candidates[0]) == rec["sha256"], f"Changed field {field}")
        with gzip.open(candidates[0],"rt") as f:
            data = json.load(f)
        for obj in data["channels"][TARGET]["objects"]:
            if not obj["core"]:
                continue
            key = obj["key"]
            r = signed[key]
            require(key not in visited and (r["animal"],r["field"],r["czi"]) == (animal, field, data["source_sha256"]),
                    "Nonunique or mismatched field binding")
            visited.add(key)
            if r["eligible"] != "True":
                continue
            mode = r["mode"]
            require(obj["complete"] and obj["q_net"] is not None and
                    obj["background"]["state"] == "OBSERVED" and obj["digital_endpoint_fraction"] == 0,
                    "Changed complete-object/signal eligibility")
            pop = ranks[animal,mode]
            q = obj["q_net"]
            rank = float(50 * (np.searchsorted(pop,q,"left")+np.searchsorted(pop,q,"right")) / len(pop))
            require(rank == float(r["rank"]), "Relative rank differs from archived")
            v = {k:obj[k] for k in ("volume_um3", "axis_ratio_L1_L2", "axis_ratio_L2_L3", "bbox_extent")}
            v["acquired_Z"] = len(obj["z"])
            require(v["acquired_Z"] == len(set(obj["z"])), "Repeated source Z")
            v[MARKER] = rank
            pool.append(dict(key=key, field_key=field, animal=animal, czi=r["czi"], mode=mode,
                             in_primary=r["strict"]=="True" and r["inner"]=="True",
                             reference=r["reference_source"]=="True", heldout=r["czi"] not in reference_sources|excluded,
                             archived=int(r["component"]) if r["component"] else None,
                             archived_reason=r["reason"] or None,
                             archived_confidence=float(r["confidence"]) if r["confidence"] else None, values=v))
    require(visited == set(signed) and len(files) == study_value('four_neun_z_ablation.l142c53'), "Incomplete cohort")
    strata = defaultdict(list)
    for row in pool:
        if row["in_primary"] and row["reference"]:
            strata[row["animal"]].append(row)
    n = min(map(len,strata.values()))
    fit = []
    for animal, rr in sorted(strata.items()):
        fit.extend(sorted(rr,key=lambda r:digest([study_value('four_neun_z_ablation.l150c50'),r["key"]]))[:n])
    require(sorted(o["key"] for o in fit) == card["fit"] and len(fit) == study_value('four_neun_z_ablation.l151c73')*n,
            "Training sample/order selection differs from archived")
    require(not {r["czi"] for r in fit} & excluded, "CHECK overlaps training")
    return receipt, card, pool, fit


def fit_model(module_path, variant, fit):
    spec = importlib.util.spec_from_file_location("czi_route.paper_neun_feature_model", module_path)
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    engine.SIGNAL = (MARKER, "percentile_0_100", "identity", 1.)
    if variant == "no_z":
        engine.DEFINITIONS = tuple(d for d in engine.DEFINITIONS if d[0] != "acquired_Z")
    elif variant == "xy_only":
        engine.DEFINITIONS = XY
    model_mode = engine.MORPH if variant == "xy_only" else engine.JOINT
    result = engine.fit(fit, model_mode)
    require(result["state"] == "FITTED", f"No fitted model for {variant}")
    return engine, result


def profile_centers(variant, assignments, fit_keys, k):
    out = []
    size_feature = "max_xy_area_um2" if variant == "xy_only" else "volume_um3"
    for component in range(k):
        rows = [r for r in assignments if r["key"] in fit_keys and r["component"] == component]
        center = dict(variant=variant, component=component, n=len(rows), mice=len({r["animal"] for r in rows}),
                      fields=len({r["field_key"] for r in rows}), czi=len({r["czi"] for r in rows}))
        for feature in ("volume_um3","max_xy_area_um2","xy_axis_ratio","acquired_Z",MARKER):
            center[feature] = median([r["values"][feature] for r in rows]) if rows else None
        out.append(center)
    supported = [r for r in out if r["n"] > 0]
    highest = max((r[size_feature] for r in supported), default=None)
    maxima = [r["component"] for r in supported if r[size_feature] == highest]
    # One component alone cannot establish a distinct large profile. Avoid forced mapping on ties.
    large = maxima[0] if len(supported) > 1 and len(maxima) == 1 else None
    for r in out:
        r["size_feature"] = size_feature
        r["largest_on_train"] = int(r["component"] == large)
    return out, large


def exploratory_xy_pair(objects, centers):
    """Describe the two upper-area components separately and together after inspecting their train centers."""
    ordered = sorted((c for c in centers if c["variant"] == "xy_only" and c["n"]),
                     key=lambda c: c["max_xy_area_um2"], reverse=True)
    require(len(ordered) >= 2, "XY sensitivity requires at least two supported components")
    first, second = (str(c["component"]) for c in ordered[:2])
    groupings = [("largest", [first]), ("second_largest", [second]), ("union", [first, second])]
    rows = []
    for animal, week in WEEKS.items():
        for domain in ("all", "heldout_noncheck"):
            for depth in ("all", "4"):
                sample = [r for r in objects if r["animal"] == animal and str(r["strict_inner"]) == "1"
                          and (domain == "all" or str(r["heldout_noncheck_czi"]) == "1")
                          and (depth == "all" or str(r["acquired_z"]) == "4")]
                old = [r for r in sample if str(r["baseline"]) == "2"]
                for group_name, components in groupings:
                    new = [r for r in sample if str(r["xy_only"]) in components]
                    shared = [r for r in new if str(r["baseline"]) == "2"]
                    rows.append(dict(week=week, animal=animal, domain=domain, depth=depth,
                                     component_set=group_name, components="+".join(components),
                                     eligible=len(sample), old_large=len(old), new_large=len(new),
                                     overlap=len(shared), retention=len(shared)/len(old) if old else None,
                                     purity=len(shared)/len(new) if new else None,
                                     old_czi=len({r["czi"] for r in old}),
                                     new_czi=len({r["czi"] for r in new}),
                                     overlap_czi=len({r["czi"] for r in shared})))
    return rows


def generate(args):
    sys.path.insert(0, str(args.compass))
    from czi_route import experiment_cluster_model as cm
    receipt, card, pool, fit = reference_data(args.archive)
    compiled = Path(cm.__file__)
    require(sha(compiled) == receipt["common_source"] == card["implementation"], "COMPASS operator mismatch")
    require(all(version(k)==v for k,v in card["result"]["fitted_with"].items()), "Install archived numpy, scipy and sklearn versions")
    fit_keys = {r["key"] for r in fit}
    engine, base = fit_model(compiled,"baseline",fit)
    comparison = check_model(card["result"],base)
    frozen_predictions = engine.assign(base["model"],pool)
    errors = [abs(r["confidence"]-r["archived_confidence"]) for r in frozen_predictions if r["confidence"] is not None]
    require(all(r["component"] == r["archived"] and r["reason"] == r["archived_reason"] for r in frozen_predictions),
            "Replayed baseline assignments differ")
    require(max(errors) < 1e-7, "Different assignment probabilities")
    comparison.update(assignments_and_reasons_reproduced=len(pool), maximum_abs_confidence_difference=max(errors))
    print("Baseline replay", comparison, flush=True)
    if args.baseline_only:
        return
    xy_receipt = read_json(args.xy.parent/"receipt.json")
    require(sha(args.xy) == xy_receipt["outputs"][args.xy.name], "XY receipt differs")
    xy_rows = read_csv(args.xy)
    xy = {r["key"]:r for r in xy_rows}
    require(len(xy) == len(xy_rows) and all(r["key"] in xy for r in pool), "XY keys missing or duplicated")
    for o in pool:
        r=xy[o["key"]]
        require((r["animal"],r["field"],int(r["acquired_z"])) == (o["animal"],o["field_key"],o["values"]["acquired_Z"]),
                "XY inputs on wrong masks")
        for name in (f[0] for f in XY):
            val = float(r[name])
            require(np.isfinite(val) and val>0, f"Missing XY feature {name}")
            o["values"][name]=val
    OUTPUT.mkdir(exist_ok=True, parents=True)
    zoo = {}; all_centers = []; model_rows = []; summaries = []; transitions = []
    objects = {r["key"]:dict(key=r["key"], week=WEEKS[r["animal"]], animal=r["animal"],
                             field=r["field_key"], czi=r["czi"], mode=r["mode"],
                             acquired_z=r["values"]["acquired_Z"], strict_inner=int(r["in_primary"]),
                             train=int(r["key"] in fit_keys), heldout_noncheck_czi=int(r["heldout"]),
                             baseline=r["archived"] if r["archived"] is not None else "") for r in pool}
    for variant in ("baseline", "no_z", "xy_only"):
        if variant == "baseline":
            eng, result = engine, base
        else:
            eng, result = fit_model(compiled, variant, fit)
        assignments = eng.assign(result["model"], pool)
        k = result["model"]["components"]
        centers, large = profile_centers(variant, assignments, fit_keys, k)
        if variant == "baseline":
            require(large == 2, "Frozen large profile not identified on training data")
        zoo[variant] = dict(large_component=large, size_definition=centers[0]["size_feature"],
                            training_components=centers, result=result)
        all_centers.extend(centers)
        for c in result["candidates"]:
            model_rows.append(dict(variant=variant,k=c["components"],bic=c["bic"],failure=c["reason"] or "",
                                   selected=int(k==c["components"])))
        for r in assignments:
            obj = objects[r["key"]]
            obj[variant] = "" if r["component"] is None else r["component"]
            obj[variant+"_reason"] = r["reason"] or ""
            obj[variant+"_confidence"] = r["confidence"]
        for animal,week in WEEKS.items():
            for domain in ("all","heldout_noncheck"):
                for depth in ("all","4"):
                    sample=[r for r in assignments if r["animal"]==animal and r["in_primary"]
                            and (domain=="all" or r["heldout"])
                            and (depth=="all" or r["values"]["acquired_Z"]==study_value('four_neun_z_ablation.l287c76'))]
                    old=sum(r["archived"]==2 for r in sample)
                    new=[r for r in sample if large is not None and r["component"]==large]
                    shared=[r for r in new if r["archived"]==2]
                    info=dict(week=week,animal=animal,variant=variant,domain=domain,depth=depth)
                    summaries.append(dict(**info,eligible=len(sample),assigned=sum(r["component"] is not None for r in sample),
                             old_large=old,new_large=len(new),overlap=len(shared),retention=len(shared)/old if old and large is not None else None,
                             purity=len(shared)/len(new) if new else None, large_component=large, components=k,
                             fields=len({r["field_key"] for r in sample}),czi=len({r["czi"] for r in sample}),
                             old_czi=len({r["czi"] for r in sample if r["archived"]==2}),
                             new_czi=len({r["czi"] for r in new}),overlap_czi=len({r["czi"] for r in shared})))
                    transitions_count=Counter((r["archived"],r["component"]) for r in sample)
                    for initial in (0,1,2,None):
                        for final in (*range(k),None):
                            transitions.append(dict(**info,old_component="unassigned" if initial is None else initial,
                                            new_component="unassigned" if final is None else final,n=transitions_count[initial,final]))
                    require(sum(transitions_count.values())==len(sample), "Transition denominator")
        print(variant, "components", k, "largest",large,flush=True)
    save_csv("animal.csv",summaries)
    save_csv("transitions.csv",transitions)
    save_csv("training_centers.csv",all_centers)
    save_csv("model_selection.csv",model_rows)
    save_csv("assignments.csv",sorted(objects.values(),key=lambda o:(o["week"],o["field"],o["key"])))
    save_csv("exploratory_xy_pair.csv", exploratory_xy_pair(objects.values(), all_centers))
    save_json("models.json",zoo)
    artifacts=["animal.csv","transitions.csv","training_centers.csv","model_selection.csv","assignments.csv",
               "models.json","exploratory_xy_pair.csv"]
    save_json("receipt.json",dict(versions=card["result"]["fitted_with"],compass_source_path=str(compiled),
              compass_source_sha256=sha(compiled),operator_sha256=sha(Path(__file__)),
              frozen_receipt_sha256=sha(FROZEN/"receipt.json"),frozen_card=card["id"],cohort=study_value('four_neun_z_ablation.l316c93'),
              field_file_list_sha256=digest(receipt["field_files"]),reference_split_sha256=card["field_split"],
              xy_input=str(args.xy),xy_input_sha256=sha(args.xy),training_count=len(fit),training_key_sha256=digest(sorted(fit_keys)),
              baseline_replay=comparison,eligibility="frozen complete NeuN joint-ranked objects in all models; summaries on strict inner P10",
              large_rule="Among >=2 components with confident training assignments, unique largest median volume for baseline/no_z or maximum XY section area for XY-only. Never use test objects to map components.",
              exploratory_xy_pair="Retrospective sensitivity after inspecting training medians of area and aspect ratio. Compare each of the two highest-area XY components and their union. Keep original single-component mapping unchanged.",
              heldout="Exclude every CZI in the frozen NeuN reference groups and all CHECK CZI; same previously represented four mice.",
              outputs={name:sha(OUTPUT/name) for name in artifacts}))


if __name__ == "__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive",type=Path,default=ARCHIVE)
    p.add_argument("--compass",type=Path,default=DEFAULT_COMPASS)
    p.add_argument("--xy",type=Path,default=TABLES/"four_neun_xy_sections/objects.csv.gz")
    p.add_argument("--baseline-only",action="store_true")
    generate(p.parse_args())
