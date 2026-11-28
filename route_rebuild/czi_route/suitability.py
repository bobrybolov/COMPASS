"""New FULL8 measurement adapter and native-intensity object descriptors."""
from __future__ import annotations

import hashlib
import importlib.metadata
from pathlib import Path

import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree
from skimage.measure import find_contours

from .core import MODEL_SHA256, RouteError, TARGETS, file_hash, identity
from .czi import read_scene
from .geometry import area_resample, map_labels
from .rating import stability_from_masks
from .windowing import haar_noise
from . import compact_nomination as nominations


def native_components(image, object_mask, other_compact_objects, spacing_yx, sigma):
    """B contour bands and C physical ring; unavailable evidence stays null."""
    sy, sx = spacing_yx
    reasons, result = {}, {"B": None, "C": None}
    if not object_mask.any():
        return {**result, "reasons": {"B": "NO_NATIVE_OBJECT_SUPPORT", "C": "NO_NATIVE_OBJECT_SUPPORT"}}
    physical = np.asarray([sy, sx])
    contours = find_contours(np.pad(object_mask.astype(float), 1), 0.5)
    contour_points, segment_ids, offset = [], [], 0
    for contour in contours:
        points = (contour - 1) * physical
        distances = np.r_[0, np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
        if len(points) > 1:
            contour_points.append(points)
            ids = np.floor(distances).astype(int)  # fixed 1 µm segments
            segment_ids.append(ids + offset)
            offset += int(ids.max()) + 1
    if not contour_points:
        return {**result, "reasons": {"B": "CONTOUR_UNAVAILABLE", "C": "CONTOUR_UNAVAILABLE"}}
    points = np.concatenate(contour_points)
    segments = np.concatenate(segment_ids)
    tree = cKDTree(points)
    y_indices, x_indices = np.indices(image.shape)
    distances, nearest = tree.query(np.column_stack((y_indices.ravel() * sy, x_indices.ravel() * sx)))
    distances = distances.reshape(image.shape)
    nearest_segments = segments[nearest].reshape(image.shape)
    usable, supported = 0, 0
    if sigma is not None and np.isfinite(sigma) and sigma > 0:
        for segment in range(offset):
            band = (distances <= 0.5) & (nearest_segments == segment)
            inner = image[band & object_mask]
            outer = image[band & ~object_mask]
            if len(inner) >= 4 and len(outer) >= 4:
                usable += 1
                supported += int(float(np.median(inner)) - float(np.median(outer)) > 2 * sigma)
        if usable and usable / max(offset, 1) >= 0.5:
            result["B"] = supported / usable
        else:
            reasons["B"] = "INSUFFICIENT_USABLE_BOUNDARY"
    else:
        reasons["B"] = "NO_POSITIVE_NATIVE_NOISE_ESTIMATE"
    diameter = 2 * np.sqrt(np.count_nonzero(object_mask) * sx * sy / np.pi)
    nominal = ~object_mask & (distances >= 0.1 * diameter) & (distances <= 0.4 * diameter)
    if other_compact_objects is None:
        reasons["C"] = "COMPACT_NOMINATION_EXCLUSIONS_UNAVAILABLE"
        ring = np.zeros_like(nominal)
    else:
        ring = nominal & ~other_compact_objects & np.isfinite(image)
        count = int(np.count_nonzero(ring))
        coverage = count / max(int(np.count_nonzero(nominal)), 1)
        if count < 64 or coverage < 0.25:
            reasons["C"] = "INSUFFICIENT_RING_COVERAGE"
        else:
            median = float(np.median(image[ring]))
            spread = 1.4826 * float(np.median(np.abs(image[ring].astype(float) - median)))
            if spread <= 0:
                reasons["C"] = "ZERO_RING_MAD"
            else:
                contrast = max((float(np.median(image[object_mask])) - median) / spread, 0)
                result["C"] = contrast / (contrast + 3)
    result.update(reasons=reasons, boundary_segments=offset, usable_boundary_segments=usable,
                  ring_pixels=int(np.count_nonzero(ring)), nominal_ring_pixels=int(np.count_nonzero(nominal)),
                  native_sigma=sigma, physical_spacing_yx_um=[sy, sx])
    return result


def _parameter_fingerprint(model):
    digest = hashlib.sha256()
    for name, tensor in sorted(model.net.state_dict().items()):
        array = tensor.detach().cpu().contiguous().numpy()
        digest.update(name.encode())
        digest.update(str(array.dtype).encode())
        digest.update(str(array.shape).encode())
        digest.update(array.tobytes())
    return digest.hexdigest()


def load_cellpose_checkpoint(checkpoint):
    import torch
    from cellpose import models
    if importlib.metadata.version("cellpose") != "4.2.1.1":
        raise RouteError("CELLPOSE_VERSION_MISMATCH", "Нужна Cellpose 4.2.1.1.")
    weights = Path(checkpoint).expanduser().resolve(strict=True)
    if file_hash(weights) != MODEL_SHA256:
        raise RouteError("CELLPOSE_WEIGHTS_MISMATCH", "Фактические веса не совпадают с закреплённым cpsam_v2.")
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    model = models.CellposeModel(gpu=False, pretrained_model=str(weights), device=torch.device("cpu"), use_bfloat16=False)
    resolved = getattr(model, "pretrained_model", None)
    if not resolved or Path(resolved).resolve() != weights:
        raise RouteError("ACTUAL_WEIGHT_PATH_UNCONFIRMED", "Модель не подтвердила фактический путь весов.")
    model.net.float()
    parameter_hash = _parameter_fingerprint(model)
    return model, parameter_hash


def infer_plane(model, image, settings, probability=None):
    if image.ndim!=2 or not np.isfinite(image).all() or image.min()<0 or image.max()>1:
        raise RouteError("MODEL_INPUT_NOT_NORMALIZED", "Нужна конечная YX плоскость с явно закреплённой нормализацией [0,1].")
    input_ = np.stack((image, np.zeros_like(image), np.zeros_like(image)), axis=-1)
    masks, flows, _ = model.eval(input_, batch_size=int(getattr(model,'_compass_tile_batch',1)), resample=True, channels=[0, 0],
        channel_axis=-1, normalize=False, rescale=1.0, diameter=None,
        flow_threshold=float(settings["flow_threshold"]),
        cellprob_threshold=float(settings["cellprob_threshold"] if probability is None else probability),
        min_size=-1, max_size_fraction=1.0, niter=int(settings["dynamics_iterations"]),
        augment=False, do_3D=False, stitch_threshold=0.0)
    return np.asarray(masks,dtype=np.uint32),flows


def measure_scene(request, directory: Path, progress=None, *, model_loader=None, plane_hook=None,
                  allow_unscorable=False, scene_reader=None, boundary=lambda: None):
    from .scoring_requirements import load_nominations
    nomination_volumes = load_nominations(request['profile'], request['scene'])
    requested_profile_hash = identity(request["profile"])
    profile = nominations.resolve_profile(request["profile"])
    if profile.get("schema") != "czi-route.scoring-profile/1" or set(profile.get("targets", {})) != set(TARGETS):
        raise RouteError("FROZEN_SCORING_PROFILE_REQUIRED", "Нужен замороженный профиль трёх target.")
    if profile.get("probe_set") != "FULL8":
        raise RouteError("REDUCED_PROBES_NOT_QUALIFIED", "Новая реализация использует полный FULL8; сокращённые пробы требуют собственной квалификации.")
    import torch
    from cellpose import dynamics
    boundary()
    model, parameter_hash = (model_loader or load_cellpose_checkpoint)(request["checkpoint"])
    scene = request["scene"]
    arrays = (scene_reader or read_scene)(request["file"], scene, progress=progress)
    sx, sy, _ = scene["spacing_xyz_um"]
    output, prelabels, unscorable, nomination_files = [], {}, {}, set()
    total = 3 * len(scene["source_z"]) * 7
    completed = 0
    for target in TARGETS:
        boundary()
        settings = profile["targets"][target]
        required = {"working_spacing_um", "cellprob_threshold", "flow_threshold", "dynamics_iterations", "profile_id"}
        if not required.issubset(settings):
            raise RouteError("SCORING_PARAMETERS_MISSING", "Профиль не фиксирует все параметры baseline.", target=target)
        pitch = float(settings["working_spacing_um"])
        grid_pitch = (max(sy, pitch), max(sx, pitch))
        native = arrays[target]
        if native.shape != (len(scene['source_z']), *scene['shape_yx']) or not np.isfinite(native).all():
            raise RouteError("NATIVE_SCORING_ROSTER", "Нативный ZYX-стек не совпал с приобретённым Z.", target=target)
        h, w = native.shape[-2:]
        shape = (max(2, int(round(h * sy / grid_pitch[0]))), max(2, int(round(w * sx / grid_pitch[1]))))
        low, high = np.percentile(native.astype(np.float64), [1, 99.8], method="linear")
        if high <= low:
            if not allow_unscorable:
                raise RouteError("NOT_SCORABLE", "Нулевой диапазон нормализации целого канала.", target=target)
            unscorable[target]='ZERO_NATIVE_NORMALIZATION_RANGE'
            output.append(dict(scene_key=scene['id'],source_sha256=scene['source_sha256'],target=target,
                profile_id=settings['profile_id'],model_sha256=MODEL_SHA256,candidate_hash=None,
                probe_profile_hash=identity({'profile':profile,'target':target}),expected_z=scene['source_z'],
                core_source_z=(request.get('window') or {}).get('source_z',[]),planes=[],
                actual_parameter_hash=parameter_hash,admission='PRELIMINARY_UNQUALIFIED',state='NOT_SCORABLE',reason=unscorable[target]))
            continue
        normalized = np.clip((native.astype(float) - low) / (high - low), 0, 1).astype(np.float32)
        alternate_low, alternate_high = np.percentile(native.astype(float), [0.5, 99.5], method="linear")
        if alternate_high <= alternate_low:
            raise RouteError("ALTERNATE_NORMALIZATION_DEGENERATE", "Вырожден альтернативный диапазон пробы.")
        alternate = np.clip((native.astype(float) - alternate_low) / (alternate_high - alternate_low), 0, 1).astype(np.float32)
        raw_noise = [haar_noise(plane)["sigma"] for plane in native]
        usable = [v for v in raw_noise if v is not None]
        pooled_noise = float(np.median(usable)) if usable else None
        baseline_volume = []
        planes = []
        external = nomination_volumes[target]
        if isinstance(external, dict):
            external = external['masks']  # Preserve the legacy explicit-mask numerical contract.

        def infer(image, probability=None):
            nonlocal completed
            boundary()
            masks, flows = infer_plane(model,image,settings,probability)
            completed += 1
            if progress:
                progress(completed, total, "FULL8 · " + target)
            return np.asarray(masks, dtype=np.uint32), flows

        for zi, z in enumerate(scene["source_z"]):
            boundary()
            image = area_resample(normalized[zi], shape)
            nomination = data = None
            if external is None:
                if progress:
                    progress(completed, total, "LoG · " + target)
                nomination, data = nominations.generate(image, (h, w), (sy, sx),
                    settings["compact_nomination_profile"], directory,
                    dict(scene_key=scene["id"], source_sha256=scene["source_sha256"], source_z=z,
                         native_plane_sha256=nominations.array_hash(native[zi]), normalization_bounds=[float(low), float(high)]),
                    boundary=boundary)
                nomination_files.update((nomination["file"], str(Path(nomination["file"]).with_suffix(".json"))))
            if plane_hook is not None:
                cached = plane_hook('READ', target, z)
                if cached is not None:
                    if nomination is not None and cached['plane'].get('compact_nomination') != nomination:
                        raise RouteError("COMPACT_NOMINATION_CACHE_STALE", "FULL8-кэш содержит другой расчёт номинаций.")
                    baseline_volume.append(cached['baseline'])
                    planes.append(cached['plane'])
                    continue
            baseline, flows = infer(image)
            baseline_volume.append(baseline)
            args = dict(niter=int(settings["dynamics_iterations"]), flow_threshold=float(settings["flow_threshold"]),
                        min_size=-1, max_size_fraction=1.0, do_3D=False, device=torch.device("cpu"))

            def threshold(probability):
                result = dynamics.compute_masks(np.asarray(flows[1]), np.asarray(flows[2]),
                                                cellprob_threshold=probability, **args)
                return np.asarray(result[0] if isinstance(result, tuple) else result, dtype=np.uint32)

            reconstructed = threshold(float(settings["cellprob_threshold"]))
            if not np.array_equal(reconstructed, baseline):
                raise RouteError("BASELINE_FLOW_REUSE_NOT_EQUIVALENT", "Проверка baseline masks не разрешила повторное использование flows.")
            rotated, _ = infer(np.rot90(image))
            reflected, _ = infer(image[:, ::-1])
            scaled = []
            for factor in (0.8, 1.2):
                altered_shape = tuple(max(2, int(np.floor(n * factor + 0.5))) for n in shape)
                mask, _ = infer(area_resample(image, altered_shape))
                scaled.append(map_labels(mask, shape)[0])
            alt, _ = infer(area_resample(alternate[zi], shape))
            smoothed, _ = infer(ndimage.gaussian_filter(image, (0.3 / (h * sy / shape[0]), 0.3 / (w * sx / shape[1])), mode="reflect", truncate=4))
            probes = [np.rot90(rotated, -1), reflected[:, ::-1], *scaled,
                      threshold(float(settings["cellprob_threshold"]) - 0.5),
                      threshold(float(settings["cellprob_threshold"]) + 0.5), alt, smoothed]
            stabilities = stability_from_masks(baseline, probes)
            native_labels, map_report = map_labels(baseline, (h, w))
            objects = []
            for object_id, stability in stabilities.items():
                boundary()
                raw_mask = native_labels == object_id
                other = ((external[zi] & ~raw_mask) if external is not None else
                         nominations.exclusions(data, native_labels, object_id, (sy, sx)))
                raw_components = native_components(native[zi], raw_mask, other, (sy, sx), raw_noise[zi] or pooled_noise)
                raw_components["compact_nomination_id"] = nomination["id"] if nomination else settings["compact_nomination_sha256"]
                objects.append({"id": object_id, "S": stability["S"], "D": stability["D"],
                                "B": raw_components["B"], "C": raw_components["C"],
                                "reasons": raw_components["reasons"], "stability": stability, "raw_measurements": raw_components})
            plane = {"source_z": z, "objects": objects, "roster_complete": True, "native_label_mapping": map_report}
            if nomination is not None:
                plane["compact_nomination"] = nomination
            planes.append(plane)
            if plane_hook is not None:
                plane_hook('WRITE', target, z, baseline=baseline, plane=plane)
        prelabels["labels_" + target] = np.stack([map_labels(p, (512, 512))[0] for p in baseline_volume])
        core = request.get("window", {}).get("source_z", []) if request.get("window") else []
        output.append({"scene_key": scene["id"], "source_sha256": scene["source_sha256"], "target": target,
                       "core_policy": "RAW_WINDOW_REAGGREGATION_OF_FROZEN_PLANE_SCORES",
                       "profile_id": settings["profile_id"], "model_sha256": MODEL_SHA256,
                       "candidate_hash": hashlib.sha256(np.stack(baseline_volume).tobytes()).hexdigest(),
                       "probe_profile_hash": identity({"profile": profile, "target": target}),
                       "compact_nomination_profile": settings.get("compact_nomination_profile"),
                       "expected_z": scene["source_z"], "core_source_z": core, "planes": planes,
                       "actual_parameter_hash": parameter_hash, "admission": "PRELIMINARY_UNQUALIFIED"})
    label_path = directory / "baseline_prelabels512.npz"
    np.savez_compressed(label_path, **prelabels)
    result = {"component_package": {"schema": "czi-route.components/1", "scenes": output,
                                   "profile_hash": identity(profile), "actual_parameter_hash": parameter_hash},
            "resolved_scoring_profile": profile, "requested_profile_hash": requested_profile_hash,
            "compact_nomination_root": str(Path(directory).resolve()),
            "compact_nomination_files": sorted(nomination_files),
            "prelabels": {"path": str(label_path), "sha256": file_hash(label_path), "source_z": scene["source_z"],
                           "model_sha256": MODEL_SHA256, "actual_parameter_hash": parameter_hash,
                           "profile_hash": identity(profile), "source_sha256": scene["source_sha256"],
                           "state": "FROZEN_BASELINE_UNREVIEWED_NOT_GT"}}
    if allow_unscorable:result['unscorable_targets']=unscorable
    return result
