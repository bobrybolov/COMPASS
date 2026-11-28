"""P03 raw metrics and common-window selection, written from the equations."""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
from scipy import ndimage

from .core import RouteError, TARGETS, check_cancel, finite

SCALES_UM = (0.3, 0.5, 1.0)
NOISE_CONTRAST = 4.6526957480816815


def haar_noise(image: np.ndarray) -> dict:
    if image.ndim != 2 or not np.isfinite(image).all():
        raise RouteError("INVALID_NATIVE_PLANE", "Нужна конечная двумерная нативная плоскость.")
    height, width = image.shape[0] // 2 * 2, image.shape[1] // 2 * 2
    blocks = np.stack((image[:height:2, :width:2], image[1:height:2, :width:2],
                       image[:height:2, 1:width:2], image[1:height:2, 1:width:2])).astype(np.float64)
    eligible = np.isfinite(blocks).all(axis=0)
    if image.dtype.kind in "ui":
        limits = np.iinfo(image.dtype)
        eligible &= ((blocks > limits.min) & (blocks < limits.max)).all(axis=0)
    count = int(eligible.sum())
    if count < 1024:
        return {"sigma": None, "reason": "INSUFFICIENT_ELIGIBLE_HAAR_BLOCKS", "eligible_blocks": count}
    coefficients = (blocks[0] - blocks[1] - blocks[2] + blocks[3])[eligible] / 2.0
    sigma = float(np.median(np.abs(coefficients - np.median(coefficients))) / 0.6744897501960817)
    return {"sigma": sigma if sigma > 0 and math.isfinite(sigma) else None,
            "reason": None if sigma > 0 and math.isfinite(sigma) else "NONPOSITIVE_NOISE_ESTIMATE",
            "eligible_blocks": count}


@lru_cache(maxsize=48)
def _one_dimensional_gain(length: int, pitch: float, scale: float) -> tuple[float, float]:
    # The finite-domain matrix retains the exact reflect boundary and gradient
    # edge convention from P03, including short/odd domains.
    matrix = ndimage.gaussian_filter1d(np.eye(length, dtype=np.float64), scale / pitch,
                                      axis=0, mode="reflect", truncate=4.0)
    derivative = np.gradient(matrix, pitch, axis=0, edge_order=1)
    return float(np.mean(np.sum(matrix * matrix, axis=1))), float(np.mean(np.sum(derivative * derivative, axis=1)))


def noise_gains(shape_yx: tuple[int, int], spacing_yx: tuple[float, float]) -> dict[str, float]:
    if min(shape_yx) < 2:
        raise RouteError("UNSUPPORTED_NATIVE_SHAPE", "Для физических градиентов нужны обе оси не короче двух пикселей.")
    sy, sx = (finite(x, positive=True) for x in spacing_yx)
    result = {}
    for scale in SCALES_UM:
        ay, by = _one_dimensional_gain(shape_yx[0], sy, scale)
        ax, bx = _one_dimensional_gain(shape_yx[1], sx, scale)
        result[str(scale)] = by * ax + ay * bx
    return result


def plane_metrics(image: np.ndarray, spacing_yx: tuple[float, float]) -> dict:
    if image.ndim != 2 or min(image.shape) < 2 or not np.isfinite(image).all():
        raise RouteError("INVALID_NATIVE_PLANE", "Нативная плоскость имеет неверную форму или значения.")
    sy, sx = (finite(v, positive=True) for v in spacing_yx)
    values = image.astype(np.float32)
    gradients = {}
    for scale in SCALES_UM:
        smooth = ndimage.gaussian_filter(values, (scale / sy, scale / sx), mode="reflect", truncate=4.0)
        gy, gx = np.gradient(smooth, sy, sx, edge_order=1)
        gradients[str(scale)] = float(np.mean(gy.astype(np.float64) ** 2 + gx.astype(np.float64) ** 2))
    q01, q99 = np.percentile(image.astype(np.float64), [1, 99], method="linear")
    return {"gradient": gradients, "span99_1": float(q99 - q01), "noise": haar_noise(image),
            "zero_fraction": float(np.mean(image == 0)),
            "digital_max_fraction": float(np.mean(image == np.iinfo(image.dtype).max)) if image.dtype.kind in "ui" else None}


def measure_stacks(stacks: dict[str, np.ndarray], spacing_yx: tuple[float, float],
                   source_z: list[int], focus_positions: dict[str, list[float]],
                   dz_um: float, cancel=None, progress=None) -> dict:
    if set(stacks) != set(TARGETS):
        raise RouteError("CHANNEL_MAPPING_REQUIRED", "Нужны проверенные AF488, AF647 и DAPI.")
    shapes = {a.shape for a in stacks.values()}
    if len(shapes) != 1 or any(a.ndim != 3 for a in stacks.values()):
        raise RouteError("CHANNEL_GEOMETRY_MISMATCH", "Каналы должны иметь одну нативную сетку ZYX.")
    shape = next(iter(shapes))
    if len(source_z) != shape[0] or source_z != list(range(source_z[0], source_z[0] + len(source_z))):
        raise RouteError("NONCONTIGUOUS_SOURCE_Z", "Исходные Z должны быть непрерывными и упорядоченными.")
    dz_um = finite(dz_um, positive=True)
    for target in TARGETS:
        positions = focus_positions.get(target, [])
        if len(positions) != len(source_z) or not np.isfinite(positions).all():
            raise RouteError("FOCUS_POSITIONS_MISSING", "Нет полного набора исходных FocusPosition.", target=target)
        if not np.all(np.abs(np.diff(positions) - dz_um) <= 1e-5):
            raise RouteError("NONUNIFORM_SOURCE_Z", "FocusPosition не согласован с физическим шагом Z.", target=target)
    gains = noise_gains(shape[1:], spacing_yx)
    channels = {}
    for channel_index, target in enumerate(TARGETS):
        rows = []
        for zi, z in enumerate(source_z):
            check_cancel(cancel)
            rows.append({"source_z": z, **plane_metrics(stacks[target][zi], spacing_yx)})
            if progress:
                progress(channel_index * shape[0] + zi + 1, 3 * shape[0], "Метрики нативных слоёв")
        channels[target] = rows
    return {"schema": "czi-route.raw-window-metrics/1", "channels": channels,
            "source_z": source_z, "focus_positions": focus_positions, "dz_um": dz_um,
            "spacing_yx_um": list(spacing_yx), "noise_gains": gains}


def _plane_scores(rows: list[dict], gains: dict, weight: float, omitted_scale: float | None) -> tuple[np.ndarray, list[str]]:
    sigmas = [r["noise"]["sigma"] for r in rows]
    positive = [s for s in sigmas if s is not None and s > 0]
    pooled = float(np.median(positive)) if positive else None
    sigma = np.asarray([s if s is not None and s > 0 else pooled if pooled is not None else 0 for s in sigmas])
    bases = ["PLANE_ESTIMATE" if s is not None and s > 0 else "STACK_POOLED_MODEL" if pooled else "UNCALIBRATED_PROFILE" for s in sigmas]
    focus_components = []
    for scale in SCALES_UM:
        if scale == omitted_scale:
            continue
        gradient = np.asarray([r["gradient"][str(scale)] for r in rows], dtype=np.float64)
        power = sigma ** 2 * gains[str(scale)]
        excess = np.maximum(gradient - power, 0)
        ref = float(np.median(excess[excess > 0])) if np.any(excess > 0) else 0.0
        relative = excess / (excess + ref) if ref else np.zeros_like(excess)
        attenuation = np.divide(excess, excess + power, out=np.ones_like(excess), where=(excess + power) > 0)
        focus_components.append(relative * attenuation)
    spans = np.asarray([r["span99_1"] for r in rows])
    noise_span = NOISE_CONTRAST * sigma
    excess = np.maximum(spans - noise_span, 0)
    ref = float(np.median(excess[excess > 0])) if np.any(excess > 0) else 0.0
    relative = excess / (excess + ref) if ref else np.zeros_like(excess)
    attenuation = np.divide(excess, excess + noise_span, out=np.ones_like(excess), where=(excess + noise_span) > 0)
    scores = weight * np.mean(focus_components, axis=0) + (1 - weight) * relative * attenuation
    if not np.isfinite(scores).all() or np.any(scores < 0) or np.any(scores > 1 + 1e-12):
        raise RouteError("INVALID_WINDOW_METRICS", "Метрики окна не прошли числовую проверку.")
    return scores, bases


def rank_windows(windows, z, length, band, object_evidence=None):
    """Apply the frozen AF488 tie rule to acquired-plane window scores."""
    maxima = max(w["H_raw"][TARGETS[0]] for w in windows)
    primary = [w for w in windows if w["H_raw"][TARGETS[0]] >= maxima - band - 1e-12]
    remaining, flags = list(primary), []
    if len(primary) > 1:
        flags.append("AF488_EQUIVALENT_WINDOW_FAMILY")
    informative = {t: max(w["H_raw"][t] for w in windows) - min(w["H_raw"][t] for w in windows) > band + 1e-12 for t in TARGETS}
    if not informative[TARGETS[0]]:
        flags.append("AF488_NOT_DISCRIMINATING_WITHIN_TOLERANCE")
    used_object = False
    if len(remaining) > 1 and object_evidence and object_evidence.get("version") == "0.4" and object_evidence.get("eligible") is True:
        objects = object_evidence.get("scores_by_start_source_z", {})
        values = [objects.get(str(w["source_z"][0])) for w in remaining]
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values) and max(values) > 0:
            narrowed = [w for w, value in zip(remaining, values) if value >= max(values) - 1e-12]
            if len(narrowed) < len(remaining):
                remaining, used_object = narrowed, True
                flags.append("AF488_OBJECT_EVIDENCE_USED_FOR_TIE")
    if len(remaining) > 1:
        auxiliary = [min(w["H_raw"][TARGETS[1]], w["H_raw"][TARGETS[2]]) for w in remaining]
        narrowed = [w for w, value in zip(remaining, auxiliary) if value >= max(auxiliary) - 1e-12]
        if len(narrowed) < len(remaining):
            remaining = narrowed
            flags.append("AUXILIARY_CHANNELS_USED_WITHIN_AF488_FAMILY")
    if not any(informative.values()) and not used_object:
        remaining = list(primary)
        flags = [f for f in flags if f != "AUXILIARY_CHANNELS_USED_WITHIN_AF488_FAMILY"]
        flags.append("ALL_CHANNELS_UNINFORMATIVE_FOR_Z_BOUNDARIES")
    if len(remaining) > 1:
        flags.append("CENTRAL_PRIOR_RESOLVES_REMAINING_TIE")
    center = (len(z) - 1) / 2
    chosen = min(remaining, key=lambda w: (abs(w["start_index"] + (length - 1) / 2 - center), w["source_z"][0]))
    return chosen, primary, flags


def select_window(metrics: dict, *, weight: float = 2 / 3, band: float = 0.02,
                  omitted_scale: float | None = None, object_evidence: dict | None = None,
                  sensitivity: bool = True) -> dict:
    from .prepared import ordered_z
    z = ordered_z(metrics.get("source_z"), "INVALID_WINDOW_METRICS")
    weight, band = finite(weight), finite(band)
    if not 0 <= weight <= 1 or not 0 <= band <= 1 or omitted_scale not in (None, *SCALES_UM):
        raise RouteError("INVALID_WINDOW_PARAMETERS", "Параметры Z-окна вне объявленного диапазона.")
    if set(metrics.get("channels", {})) != set(TARGETS):
        raise RouteError("INVALID_WINDOW_METRICS", "Нужны метрики всех трёх каналов.")
    for scale in SCALES_UM:
        if finite(metrics.get("noise_gains", {}).get(str(scale))) < 0:
            raise RouteError("INVALID_WINDOW_METRICS", "Noise gain не может быть отрицательным.")
    for target in TARGETS:
        rows = metrics["channels"][target]
        if len(rows) != len(z):
            raise RouteError("INVALID_WINDOW_METRICS", "Каждый приобретённый Z должен иметь ровно одну строку метрик.")
        for source_z, row in zip(z, rows):
            if row.get("source_z", source_z) != source_z:
                raise RouteError("INVALID_WINDOW_METRICS", "Порядок метрик отличается от приобретённых Z.")
            values = [row["span99_1"], *(row["gradient"][str(s)] for s in SCALES_UM)]
            if any(finite(v) < 0 for v in values):
                raise RouteError("INVALID_WINDOW_METRICS", "Размах и мощности градиентов не могут быть отрицательными.")
            sigma = row["noise"]["sigma"]
            if sigma is not None:
                finite(sigma, positive=True)
            for key in ("zero_fraction", "digital_max_fraction"):
                if row.get(key) is not None and not 0 <= finite(row[key]) <= 1:
                    raise RouteError("INVALID_WINDOW_METRICS", "Доля endpoint должна находиться в [0,1].")
    dz = finite(metrics["dz_um"], positive=True)
    length = math.ceil(20 / dz) + 1
    starts = list(range(2, len(z) - length - 2 + 1))
    if not starts:
        raise RouteError("STANDARD_DEPTH_AND_HALO_DO_NOT_FIT", "Не помещаются 20 мкм core и два наблюдаемых слоя halo с каждой стороны.")
    scores, noise_bases = {}, {}
    for target in TARGETS:
        scores[target], noise_bases[target] = _plane_scores(metrics["channels"][target], metrics["noise_gains"], weight, omitted_scale)
    windows = [{"start_index": start, "source_z": z[start:start + length],
                "layers_1based": [z[start] + 1, z[start + length - 1] + 1],
                "H_raw": {t: float(np.mean(scores[t][start:start + length])) for t in TARGETS}}
               for start in starts]
    chosen, primary, flags = rank_windows(windows, z, length, band, object_evidence)
    if "STACK_POOLED_MODEL" in noise_bases[TARGETS[0]]:
        flags.append("POOLED_AF488_NOISE_MODEL_USED")
    if "UNCALIBRATED_PROFILE" in noise_bases[TARGETS[0]]:
        flags.append("AF488_NOISE_CALIBRATION_UNAVAILABLE")
    for row in metrics["channels"][TARGETS[0]][chosen["start_index"]:chosen["start_index"] + length]:
        if row["zero_fraction"] > 0.01:
            flags.append("DIGITAL_MIN_CENSORING_POSSIBLE")
        if (row.get("digital_max_fraction") or 0) > 0.01:
            flags.append("DIGITAL_MAX_SATURATION_POSSIBLE")
    alternatives = []
    if sensitivity:
        settings = [{"weight": v} for v in (0.5, 0.8)] + [{"band": v} for v in (0, 0.01, 0.04)]
        settings += [{"omitted_scale": v} for v in SCALES_UM] + [{"object_evidence": None}]
        for setting in settings:
            config = {"weight": weight, "band": band, "omitted_scale": omitted_scale,
                      "object_evidence": object_evidence, "sensitivity": False} | setting
            alternative = select_window(metrics, **config)
            alternatives.append({"parameters": setting, "source_z": alternative["source_z"]})
        shift = max(abs(a["source_z"][0] - chosen["source_z"][0]) for a in alternatives)
        if shift > 1:
            flags.append("BOUNDARIES_SENSITIVE_TO_DECLARED_PARAMETERS")
    else:
        shift = 0
    return {"schema": "czi-route.window/1", "method": "P03/0.7", **chosen,
            "processing_source_z": z[chosen["start_index"] - 2:chosen["start_index"] + length + 2],
            "full_observed_context_z": z, "center_span_um": (length - 1) * dz,
            "relative_z_um": [(chosen["source_z"][0] - z[0]) * dz, (chosen["source_z"][-1] - z[0]) * dz],
            "primary_family": primary, "windows": windows, "plane_scores": {t: scores[t].tolist() for t in TARGETS},
            "noise_bases": noise_bases, "flags": sorted(set(flags)), "sensitivity": alternatives,
            "max_shift_layers": shift, "max_shift_um": shift * dz,
            "state": "PRIOR_NEEDS_REVIEW" if "ALL_CHANNELS_UNINFORMATIVE_FOR_Z_BOUNDARIES" in flags else "MEASURED_PROVISIONAL_SELECTION",
            "scientific_qualification": False, "accepted_crop": None}
