"""Acquired-core sections, explicit virtual-Z geometry and loss-support tiles.

No model normalization, preprocessing, predictions or changes to acquired GT.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy import ndimage

from .core import RouteError, identity

ORIENTATIONS = ("YX", "ZX", "ZY")
COMPONENT_CONNECTIVITY = [[0, 1, 0], [1, 1, 1], [0, 1, 0]]


@dataclass(frozen=True)
class SectionGeometry:
    shape: tuple[int, int, int]
    spacing: tuple[float, float, float]
    source_z: tuple[int, ...]

    def __post_init__(self):
        if (len(self.shape) != 3 or any(type(n) is not int or n < 1 for n in self.shape)
                or len(self.spacing) != 3 or not np.isfinite(self.spacing).all()
                or min(self.spacing) <= 0):
            raise RouteError("BLOCKED_GEOMETRY", "Нужны размеры ZYX и положительные физические шаги.")
        if (len(self.source_z) != self.shape[0] or any(type(z) is not int or z < 0 for z in self.source_z)
                or any(b != a + 1 for a, b in zip(self.source_z, self.source_z[1:]))):
            raise RouteError("BLOCKED_GEOMETRY", "Нужен непрерывный регулярный приобретённый core Z.")
        if not np.isclose(self.spacing[1], self.spacing[2], rtol=1e-6, atol=1e-12):
            raise RouteError("BLOCKED_GEOMETRY", "Для этого представления нужны квадратные пиксели XY.")
        if not 1 <= self.virtual_depth <= 65536:
            raise RouteError("VIRTUAL_Z_CAPACITY", "Размер virtual Z выходит за поддержанный ресурсный предел.")

    @property
    def virtual_depth(self):
        return int(self.shape[0] * self.spacing[0] / self.spacing[2])

    @property
    def z_coordinates(self):
        # Pixel-center inverse; clipping replicates only edge samples of the
        # representation. It does not create acquired planes or extra GT.
        return np.clip((np.arange(self.virtual_depth, dtype=np.float64) + .5)
                       * self.shape[0] / self.virtual_depth - .5, 0, self.shape[0] - 1)

    @property
    def nearest_z(self):
        return np.minimum(self.shape[0] - 1,
                          np.floor((np.arange(self.virtual_depth) + .5)
                                   * self.shape[0] / self.virtual_depth).astype(np.int64))

    def count(self, orientation):
        return self.shape[ORIENTATIONS.index(orientation)]

    def section_shape(self, orientation):
        if orientation == "YX":
            return self.shape[1:]
        if orientation == "ZX":
            return self.virtual_depth, self.shape[2]
        if orientation == "ZY":
            return self.virtual_depth, self.shape[1]
        raise RouteError("SECTION_ORIENTATION", "Выберите YX, ZX или ZY.")

    def section_spacing(self, orientation):
        dz, sy, sx = self.spacing
        return (sy, sx) if orientation == "YX" else (self.shape[0] * dz / self.virtual_depth,
                                                    sx if orientation == "ZX" else sy)

    def manifest(self):
        value = {"schema": "czi-route.section-geometry/1", "acquired_shape_zyx": list(self.shape),
                 "spacing_zyx_um": list(self.spacing), "acquired_source_z": list(self.source_z),
                 "virtual_depth": self.virtual_depth, "anisotropy": self.spacing[0] / self.spacing[2],
                 "virtual_z_inverse_pixel_center": self.z_coordinates.tolist(),
                 "virtual_z_nearest_acquired_index": self.nearest_z.tolist(),
                 "realized_virtual_dz_um": self.shape[0] * self.spacing[0] / self.virtual_depth,
                 "resize": "INT_NZ_TIMES_ANISOTROPY_PIXEL_CENTER_V1",
                 "intensity_interpolation": "LINEAR_CLAMPED_EDGE", "label_interpolation": "NEAREST_PIXEL_CENTER_UINT32",
                 "component_connectivity_2d": COMPONENT_CONNECTIVITY,
                 "authoritative_GT_grid": "ACQUIRED_ZYX", "model_normalization": None,
                 "coordinate_origin": "RELATIVE_VOXEL_EDGE_ZERO_NOT_STAGE_REGISTRATION",
                 "orientation_axes": {"YX": ["Y", "X"], "ZX": ["Z_virtual", "X"], "ZY": ["Z_virtual", "Y"]}}
        return dict(value, hash=identity(value))


def validate_volumes(working, labels, support, geometry):
    if (working.shape != geometry.shape or labels.shape != geometry.shape or support.shape != geometry.shape
            or working.dtype.kind != "f" or not np.isfinite(working).all()):
        raise RouteError("SECTION_ARRAY_GRID", "W, разметка и поддержка должны иметь одну конечную сетку core ZYX.")
    if labels.dtype.kind not in "ui" or np.any(labels < 0) or np.any(labels > np.iinfo(np.uint32).max):
        raise RouteError("SECTION_LABELS", "Нужны неотрицательные целые uint32 ID.")
    if not np.isin(support, [0, 1]).all():
        raise RouteError("SECTION_SUPPORT", "Поддержка должна быть отдельной картой 0/1.")


def _cut(volume, orientation, index):
    if orientation == "YX":
        return volume[index, :, :]
    if orientation == "ZX":
        return volume[:, index, :]
    if orientation == "ZY":
        return volume[:, :, index]
    raise RouteError("SECTION_ORIENTATION", "Выберите YX, ZX или ZY.")


def _check_index(geometry, orientation, index):
    if orientation not in ORIENTATIONS or type(index) is not int or not 0 <= index < geometry.count(orientation):
        raise RouteError("SECTION_INDEX", "Сечение выходит за приобретённый объём.")


def section_support(support, geometry, orientation, index):
    _check_index(geometry, orientation, index)
    cut = _cut(support, orientation, index)
    if orientation == "YX":
        return cut.astype(np.uint8, copy=True)
    position = geometry.z_coordinates
    lo = np.floor(position).astype(int)
    hi = np.ceil(position).astype(int)
    # Both nonzero interpolation contributors must be known. Nearest label
    # support is included explicitly; unknown never becomes negative GT.
    return (cut[lo].astype(bool) & cut[hi].astype(bool)
            & cut[geometry.nearest_z].astype(bool)).astype(np.uint8)


def component_labels(global_labels):
    local = np.zeros(global_labels.shape, dtype=np.uint32)
    mapping = []
    next_id = 1
    for global_id in np.unique(global_labels):
        if global_id == 0:
            continue
        components, count = ndimage.label(global_labels == global_id, structure=COMPONENT_CONNECTIVITY)
        for component in range(1, count + 1):
            mask = components == component
            local[mask] = next_id
            mapping.append({"local_id": next_id, "global_id": int(global_id), "pixels": int(mask.sum())})
            next_id += 1
    return local, mapping


@dataclass
class Section:
    image: np.ndarray
    global_labels: np.ndarray
    labels: np.ndarray
    support: np.ndarray
    mapping: list[dict]
    metadata: dict


def extract_section(working, labels, support, geometry, orientation, index):
    _check_index(geometry, orientation, index)
    image = _cut(working, orientation, index)
    global_labels = _cut(labels, orientation, index)
    if orientation != "YX":
        position = geometry.z_coordinates
        lo, hi = np.floor(position).astype(int), np.ceil(position).astype(int)
        fraction = (position - lo)[:, None]
        image = ((1 - fraction) * image[lo].astype(np.float64)
                 + fraction * image[hi].astype(np.float64)).astype(np.float32)
        global_labels = global_labels[geometry.nearest_z]
    else:
        image = image.astype(np.float32, copy=True)
    global_labels = global_labels.astype(np.uint32, copy=True)
    local, mapping = component_labels(global_labels)
    valid = section_support(support, geometry, orientation, index)
    metadata = {"orientation": orientation, "index": index, "shape": list(image.shape),
                "spacing_rc_um": list(geometry.section_spacing(orientation)), "geometry_hash": geometry.manifest()["hash"],
                "source_z": geometry.source_z[index] if orientation == "YX" else None,
                "fixed_axis": {"YX": "Z_acquired", "ZX": "Y", "ZY": "X"}[orientation],
                "is_virtual_z": orientation != "YX", "unknown_pixels": int(np.count_nonzero(valid == 0)),
                "component_connectivity": 4, "intensity_role": "W_ADU_NOT_MODEL_NORMALIZED"}
    return Section(image, global_labels, local, valid, mapping, metadata)


def tile_boxes(shape, bsize=256):
    if type(bsize) is not int or bsize != 256:
        raise RouteError("TRAIN_TILE_SIZE", "Размер обучающей плитки закреплён: 256×256.")
    return [[y, x, min(y + bsize, shape[0]), min(x + bsize, shape[1])]
            for y in range(0, shape[0], bsize) for x in range(0, shape[1], bsize)]


def tile_section(section, tile_index):
    boxes = tile_boxes(section.image.shape)
    if type(tile_index) is not int or not 0 <= tile_index < len(boxes):
        raise RouteError("TILE_INDEX", "Плитка вне выбранного сечения.")
    y0, x0, y1, x1 = boxes[tile_index]
    shape = (256, 256)
    arrays = []
    for array in (section.image, section.global_labels, section.labels, section.support):
        padded = np.zeros(shape, dtype=array.dtype)
        padded[:y1-y0, :x1-x0] = array[y0:y1, x0:x1]
        arrays.append(padded)
    present = set(np.unique(arrays[2]).tolist()) - {0}
    metadata = dict(section.metadata, tile_index=tile_index, section_box=boxes[tile_index],
                    shape=[256, 256], original_section_shape=list(section.image.shape),
                    artificial_padding_pixels=256**2 - (y1-y0)*(x1-x0),
                    unknown_pixels=int(np.count_nonzero(section.support[y0:y1, x0:x1] == 0)),
                    flow_targets="MUST_COMPUTE_ON_FULL_SECTION_BEFORE_CROP")
    return Section(*arrays, [m for m in section.mapping if m["local_id"] in present], metadata)


def section_index(geometry, support, cancel=None, progress=None):
    sections, counts = [], {}
    total = sum(geometry.count(o) for o in ORIENTATIONS)
    for orientation in ORIENTATIONS:
        eligible = 0
        for index in range(geometry.count(orientation)):
            if cancel is not None and cancel.is_set():
                from .core import Cancelled
                raise Cancelled()
            valid = section_support(support, geometry, orientation, index)
            tiles = []
            for ti, box in enumerate(tile_boxes(valid.shape)):
                y0, x0, y1, x1 = box
                n = int(valid[y0:y1, x0:x1].sum())
                tiles.append({"index": ti, "box": box, "valid_pixels": n,
                              "padding_pixels": 256**2 - (y1-y0)*(x1-x0),
                              "state": "ELIGIBLE_GEOMETRIC_SUPPORT" if n else "ALL_INVALID",
                              "known_background_retained": True})
                eligible += bool(n)
            sections.append({"id": f"{orientation}-{index:04d}", "orientation": orientation, "index": index,
                             "shape": list(valid.shape), "tiles": tiles})
            if progress and (len(sections) % 32 == 0 or len(sections) == total):
                progress(len(sections), total, "Индекс сечений и покрытия плитками")
        counts[orientation] = {"sections": geometry.count(orientation), "eligible_tiles": eligible,
                               "all_tiles": sum(len(s["tiles"]) for s in sections if s["orientation"] == orientation)}
    return {"schema": "czi-route.section-index/1", "geometry_hash": geometry.manifest()["hash"],
            "section_count": len(sections), "orientations": counts, "sections": sections,
            "all_invalid_policy": "RETAIN_IN_LEDGER_EXCLUDE_FROM_COMPUTATIONAL_POOL",
            "flow_target_state": "NOT_GENERATED_THIS_STAGE"}
