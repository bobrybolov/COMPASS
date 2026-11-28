"""P05 image-only preparation; no annotation arrays enter this module."""
from __future__ import annotations

import math
import hashlib
from importlib.metadata import version
from pathlib import Path

import numpy as np
from scipy import ndimage

from .core import RouteError, TARGETS, check_cancel, finite, file_hash, identity
from .geometry import area_resample, physical_grid


def _mad(values):
    return float(np.median(np.abs(values - np.median(values))))


def describe(array, stage, source_z, core):
    values = np.asarray(array, dtype=np.float64)
    quantiles = np.percentile(values, [1, 20, 90, 99], method="linear")
    return {"stage": stage, "estimator": "EXTREMA_AND_LINEAR_QUANTILES_FLOAT64_V1", "units": "DECLARED_DIGITAL_ADU",
            "source_z": source_z, "core_source_z": core, "shape": list(array.shape), "dtype": str(array.dtype),
            "sha256": hashlib.sha256(memoryview(np.ascontiguousarray(array))).hexdigest(),
            "min": float(values.min()), "max": float(values.max()),
            **{f"P{p}": float(q) for p, q in zip([1, 20, 90, 99], quantiles)}}


def axis_support(length, kernel, *, include_folded=False):
    padding = kernel - 1 - ((length - 1) % kernel)
    left = (padding + 1) // 2
    hist_left = kernel // 2 + left
    rows = []
    for i in range(length):
        j = i + left
        block, u = divmod(j, kernel)
        alpha = (u + (0.5 if kernel % 2 == 0 else 0)) / kernel
        histograms = []
        for b, weight in ((block, 1-alpha), (block+1, alpha)):
            start = b*kernel-hist_left
            indices = np.arange(start, start+kernel)
            outside = int(np.count_nonzero((indices < 0) | (indices >= length)))
            row = {"source_offsets_halfopen": [start, start+kernel], "weight": weight,
                   "padding_occurrences": outside}
            if include_folded:
                folded = indices % (2*length)
                row["folded_source_indices"] = np.where(folded < length, folded, 2*length-1-folded).astype(int).tolist()
            histograms.append(row)
        rows.append({"source_index": i, "histograms": histograms,
                     "weighted_padding_fraction": sum(h["weight"]*h["padding_occurrences"]/kernel for h in histograms)})
    return {"length": length, "kernel": kernel, "padding_x": [left, padding-left],
            "histogram_padding": [hist_left, (kernel+1)//2+padding-left],
            "folding": "SYMMETRIC: j=i mod(2*n); j if j<n else 2*n-1-j",
            "rows": rows, "support_mean_padding_fraction": float(np.mean([r["weighted_padding_fraction"] for r in rows]))}


def admitted_image_noise(stack: np.ndarray, spacing_yx: tuple[float, float], core: list[int], cancel=None) -> dict:
    sy, sx = spacing_yx
    tile_y = max(4, 2 * math.ceil(8 / (2 * sy)))
    tile_x = max(4, 2 * math.ceil(8 / (2 * sx)))
    planes = []
    for z in core:
        check_cancel(cancel)
        plane = stack[z]
        smooth = ndimage.gaussian_filter(plane.astype(np.float32), (max(sx, sy) / sy, max(sx, sy) / sx), mode="reflect")
        gy, gx = np.gradient(smooth, sy, sx)
        gradients = np.hypot(gy, gx)
        patches = []
        for y in range(0, plane.shape[0] - tile_y + 1, tile_y):
            for x in range(0, plane.shape[1] - tile_x + 1, tile_x):
                patch = plane[y:y + tile_y, x:x + tile_x].astype(np.float64)
                endpoint_fraction = float(np.mean((patch == 0) | (patch == 65535)))
                hh = (patch[::2, ::2] - patch[1::2, ::2] - patch[::2, 1::2] + patch[1::2, 1::2]) / 2
                valid = ((patch[::2, ::2] > 0) & (patch[1::2, ::2] > 0) &
                         (patch[::2, 1::2] > 0) & (patch[1::2, 1::2] > 0) &
                         (patch[::2, ::2] < 65535) & (patch[1::2, ::2] < 65535) &
                         (patch[::2, 1::2] < 65535) & (patch[1::2, 1::2] < 65535))
                if endpoint_fraction > 0.1 or int(valid.sum()) < 4:
                    continue
                sigma = _mad(hh[valid]) / 0.6744897501960817
                correlations = []
                for axis in (0, 1):
                    first = np.take(hh, range(hh.shape[axis] - 1), axis=axis)
                    second = np.take(hh, range(1, hh.shape[axis]), axis=axis)
                    admitted = np.take(valid, range(valid.shape[axis] - 1), axis=axis) & np.take(valid, range(1, valid.shape[axis]), axis=axis)
                    a, b = first[admitted], second[admitted]
                    if len(a) >= 2 and np.std(a) > 0 and np.std(b) > 0:
                        correlations.append(float(np.corrcoef(a, b)[0, 1]))
                if not np.isfinite(sigma) or sigma <= 0 or not correlations or max(abs(c) for c in correlations) > 0.25:
                    continue
                patches.append({"y": y, "x": x, "sigma": sigma, "endpoint_fraction": endpoint_fraction,
                                "haar_count": int(valid.sum()),
                                "gradient": float(np.median(gradients[y:y + tile_y, x:x + tile_x])),
                                "quadrant": (int(y + tile_y / 2 >= plane.shape[0] / 2), int(x + tile_x / 2 >= plane.shape[1] / 2))})
        selected = sorted(patches, key=lambda p: (p["gradient"], p["y"], p["x"]))[:math.ceil(len(patches) / 2)]
        values = np.asarray([p["sigma"] for p in selected])
        eligible = (len(selected) >= 8 and len({p["quadrant"] for p in selected}) >= 3
                    and sum(p["haar_count"] for p in selected) >= 1024)
        ratio = None
        if eligible:
            ratio = float((np.percentile(values, 75) - np.percentile(values, 25)) / np.median(values))
            eligible = ratio <= 0.5
        planes.append({"z_index": z, "sigma": float(np.median(values)) if eligible else None,
                       "state": "ADMITTED_PROXY" if eligible else "NO_ADMITTED_NOISE", "iqr_ratio": ratio,
                       "patch_count": len(selected), "patches": selected})
    values = [p["sigma"] for p in planes if p["sigma"] is not None]
    admitted = bool(core) and len(values) / len(core) >= 0.8
    return {"sigma": float(np.median(values)) if admitted else None, "planes": planes,
            "state": "ADMITTED_OPERATIONAL_PROXY" if admitted else "NO_ADMITTED_NOISE",
            "core_coverage": len(values) / len(core) if core else 0, "tile_yx": [tile_y, tile_x],
            "stage": "CALIBRATED_NATIVE", "scientific_detector_calibration": False}


def prepare_images(stacks: dict[str, np.ndarray], scene: dict, window: dict, backends,
                   frozen_references: dict | None = None, cancel=None, progress=None,
                   *, checkpoint=None) -> tuple[dict, dict]:
    """The numerical route is unchanged; optional checkpoints wrap whole stages."""
    if set(stacks) != set(TARGETS):
        raise RouteError("CHANNEL_MAPPING_REQUIRED", "Подготовка требует трёх проверенных каналов.")
    if any(a.ndim != 3 or not np.isfinite(a).all() for a in stacks.values()):
        raise RouteError("INVALID_PREPARATION_IMAGE", "Нужны конечные наблюдаемые ZYX изображения.")
    if len({a.shape for a in stacks.values()}) != 1:
        raise RouteError("PREPARATION_CHANNEL_GEOMETRY", "Каналы должны иметь одну нативную геометрию.")
    sx, sy, dz = (finite(x, positive=True) for x in scene["spacing_xyz_um"])
    if abs(sx - sy) > max(1e-9, 1e-6 * max(sx, sy)):
        raise RouteError("SPITFIR_XY_GEOMETRY_UNSUPPORTED", "Закреплённый профиль требует согласованных квадратных native XY пикселей.")
    z_values = scene["source_z"]
    if (not z_values or z_values != list(range(z_values[0], z_values[0]+len(z_values)))
            or len(z_values) != next(iter(stacks.values())).shape[0]):
        raise RouteError("BLOCKED_NONUNIFORM_Z", "Подготовка требует непрерывные приобретённые Z.")
    if not set(window["source_z"]) <= set(z_values):
        raise RouteError("PREPARATION_CORE_OUTSIDE_SOURCE", "Core выходит за приобретённые Z.")
    core = [z_values.index(z) for z in window["source_z"]]
    if not core or core != list(range(core[0], core[0]+len(core))):
        raise RouteError("PREPARATION_CORE_NOT_CONTIGUOUS", "Core должен быть непрерывным.")
    refs = frozen_references or {}
    arrays, channel_records = {}, {}
    for ti, target in enumerate(TARGETS):
        name = ("AF488", "AF647", "DAPI")[ti]
        reference = refs.get(target)
        eligible = (reference is not None and reference.get("role") in {"TRAIN", "CALIBRATION"}
                    and reference.get("frozen") is True and reference.get("target") == target
                    and reference.get("source_stage") is not None and reference.get("sha256") is not None
                    and scene.get("acquisition_strata", {}).get(target) is not None
                    and reference.get("acquisition_stratum") == scene["acquisition_strata"][target])

        def stage(stage_id, produce):
            check_cancel(cancel)
            if checkpoint is not None:
                saved = checkpoint.load(target, stage_id)
                if saved is not None:
                    if progress:progress(0, 0, name+": проверенная стадия сохранена ранее · "+stage_id)
                    return saved
            result, parameters = produce()
            if checkpoint is not None:
                checkpoint.commit(target, stage_id, result, parameters)
            return result, parameters

        def calibrated():
            if progress:progress(0, 0, f"{name}: оценка нативного шума и подготовка SPITFIR")
            raw = stacks[target].astype(np.float32)
            record = {"calibration": "IDENTITY_NO_MATCHED_MEASURED_DARK_FLAT", "source_stage": "CALIBRATED_NATIVE"}
            record["descriptors"] = {"R": describe(raw, "R_CALIBRATED_NATIVE", z_values, window["source_z"])}
            record["noise"] = admitted_image_noise(raw, (sy, sx), core, cancel)
            return {"R": raw}, record
        saved, record = stage("CALIBRATED_NATIVE", calibrated)
        raw = saved["R"]
        noise = record["noise"]

        def spitfire():
            minimum, maximum = float(raw.min()), float(raw.max())
            amplitude = maximum - minimum
            coefficient = (0.75, 0.90, 0.675)[ti]
            regularization = min(0.02, coefficient * noise["sigma"] / amplitude) if noise["sigma"] is not None and amplitude > 0 else None
            if regularization is None or regularization < 2**-126:
                restored = raw.copy()
                record["spitfire"] = {"state": "IDENTITY", "reason": "NO_ADMITTED_NOISE_OR_CONSTANT_OR_UNDERFLOW", "lambda": regularization}
            else:
                restored = np.empty_like(raw)
                for z in range(len(raw)):
                    check_cancel(cancel)
                    normalized = (raw[z] - minimum) / amplitude
                    padded = np.pad(normalized, 6, mode="reflect").astype(np.float32)
                    result = backends.spitfire(padded, regularization, 0.9, 400)
                    if result.shape != padded.shape or not np.isfinite(result).all():
                        raise RouteError("ERROR_SPITFIR", "Авторское ядро вернуло некорректный результат.")
                    restored[z] = minimum + amplitude * result[6:-6, 6:-6]
                    if progress:progress(z + 1, len(raw), f"{name} · SPITFIR: приобретённый слой {z+1} / {len(raw)}")
                record["spitfire"] = {"state": "EXECUTED", "lambda": regularization, "rho": 0.9,
                                       "iterations": 400, "affine_min": minimum, "affine_amplitude": amplitude,
                                       "backend": backends.identity("spitfire"), "strict_convergence": "UNRESOLVED"}
            return {"D": restored}, record
        saved, record = stage("SPITFIR_NATIVE", spitfire)
        restored = saved["D"]

        def gaussian_xy():
            record["reference"] = {"state": "ELIGIBLE_FROZEN_SCALAR" if eligible else "NO_COMPATIBLE_FROZEN_REFERENCE",
                                   "input_hash": identity(reference) if reference else None,
                                   "reason": None if eligible else "ABSENT_OR_ROLE_STAGE_STRATUM_LINEAGE_NOT_ESTABLISHED"}
            sigma_um = 0.06 * finite(reference["D10_minor_um"], positive=True) if eligible else 0.5 * min(sx, sy)
            if eligible:
                for cap in ("wall_P10_um", "gap_P10_um"):
                    if reference.get(cap) is not None:
                        sigma_um = min(sigma_um, 0.2 * finite(reference[cap], positive=True))
            if progress:progress(0, 0, f"{name}: Gaussian XY и мягкая коррекция Z")
            gaussian = ndimage.gaussian_filter(restored, (0, sigma_um / sy, sigma_um / sx), mode="reflect", truncate=4.0)
            record["descriptors"].update(D=describe(restored, "D_SPITFIR", z_values, window["source_z"]),
                                         G=describe(gaussian, "G_GAUSSIAN_XY", z_values, window["source_z"]))
            record["gaussian"] = {"sigma_um": sigma_um, "basis": "ELIGIBLE_FROZEN_SCALAR" if eligible else "HALF_NATIVE_PIXEL_FALLBACK",
                                   "reference_hash": identity(reference) if eligible else None,
                                   "sigma_zyx_px": [0, sigma_um/sy, sigma_um/sx],
                                   "radius_yx_px": [math.floor(4*sigma_um/sy+.5), math.floor(4*sigma_um/sx+.5)],
                                   "thin_feature_safety": "NOT_ESTABLISHED"}
            return {"G": gaussian}, record
        saved, record = stage("GAUSSIAN_XY_NATIVE", gaussian_xy)
        gaussian = saved["G"]

        def soft_z():
            gain = np.ones(len(raw), dtype=np.float64)
            soft_detail = {"identity_reason": "NO_ADMITTED_NOISE_OR_INSUFFICIENT_CORE"}
            if noise["sigma"] is not None and len(core) >= 3:
                raw_span = np.asarray([np.percentile(raw[z].astype(np.float64), 90) - np.percentile(raw[z].astype(np.float64), 20) for z in core])
                span = np.asarray([np.percentile(gaussian[z].astype(np.float64), 90) - np.percentile(gaussian[z].astype(np.float64), 20) for z in core])
                residual = gaussian[core] - ndimage.gaussian_filter(gaussian[core], (0, 1, 1), mode="reflect")
                robust_noise = 1.4826 * _mad(residual.astype(np.float64))
                tau = 2**-20 * float(np.ptp(gaussian[core]))
                valid = (raw_span > 2 * noise["sigma"]) & (span > max(2 * robust_noise, tau))
                soft_detail = {"identity_reason": "INSUFFICIENT_VALID_SPANS", "valid_core": valid.tolist(),
                               "raw_span90_20": raw_span.tolist(), "gaussian_span90_20": span.tolist(),
                               "G_residual_noise": robust_noise, "G_numeric_floor": tau}
                if int(valid.sum()) >= max(3, len(core) // 2 + 1):
                    positions = np.arange(len(core))
                    log_spans = np.interp(positions, positions[valid], np.log(span[valid]))
                    smoothing = max(1.0, finite(reference["H75_um"], positive=True) / (2 * dz)) if eligible and reference.get("H75_um") is not None else 1.0
                    smoothed = ndimage.gaussian_filter1d(log_spans, smoothing, mode="nearest", truncate=4)
                    center = float(np.median(smoothed[valid]))
                    log_gain = np.zeros(len(raw), dtype=np.float64)
                    core_gain = np.zeros(len(core), dtype=np.float64)
                    core_gain[valid] = np.clip(0.5 * (center - smoothed[valid]), np.log(0.8), np.log(1.25))
                    log_gain[core] = core_gain
                    start, end = core[0], core[-1]
                    if start > 0:
                        log_gain[:start] = core_gain[0] * np.arange(start) / start
                    if end < len(raw) - 1:
                        log_gain[end + 1:] = core_gain[-1] * (len(raw) - 1 - np.arange(end + 1, len(raw))) / (len(raw) - 1 - end)
                    gain = np.exp(log_gain)
                    soft_detail.update(identity_reason=None, profile_sigma_layers=smoothing)
            working = (gaussian.astype(np.float64) * gain[:, None, None]).astype(np.float32)
            record["descriptors"]["W"] = describe(working, "W_WORKING_NATIVE", z_values, window["source_z"])
            record["soft_z"] = {"gains": gain.tolist(), **soft_detail, "state": "EXECUTED" if np.any(gain != 1) else "IDENTITY", "interpretation": "ROBUST_SPAN_ADJUSTMENT_NOT_OPTICAL_CALIBRATION"}
            return {"W": working}, record
        saved, record = stage("SOFT_Z_NATIVE", soft_z)
        working = saved["W"]

        def normalize():
            low, high = float(working.min()), float(working.max())
            normalized = np.zeros_like(working) if low == high else np.clip((working.astype(np.float64) - low) / (high - low), 0, 1).astype(np.float32)
            effective_bins = 128*(record["descriptors"]["W"]["P90"]-record["descriptors"]["W"]["P20"])/(high-low) if high>low else 0
            record["normalization_N"] = {"low": low, "high": high, "basis": "FULL_OBSERVED_WORKING_EXTREMA", "model_normalization": False,
                "W_below_L": int(np.count_nonzero(working<low)), "W_above_U": int(np.count_nonzero(working>high)),
                "W_at_L": int(np.count_nonzero(working==low)), "W_at_U": int(np.count_nonzero(working==high)),
                "N_at_zero": int(np.count_nonzero(normalized==0)), "N_at_one": int(np.count_nonzero(normalized==1)),
                "effective_robust_bins": effective_bins, "low_effective_robust_bin_support": effective_bins<2}
            return {"N": normalized}, record
        saved, record = stage("NORMALIZE_PRESENTATION_N", normalize)
        normalized = saved["N"]

        def mclahe():
            low, high = record["normalization_N"]["low"], record["normalization_N"]["high"]
            if low == high:
                equalized = np.zeros_like(working)
                presentation = np.zeros_like(working)
                record["mclahe"] = {"state": "IDENTITY_CONSTANT_NO_CALL"}
            else:
                d90 = 2 * finite(reference["D90_equivalent_um"], positive=True) if eligible and reference.get("D90_equivalent_um") else 0.0
                physical_window = max((24.0, 24.0, 12.0)[ti], d90)
                kz = 2 * math.ceil(finite(reference["H75_um"], positive=True) / dz) + 1 if eligible and reference.get("H75_um") else len(raw)
                kernel = (kz, max(2, math.ceil(physical_window / sy)), max(2, math.ceil(physical_window / sx)))
                hist_voxels = math.prod((math.ceil(n/k)+1)*k for n,k in zip(raw.shape,kernel))
                block_voxels = math.prod(math.ceil(n/k)*k for n,k in zip(raw.shape,kernel))
                estimated_peak_bytes = sum(a.nbytes for a in stacks.values()) + 12*raw.nbytes + 16*hist_voxels + 40*block_voxels
                if estimated_peak_bytes > 4*1024**3:
                    raise RouteError("PREPARATION_MEMORY_BUDGET", "Подготовка превышает бюджет памяти этого рабочего процесса.", estimated_peak_bytes=estimated_peak_bytes)
                if progress:progress(0, 0, f"{name}: изображение просмотра MCLAHE")
                equalized = backends.mclahe(normalized, kernel, 128, 3 / 128)
                if equalized.shape != normalized.shape or not np.isfinite(equalized).all() or equalized.min() < -1e-6 or equalized.max() > 1 + 1e-6:
                    raise RouteError("ERROR_MCLAHE", "Неконстантное изображение не прошло проверку авторского MCLAHE.")
                presentation = (0.4 * normalized + 0.6 * equalized).astype(np.float32)
                record["mclahe"] = {"state": "EXECUTED", "kernel_zyx": list(kernel), "bins": 128,
                                     "clip_limit": 3 / 128, "adaptive_histogram_range": False,
                                     "blend": 0.6, "backend": backends.identity("mclahe")}
                record["mclahe"]["actual_author_extrema_before_crop"] = dict(backends.mclahe_diagnostics)
                record["mclahe"]["estimated_peak_bytes"] = estimated_peak_bytes
                record["mclahe"]["kernel_center_extent_zyx_um"] = [(k-1)*d for k,d in zip(kernel,(dz,sy,sx))]
                record["mclahe"]["kernel_box_extent_zyx_um"] = [k*d for k,d in zip(kernel,(dz,sy,sx))]
                supports = [axis_support(n,k,include_folded=(axis==0)) for axis,(n,k) in enumerate(zip(raw.shape,kernel))]
                record["mclahe"]["axis_support_maps_zyx"] = supports
                record["mclahe"]["mean_weighted_padding_fraction"] = 1-math.prod(1-s["support_mean_padding_fraction"] for s in supports)
            return {"M": equalized, "V": presentation}, record
        saved, record = stage("MCLAHE_NATIVE_PRESENTATION", mclahe)
        presentation = saved["V"]

        def xy512():
            record["source_z"] = z_values
            return {"W512": area_resample(working), "V512": area_resample(presentation)}, record
        saved, record = stage("XY512", xy512)
        arrays["W_" + target], arrays["V_" + target] = saved["W512"], saved["V512"]
        channel_records[target] = record
        if progress:progress(ti + 1, 3, "Подготовка W/V512")
    geometry = physical_grid(tuple(next(iter(stacks.values())).shape[1:]), (sy, sx))
    # The exact manifest still addresses one scene. This additional pin
    # identifies the preparation conditions that can recur on another scene.
    recipe=dict(method='P05/3.0',operators={name:file_hash(Path(__file__).with_name(name))
        for name in ('preparation.py','geometry.py')},libraries={name:version(name) for name in ('numpy','scipy')},
        native_spacing_zyx_um=[dz,sy,sx],model_normalization='EXPLICIT_P01_P99_8_ACQUIRED_CONTEXT')
    generation={target:identity(dict(recipe=recipe,target=target,
        spitfire_state=r['spitfire']['state'],spitfire_backend=r['spitfire'].get('backend'),
        gaussian_basis=r['gaussian']['basis'],gaussian_reference=r['gaussian']['reference_hash'],
        soft_z_state=r['soft_z']['state'])) for target,r in channel_records.items()}
    return arrays, {"schema": "czi-route.preparation/1", "method": "P05/3.0", "scene_key": scene["id"],
                    "source_selectors": scene.get("selectors", {}), "channel_map": scene.get("channel_map", {}),
                    "source_sha256": scene["source_sha256"], "core_source_z": window["source_z"],
                    "source_z": z_values, "spacing_z_um": dz, "geometry": geometry,
                    "model_preparation_generation": generation,
                    "channels": channel_records, "scientific_qualification": False,
                    "state": "READY_WITH_IDENTITY_STAGES" if any(r["spitfire"]["state"] == "IDENTITY" for r in channel_records.values()) else "READY_TECHNICAL"}
