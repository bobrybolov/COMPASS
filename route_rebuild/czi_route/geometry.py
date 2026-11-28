"""Full-FOV pixel footprints and integer pixel-center label mapping."""
from __future__ import annotations

import numpy as np
from scipy import sparse

from .core import RouteError, finite


def footprint_matrix(source: int, target: int) -> sparse.csr_matrix:
    if source <= 0 or target <= 0:
        raise RouteError("INVALID_GRID", "Размеры сетки должны быть положительными.")
    rows, cols, weights = [], [], []
    # Integer edge coordinates on a common source*target grid avoid cumulative
    # floating point drift for non-integer ratios such as 1437 -> 512.
    for destination in range(target):
        left, right = destination * source, (destination + 1) * source
        for origin in range(left // target, min(source, (right + target - 1) // target)):
            overlap = min(right, (origin + 1) * target) - max(left, origin * target)
            if overlap > 0:
                rows.append(destination)
                cols.append(origin)
                weights.append(overlap / source)
    return sparse.csr_matrix((weights, (rows, cols)), shape=(target, source), dtype=np.float64)


def area_resample(image: np.ndarray, target_shape: tuple[int, int] = (512, 512)) -> np.ndarray:
    if image.ndim < 2 or not np.isfinite(image).all():
        raise RouteError("INVALID_INTENSITY_ARRAY", "Массив изображения должен быть конечным.")
    if tuple(image.shape[-2:]) == tuple(target_shape):
        return image.astype(np.float32, copy=True)
    height, width = image.shape[-2:]
    wy = footprint_matrix(height, target_shape[0])
    wx = footprint_matrix(width, target_shape[1])
    result = np.empty((*image.shape[:-2], *target_shape), dtype=np.float32)
    for index in np.ndindex(image.shape[:-2]):
        result[index] = (wx @ (wy @ image[index].astype(np.float64)).T).T.astype(np.float32)
    return result


def map_labels(labels: np.ndarray, target_shape: tuple[int, int] = (512, 512)) -> tuple[np.ndarray, dict]:
    if (labels.ndim < 2 or labels.dtype.kind not in "ui" or np.any(labels < 0)
            or np.any(labels > np.iinfo(np.uint32).max)):
        raise RouteError("INVALID_LABELS", "Метки должны быть неотрицательными целыми ID.")
    height, width = labels.shape[-2:]
    yy = np.minimum(height - 1, np.floor((np.arange(target_shape[0]) + 0.5) * height / target_shape[0]).astype(int))
    xx = np.minimum(width - 1, np.floor((np.arange(target_shape[1]) + 0.5) * width / target_shape[1]).astype(int))
    mapped = np.take(np.take(labels, yy, axis=-2), xx, axis=-1).astype(np.uint32)
    original_ids = set(np.unique(labels).tolist()) - {0}
    mapped_ids = set(np.unique(mapped).tolist()) - {0}
    return mapped, {"lost_ids": sorted(original_ids - mapped_ids), "new_ids": sorted(mapped_ids - original_ids),
                    "mapping": "inverse_pixel_center_nearest", "source_shape_yx": [height, width],
                    "target_shape_yx": list(target_shape), "requires_review": bool(original_ids - mapped_ids)}


def physical_grid(shape_yx: tuple[int, int], spacing_yx: tuple[float, float], target=(512, 512)) -> dict:
    sy, sx = (finite(x, positive=True) for x in spacing_yx)
    height, width = shape_yx
    return {"source_shape_yx": [height, width], "target_shape_yx": list(target),
            "source_spacing_yx_um": [sy, sx], "target_spacing_yx_um": [height * sy / target[0], width * sx / target[1]],
            "fov_yx_um": [height * sy, width * sx], "xy_transform_count": 1,
            "pixel_center_inverse": {"scale_y": height / target[0], "scale_x": width / target[1],
                                     "offset_y": 0.5 * height / target[0] - 0.5,
                                     "offset_x": 0.5 * width / target[1] - 0.5}}
