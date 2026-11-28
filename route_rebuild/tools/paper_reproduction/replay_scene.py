"""Replay one registered acquired XY scene with COMPASS, then verify native photometry."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import time


def read(path):
    return json.loads(Path(path).read_bytes())


def checked(path, expected):
    path = Path(path)
    with path.open("rb") as handle:
        digest = hashlib.sha256()
        for block in iter(lambda: handle.read(2**20), b""):
            digest.update(block)
    if digest.hexdigest() != expected:
        raise ValueError(f"Input checksum mismatch: {path.name}")
    return path


def same(value, expected, description):
    if value != expected:
        raise ValueError(f"Replay mismatch: {description}")


def native_stack(path, case):
    import numpy as np
    from aicspylibczi import CziFile
    from czi_route.geometry import area_resample
    from czi_route.training_plan import explicit_normalization
    image = CziFile(str(path))
    planes = []
    for z in case["source_z"]:
        pixels, axes = image.read_image(**case["selectors"], C=case["channel"], Z=z)
        same([a for a, n in axes if n > 1], ["Y", "X"], "CZI dimensions")
        same(str(pixels.dtype), "uint16", "native type")
        planes.append(pixels.squeeze())
    signals = area_resample(np.stack(planes), tuple(case["shape_yx"])).astype("float32")
    limits = np.percentile(signals.astype("float64"), [1, 99.8], method="linear").tolist()
    same(limits, case["normalization"]["limits"], "normalization limits")
    same(case["normalization"]["source_Z_for_normalization"], case["source_z"], "normalization Z")
    return signals, explicit_normalization(signals, *limits, clip=True)


def assemble(xy, case, reference, boundary):
    import numpy as np
    from czi_route import xy_volume_graph as graph, xy_volume_input, xy_volume_profiles
    z = case["source_z"]
    core = [z.index(i) for i in case["core_z"]]
    grid = xy_volume_input.grid(list(xy.shape), z, case["spacing"], core)
    params = xy_volume_profiles.profile("G0", case["spacing"], environment="REAL")["parameters"]
    same([params, xy_volume_profiles.RECIPE_SHA], [reference["parameters"], reference["recipe_sha256"]], "G0 recipe")
    nodes, index = graph.components(xy, grid)
    edges = graph.candidates(nodes, index, params, boundary)
    solution = graph.pairwise(nodes, edges, params, boundary)
    same(solution["state"], "COMPLETE", "assembly completion")
    volume, _ = graph.assign(nodes, index, edges, solution)
    same(bool(np.array_equal(volume > 0, xy > 0)), True, "foreground preservation")
    return volume, core


def common_count(labels, case, guard):
    import numpy as np
    from czi_route.analysis_field_geometry import Channel, prepare
    from czi_route.core import TARGETS
    from czi_route.experiment_check_density import _acquired_grid
    from czi_route.measurement_guard import point_inside
    support = np.ones(labels.shape, bool)
    grid = _acquired_grid(dict(shape_zyx=list(labels.shape), source_z=case["core_z"],
                               spacing_zyx_um=case["spacing"]))
    channels = {}
    for target in TARGETS:
        native = dict(registration="VERIFIED_SAME_SOURCE_SCENE_AXES",
                      spacing_zyx_um=case["native_pitch"][target], coordinate_error_xyz_um=[0., 0., 0.])
        unit = dict(project_id=case["animal"], scene_id=case["scene"], target=target,
                    unit_key=case["case"]+"-"+target, grid=grid, native=native)
        channels[target] = Channel(unit, support, labels if target == case["target"] else np.zeros_like(labels))
    prepared = prepare(channels, guard)
    same(prepared.registered, True, "channel registration")
    frames = [item["frame"] for item in prepared.guards.values()]
    lo = np.max([f["lower_xyz_um"] for f in frames], axis=0)
    hi = np.min([f["upper_xyz_um"] for f in frames], axis=0)
    frame = dict(lower_xyz_um=lo.tolist(), upper_xyz_um=hi.tolist(), empty=bool(np.any(hi <= lo)))
    ids = [row["id"] for row in prepared.records[case["target"]]
           if row["guard"]["eligible"] is True and point_inside(row["context"]["anchor_xyz_um"], frame)]
    return ids, float(np.prod(np.maximum(hi-lo, 0)))


def replay(descriptor, output, profile_file, qualification_dir, mounts=None):
    import numpy as np
    from czi_route.core import atomic_json
    from czi_route import xy_backend, xy_protocol, learning_check_metrics
    from czi_route.server import qualification, resources
    case = read(descriptor)
    same(case["schema"], "compass.paper-scene/1", "descriptor")
    refs = mounts or {}
    assets = {key: checked(refs.get(key, descriptor.parent / record["file"]), record["sha256"])
              for key, record in case["assets"].items()}
    expected = read(assets["result"])
    same(expected["logical"], case["logical"], "archived branch")
    same(qualification.code_identity(), case["runtime_source"], "historical COMPASS numerical source")
    same(xy_protocol.PROFILE, case["inference_profile"], "XY inference protocol")
    profile = read(profile_file)
    os.environ.update(CUDA_VISIBLE_DEVICES=profile["gpu_uuid"], CUBLAS_WORKSPACE_CONFIG=":4096:8")
    qualification.require_qualification(qualification_dir, profile, "CHECK_XY_2D")
    if output.exists() and any(output.iterdir()):
        raise ValueError("An empty output directory is required for fresh inference")
    output.mkdir(parents=True, exist_ok=True)
    lease, _ = resources.admit(output, profile, "CHECK_XY_2D")
    cutoff = time.monotonic() + case["time_budget_seconds"]
    def boundary():
        if time.monotonic() >= cutoff or (output/"PAUSE").exists():
            raise InterruptedError("Stopped at a plane or graph boundary")
    try:
        runtime = qualification.runtime_inventory(profile)
        signal, image = native_stack(assets["czi"], case)
        with np.load(assets["arrays"], allow_pickle=False) as archive:
            target = case["target"]
            same(bool(np.array_equal(image, archive["RAW_"+target])), True, "normalized CZI")
            gt, support = archive["GT_"+target], archive["SUPPORT_"+target]
        dataset = output/"inference"
        dataset.mkdir()
        atomic_json(dataset/"dataset.json", dict(targets={}, sources=[], input_sha256=case["assets"]["arrays"]["sha256"]))
        backend = xy_backend.FullBackend(assets["base"], dataset, target, runtime, profile=profile, boundary=boundary)
        try:
            backend.open_weights(assets["weights"], case["assets"]["weights"]["sha256"])
            xy = backend.prediction(image, output/"planes", dict(case=case["case"], kind="RAW",
                                    input=case["assets"]["arrays"]["sha256"]), source_z=case["source_z"], capture_logits=False)
        finally:
            backend.close()
        volume, core = assemble(xy, case, expected["assembly"], boundary)
        with np.load(assets["masks"], allow_pickle=False) as old:
            same(old["source_Z"].tolist(), case["source_z"], "mask Z")
            same(old["core_Z"].tolist(), case["core_z"], "mask CORE")
            xy_delta = int(np.count_nonzero(xy != old["XY"]))
            volume_delta = int(np.count_nonzero(volume != old["labels3D"]))
            old_core = old["labels3D"][core]
        same([xy_delta, volume_delta], [0, 0], "mask voxels and IDs")
        scores = learning_check_metrics.evaluate(gt, volume[core], support, case["spacing"], "CHECK_3D")
        same(scores, expected["metric_3d"], "3D CHECK metrics")
        ids, v = common_count(volume[core], case, read(assets["guard"]))
        p = expected["P10"]
        same([sorted(ids), len(ids), v], [sorted(p["prediction"]["IDs"]), p["N_prediction"], p["V_um3"]], "P10 IDs/count/volume")
        rows = []
        raw = signal[core]
        labels = volume[core]
        for label in sorted(int(x) for x in np.unique(labels) if x):
            voxels = labels == label
            observed = raw[voxels]
            total = float(observed.sum(dtype=np.float64))
            same(total, float(raw[old_core == label].sum(dtype=np.float64)), "label native signal")
            rows.append((label, int(voxels.sum()), total, total / int(voxels.sum())))
        with (output/"native-objects.csv").open("w", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(("label", "voxels", "native_ADU_sum", "native_ADU_mean"))
            writer.writerows(rows)
        np.savez_compressed(output/"masks.npz", XY=xy, labels3D=volume, source_Z=case["source_z"], core_Z=case["core_z"])
        result = dict(schema="compass.paper-scene-result/1", case=case["case"], target=target,
                      input_sha256={k:r["sha256"] for k,r in case["assets"].items()}, runtime=runtime,
                      mask_XY_mismatched_voxels=xy_delta, mask_3D_mismatched_voxels=volume_delta,
                      p10_predicted=len(ids), p10_ref=p["N_GT"], p10_volume_um3=v, AP50=scores["AP50"], AP75=scores["AP75"],
                      native_core_mean_ADU=float(raw.mean(dtype=np.float64)), labelled_native_ADU_sum=sum(r[2] for r in rows),
                      labelled_core_voxels=sum(r[1] for r in rows), core_labels=len(rows), reference_status=expected["reference_status"])
        if "expected_measurements" in case:
            same({k:result[k] for k in case["expected_measurements"]}, case["expected_measurements"], "release measurement receipt")
        atomic_json(output/"result.json", result)
        print(json.dumps({k:v for k,v in result.items() if k not in {"runtime","input_sha256"}}), flush=True)
    finally:
        lease.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("descriptor","output","profile","qualification"):
        parser.add_argument("--"+name, required=True, type=Path)
    parser.add_argument("--mounts", type=Path, help="Optional local JSON mapping input names to file paths")
    args = parser.parse_args()
    replay(args.descriptor, args.output, args.profile, args.qualification, read(args.mounts) if args.mounts else None)
