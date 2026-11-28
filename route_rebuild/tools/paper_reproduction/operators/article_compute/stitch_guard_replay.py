"""Re-evaluate each recorded TRAIN assembly candidate against its two original G0 guards."""
from study_inputs import study_value
from pathlib import Path
import sys
import time

from czi_route import xy_volume_selection as selection
from czi_route.core import atomic_json, file_hash
from czi_route.remote_contracts import digest
from check_methods import ROOTS
from intake import checked, read
from common_run import boundary


def main(run):
    choices = []
    folds = []
    candidates = []
    recorded = read(run / "check-methods/report.json")
    bindings = {(v["animal"], v["target"]): v for v in recorded["choices"]}
    cfg = selection.P.RECIPE["calibration"]
    delta = cfg["AP75_max_regression_to_G0"]
    multiplier = cfg["topology_count_max_multiplier_to_G0"]
    additive = cfg["topology_count_max_additive_to_G0"]
    assert (delta, multiplier, additive) == (.02, 1.1, 1)
    for animal, directory in ROOTS.items():
        boundary(run)
        setfile = directory / "selected-set.json"
        frozen = selection.read_set(setfile)
        for target, entry in frozen["selected"].items():
            checked(setfile, bindings[animal, target]["selected_set_sha256"])
            path = checked(directory / entry["selection_file"], entry["selection_sha256"])
            report = selection.read_report(path)
            binding = report["binding"]
            assert report["CHECK_used"] is False and binding["target"] == target
            assert report["decision"] == selection.decision(report["methods"])
            assert report["winner"] == bindings[animal, target]["method"]
            sources = binding["sources"]
            assert len(sources) == len(set(sources)) == 2
            choices.append(dict(animal=animal, target=target, winner=report["winner"], sources=sources,
                                base_xy_manifest_sha256=binding["inputs"], gt_identity=binding["GT"],
                                frozen_profile_sha256=entry["profile_sha256"], report_sha256=file_hash(path),
                                policy_sha256=report["policy_sha256"], **{k:report["decision"][k] for k in
                                ("priority", "tied_methods", "tie_tolerance", "reason", "mean_AP50")}))
            for method, arm in report["methods"].items():
                for score in arm["results"]:
                    number = score["candidate"]
                    prefix = dict(animal=animal, target=target, method=method, candidate=number)
                    pcs = arm["candidate_plan"]["parameters"][number]
                    why = []
                    if score["errors"] or len(score["scores"]) != 2:
                        why.append("INCOMPLETE_TRAIN_EVALUATION")
                    else:
                        for i, (metric, g0) in enumerate(zip(score["scores"], arm["guards"])):
                            limits = dict(AP75=g0["AP75"]-delta, **{k:g0[k]*multiplier+additive for k in ("split","merge","count")})
                            fail = [k for k in limits if (metric[k] < limits[k] if k=="AP75" else metric[k] > limits[k])]
                            folds.append(dict(**prefix, train_index=i+1, train_scene=sources[i],
                                gt_identity=binding["GT"][i], base_xy_manifest_sha256=binding["inputs"][i],
                                **metric, **{"G0_"+k:v for k,v in g0.items()}, **{"limit_"+k:v for k,v in limits.items()},
                                failed=fail))
                            why.extend("TRAIN"+str(i+1)+"_"+k for k in fail)
                    assert (not why) == score["admitted"], (prefix, why)
                    candidates.append(dict(**prefix, admitted=score["admitted"], failed=why,
                        evaluation_errors=score["errors"], mean_AP50=score["mean_AP50"],
                        parameters_sha256=digest(pcs), method_best=arm["chosen"]==number,
                        project_winner=report["winner"]==method and arm["chosen"]==number))
    assert len(choices)==len(bindings)==study_value('stitch_guard_replay.l66c40')
    by_source={scene for row in choices for scene in row["sources"]}
    assert len(by_source)==study_value('stitch_guard_replay.l68c27')
    result=dict(schema="article.train-assembly-guards/1", source_operator_sha256=file_hash(Path(__file__)),
                selection_operator_sha256=file_hash(Path(selection.__file__)), policy_sha256=selection.POLICY_SHA,
                calibration_recipe_sha256=selection.P.RECIPE_SHA, CHECK_used=False,
                input="TWO_FROZEN_BASE_TRAIN_XY_AND_GT_PER_PROJECT_CHANNEL",
                scope="ARITHMETIC_REPLAY_OF_ALL_ARCHIVED_CANDIDATE_SCORES",
                bounds=dict(max_AP75_regression=delta, topology_multiplier=multiplier,topology_additive=additive),
                choices=choices, candidates=candidates, folds=folds, verified_choices=len(choices),
                evaluated_candidates=len(candidates), admitted=sum(r["admitted"] for r in candidates),
                complete_fold_rows=len(folds),utc=time.time())
    atomic_json(run / "check-methods/train-guard-replay.json", result)
    print("TRAIN guard replay",len(choices),len(candidates),len(folds),result["admitted"],flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
