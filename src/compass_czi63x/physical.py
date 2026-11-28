"""T04 physical contracts only: metadata guards, no image or mask I/O."""
from __future__ import annotations
from dataclasses import dataclass, asdict
import math
import re
from .contracts import closed, require, text, integer, number, canonical

KINDS = {"ACQUIRED_REGULAR", "ACQUIRED_IRREGULAR", "VIRTUAL_NETWORK", "DERIVED_DISPLAY"}
TRANSFORMS = {"IDENTITY", "XY_AREA_FOOTPRINT", "LABEL_NEAREST", "INTENSITY_LINEAR",
              "AXIS_PERMUTATION", "RAW_FRACTIONAL_OVERLAP", "Z_INDEX_LOOKUP"}
DOMAINS = {"SOURCE_FULL", "CORE", "OBSERVED_HALO", "OBSERVED_CONTEXT", "VALID_SUPPORT",
           "COUNTING", "COMMON", "GUARD_REFERENCE", "GUARD_OBJECT", "TISSUE", "VIRTUAL_NETWORK"}
SHA = re.compile(r"[a-f0-9]{64}\Z")


def close_enough(a, b):
    return math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-6)


def increasing(values):
    return all(a < b for a, b in zip(values, values[1:]))


@dataclass(frozen=True)
class Grid:
    id: str
    world_frame_id: str
    axes: tuple[str, ...]
    shape: tuple[int, ...]
    center_origin_um: tuple[float, float, float]
    spacing_um_zyx: tuple[float | None, float, float]
    source_z_indices: tuple[int, ...]
    source_z_centers_um: tuple[float, ...]
    sampling_kind: str
    geometry_qualified: bool
    unit: str = "um"

    def __post_init__(self):
        require(text(self.id) and text(self.world_frame_id), "Grid identity/frame обязательны.")
        require(type(self.axes) is tuple and type(self.shape) is tuple and len(self.axes) == len(self.shape),
                "Grid axes/shape не согласованы.")
        require(2 <= len(self.axes) <= 4 and all(isinstance(a, str) for a in self.axes) and len(set(self.axes)) == len(self.axes)
                and set(self.axes) <= {"C", "Z", "Y", "X"} and {"Y", "X"} <= set(self.axes),
                "Grid requires unique named spatial axes.")
        require(all(type(x) is int and x > 0 for x in self.shape), "Shape должен быть положительным.")
        require(self.unit == "um" and type(self.geometry_qualified) is bool, "Явные units/qualification обязательны.")
        require(len(self.center_origin_um) == len(self.spacing_um_zyx) == 3
                and all(number(x) for x in self.center_origin_um), "Нужен явный ZYX center origin.")
        require(isinstance(self.sampling_kind, str) and self.sampling_kind in KINDS, "Неизвестный sampling kind.")
        z, y, x = self.spacing_um_zyx
        require(number(y) and y > 0 and number(x) and x > 0, "XY pitch должен быть положительным.")
        if self.sampling_kind == "ACQUIRED_IRREGULAR":
            require(z is None, "Irregular/gapped Z не получает выдуманный средний pitch.")
        else:
            require(number(z) and z > 0, "Регулярная grid требует positive Z pitch.")
        require(type(self.source_z_indices) is tuple and type(self.source_z_centers_um) is tuple,
                "Source Z maps должны быть immutable.")
        require(len(self.source_z_indices) == len(self.source_z_centers_um)
                and all(integer(v) for v in self.source_z_indices)
                and all(number(v) for v in self.source_z_centers_um)
                and increasing(self.source_z_indices) and increasing(self.source_z_centers_um),
                "Source Z должен быть acquired, упорядоченным и без дубликатов.")
        if self.sampling_kind.startswith("ACQUIRED"):
            depth = dict(zip(self.axes, self.shape)).get("Z", 1)
            require(len(self.source_z_indices) == depth and depth > 0, "Source Z length не совпадает с acquired grid.")
            require(close_enough(self.source_z_centers_um[0], self.center_origin_um[0]), "Z origin не совпадает с source center.")
        if self.sampling_kind == "ACQUIRED_REGULAR":
            require(all(b == a + 1 for a, b in zip(self.source_z_indices, self.source_z_indices[1:])),
                    "Gapped source indices требуют ACQUIRED_IRREGULAR.")
            require(all(close_enough(b - a, z) for a, b in zip(self.source_z_centers_um, self.source_z_centers_um[1:])),
                    "Фактический Z не соответствует regular pitch.")

    def to_dict(self):
        return {k: list(v) if isinstance(v, tuple) else v for k, v in asdict(self).items()}

    @classmethod
    def from_dict(cls, value):
        closed(value, set(cls.__dataclass_fields__))
        names = ("axes", "shape", "center_origin_um", "spacing_um_zyx", "source_z_indices", "source_z_centers_um")
        require(all(isinstance(value[k], list) for k in names), "Grid arrays должны быть JSON lists.")
        return cls(**(value | {k: tuple(value[k]) for k in names}))


@dataclass(frozen=True)
class Transform:
    id: str
    source_grid_id: str
    target_grid_id: str
    kind: str
    implementation_revision: str
    parameter_sha256: str
    vector_component_basis: tuple[str, ...] | None
    coordinate_convention: str = "VOXEL_CENTERS_WITH_EXPLICIT_EDGES"

    def __post_init__(self):
        require(all(text(x) for x in [self.id, self.source_grid_id, self.target_grid_id, self.implementation_revision]),
                "Transform lineage обязательна.")
        require(isinstance(self.kind, str) and self.kind in TRANSFORMS and isinstance(self.parameter_sha256, str)
                and bool(SHA.fullmatch(self.parameter_sha256)), "Transform kind/hash не разрешён.")
        require(self.coordinate_convention == "VOXEL_CENTERS_WITH_EXPLICIT_EDGES", "Неизвестная coordinate convention.")
        require(self.vector_component_basis is None or (type(self.vector_component_basis) is tuple
                and len(self.vector_component_basis) == 3 and all(isinstance(a, str) for a in self.vector_component_basis) and set(self.vector_component_basis) == {"Z", "Y", "X"}),
                "Flow component basis должен быть явным.")

    def to_dict(self):
        value = asdict(self)
        if self.vector_component_basis is not None:
            value["vector_component_basis"] = list(self.vector_component_basis)
        return value

    @classmethod
    def from_dict(cls, value):
        closed(value, set(cls.__dataclass_fields__))
        basis = value["vector_component_basis"]
        require(basis is None or isinstance(basis, list), "Некорректный component basis.")
        return cls(**(value | {"vector_component_basis": None if basis is None else tuple(basis)}))


@dataclass(frozen=True)
class Domain:
    id: str
    grid_id: str
    kind: str
    index_bounds_zyx_half_open: tuple[tuple[int, int], ...]
    physical_bounds_um_zyx_edges: tuple[tuple[float, float], ...]
    source_z_indices: tuple[int, ...]
    valid_support_artifact_id: str | None
    observed_only: bool
    reference_revision_ids: tuple[str, ...]
    qualified: bool

    def __post_init__(self):
        require(text(self.id) and text(self.grid_id) and isinstance(self.kind, str) and self.kind in DOMAINS, "Некорректный domain identity/kind.")
        require(type(self.observed_only) is bool and type(self.qualified) is bool, "Domain flags должны быть явными.")
        require(self.valid_support_artifact_id is None or text(self.valid_support_artifact_id), "Некорректный support ref.")
        for bounds, is_index in [(self.index_bounds_zyx_half_open, True), (self.physical_bounds_um_zyx_edges, False)]:
            require(type(bounds) is tuple and len(bounds) == 3, "Нужны три ZYX bounds.")
            for pair in bounds:
                require(type(pair) is tuple and len(pair) == 2 and
                        all(integer(v) if is_index else number(v) for v in pair) and pair[0] <= pair[1],
                        "Bounds должны быть finite ordered half-open/edges.")
        require(type(self.source_z_indices) is tuple and all(integer(x) for x in self.source_z_indices)
                and increasing(self.source_z_indices), "Некорректная source Z domain map.")
        require(type(self.reference_revision_ids) is tuple and all(text(x) for x in self.reference_revision_ids)
                and len(set(self.reference_revision_ids)) == len(self.reference_revision_ids), "Некорректные frozen references.")
        require(self.kind != "VIRTUAL_NETWORK" or not self.observed_only, "Virtual Z нельзя объявить acquired.")

    def to_dict(self):
        value = asdict(self)
        for name in ["index_bounds_zyx_half_open", "physical_bounds_um_zyx_edges"]:
            value[name] = [list(pair) for pair in value[name]]
        value["source_z_indices"] = list(self.source_z_indices)
        value["reference_revision_ids"] = list(self.reference_revision_ids)
        return value

    @classmethod
    def from_dict(cls, value):
        closed(value, set(cls.__dataclass_fields__))
        arrays = ("index_bounds_zyx_half_open", "physical_bounds_um_zyx_edges", "source_z_indices", "reference_revision_ids")
        require(all(isinstance(value[k], list) for k in arrays), "Domain arrays должны быть JSON lists.")
        for name in arrays[:2]:
            require(all(isinstance(pair, list) for pair in value[name]), "Domain bounds должны быть pairs.")
        converted = {k: tuple(tuple(x) for x in value[k]) if k in arrays[:2] else tuple(value[k]) for k in arrays}
        return cls(**(value | converted))


def validate_links(grids, transforms=(), domains=()):
    grid_by_id = {g.id: g for g in grids}
    require(len(grid_by_id) == len(grids), "Повтор grid ID.")
    require(len({x.id for x in transforms}) == len(transforms) and
            len({x.id for x in domains}) == len(domains), "Повтор transform/domain ID.")
    for transform in transforms:
        require(transform.source_grid_id in grid_by_id and transform.target_grid_id in grid_by_id, "Transform grid ref отсутствует.")
        a, b = grid_by_id[transform.source_grid_id], grid_by_id[transform.target_grid_id]
        require(a.world_frame_id == b.world_frame_id, "World frame mismatch требует отдельный квалифицированный mapping.")
        if transform.kind in {"IDENTITY", "AXIS_PERMUTATION"}:
            require(dict(zip(a.axes, a.shape)) == dict(zip(b.axes, b.shape)) and
                    a.source_z_indices == b.source_z_indices and
                    (transform.kind != "IDENTITY" or a.axes == b.axes),
                    "Identity/permutation изменил named dimensions/acquired indices.")
            for left, right in zip(a.center_origin_um + a.spacing_um_zyx + a.source_z_centers_um,
                                   b.center_origin_um + b.spacing_um_zyx + b.source_z_centers_um):
                require((left is None and right is None) or
                        (left is not None and right is not None and close_enough(left - right, 0)),
                        "Identity/permutation изменил физическую геометрию.")
            for axis, slot in (("Z", 0), ("Y", 1), ("X", 2)):
                if a.spacing_um_zyx[slot] is not None:
                    size = dict(zip(a.axes, a.shape)).get(axis, 1)
                    require(close_enough(size * (a.spacing_um_zyx[slot] - b.spacing_um_zyx[slot]), 0),
                            "Identity/permutation изменил physical extent.")
        if transform.kind == "XY_AREA_FOOTPRINT":
            da, db = dict(zip(a.axes, a.shape)), dict(zip(b.axes, b.shape))
            require(db["X"] == db["Y"] == 512, "XY512 target shape не соответствует контракту.")
            require(a.source_z_indices == b.source_z_indices and a.source_z_centers_um == b.source_z_centers_um,
                    "XY512 не изменяет acquired Z.")
            require(da.get("C", 1) == db.get("C", 1), "XY512 не меняет channel count.")
            for axis, slot in [("Y", 1), ("X", 2)]:
                require(close_enough(da[axis] * a.spacing_um_zyx[slot], db[axis] * b.spacing_um_zyx[slot]),
                        "XY512 должен сохранять full FOV.")
                require(close_enough((a.center_origin_um[slot] - a.spacing_um_zyx[slot] / 2) -
                                     (b.center_origin_um[slot] - b.spacing_um_zyx[slot] / 2), 0),
                        "XY512 center/edge phase не согласована.")
    for domain in domains:
        require(domain.grid_id in grid_by_id, "Domain grid ref отсутствует.")
        grid = grid_by_id[domain.grid_id]
        shape = dict(zip(grid.axes, grid.shape))
        for slot, axis in enumerate(("Z", "Y", "X")):
            lo, hi = domain.index_bounds_zyx_half_open[slot]
            require(hi <= shape.get(axis, 1), "Domain bounds выходят за grid.")
            left, right = domain.physical_bounds_um_zyx_edges[slot]
            if hi > lo:
                require(right > left, "Непустой index domain требует положительный physical extent.")
            pitch = grid.spacing_um_zyx[slot]
            if pitch is not None:
                first_edge = grid.center_origin_um[slot] - pitch / 2
                last_edge = grid.center_origin_um[slot] + (shape.get(axis, 1) - .5) * pitch
                require((left >= first_edge or close_enough(left - first_edge, 0)) and
                        (right <= last_edge or close_enough(right - last_edge, 0)),
                        "Physical domain bounds выходят за grid footprint.")
                if domain.kind in {"SOURCE_FULL", "CORE", "OBSERVED_HALO", "OBSERVED_CONTEXT"}:
                    expected_left = grid.center_origin_um[slot] + (lo - .5) * pitch
                    expected_right = grid.center_origin_um[slot] + (hi - .5) * pitch
                    require(close_enough(left - expected_left, 0) and close_enough(right - expected_right, 0),
                            "Acquired rectangular domain edges не соответствуют index bounds.")
            if domain.kind == "SOURCE_FULL":
                require(lo == 0 and hi == shape.get(axis, 1), "SOURCE_FULL должен сохранять всю grid.")
            if domain.kind == "CORE" and axis in {"Y", "X"}:
                require(lo == 0 and hi == shape[axis], "CORE сохраняет full XY field.")
        if grid.sampling_kind.startswith("ACQUIRED"):
            lo, hi = domain.index_bounds_zyx_half_open[0]
            require(domain.source_z_indices == grid.source_z_indices[lo:hi], "Domain source Z map не совпадает с acquired grid.")
        if domain.kind != "VIRTUAL_NETWORK" and domain.observed_only:
            require(grid.sampling_kind.startswith("ACQUIRED"), "Observed domain не может ссылаться на virtual/display grid.")
    return True
