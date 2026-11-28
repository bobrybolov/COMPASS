"""Strict image provenance and immutable, physically calibrated OME exports."""
from __future__ import annotations

import json
import math
import os
import shutil
import uuid
from pathlib import Path

import numpy as np
import tifffile

from .core import RouteError, TARGETS, atomic_json, check_cancel, file_hash, identity
from .geometry import physical_grid


def ordered_z(values, code="PREPARED_Z_ORDER"):
    if (not isinstance(values, list) or not values or any(type(v) is not int for v in values)
            or values[0] < 0 or values != list(range(values[0], values[0] + len(values)))):
        raise RouteError(code, "Исходные Z должны быть непустыми, непрерывными и в приобретённом порядке.")
    return values


def validate_binding(manifest, scene, *, record_scene=None, strict=False):
    """Legacy in-project records remain readable; portable inputs need full binding."""
    if manifest.get("source_sha256") != scene.get("source_sha256"):
        raise RouteError("PREPARED_SOURCE_MISMATCH", "W/V относятся к другому исходному CZI.")
    bound = manifest.get("scene_key", record_scene)
    if bound != scene.get("id") or (record_scene is not None and record_scene != scene.get("id")):
        raise RouteError("PREPARED_SCENE_MISMATCH", "W/V относятся к другой сцене этого CZI.")
    for key, expected in [("channel_map", scene.get("channel_map")), ("source_selectors", scene.get("selectors", {}))]:
        if (strict and key not in manifest) or (key in manifest and manifest[key] != expected):
            raise RouteError("PREPARED_CHANNEL_MAPPING" if key == "channel_map" else "PREPARED_SELECTORS",
                             "Не подтверждены исходные каналы или selectors сцены W/V.", field=key)
    z = ordered_z(manifest.get("source_z"))
    core = ordered_z(manifest.get("core_source_z", z), "PREPARED_CORE_ORDER")
    if not set(z) <= set(scene["source_z"]) or not set(core) <= set(z):
        raise RouteError("PREPARED_GEOMETRY_MISMATCH", "Z или core W/V выходят за приобретённую поддержку сцены.")
    sx, sy, dz = scene["spacing_xyz_um"]
    grid = physical_grid(tuple(scene["shape_yx"]), (sy, sx))
    pitch = manifest.get("spacing_z_um")
    if (manifest.get("geometry") != grid or isinstance(pitch, bool) or not isinstance(pitch, (int, float))
            or not math.isfinite(pitch) or not math.isclose(pitch, dz, rel_tol=1e-9, abs_tol=1e-9)):
        raise RouteError("PREPARED_GEOMETRY_MISMATCH", "Размеры, физический pitch или XY transform W/V отличаются от сцены.")
    return z, core


def validate_images(arrays, source_z):
    expected = (len(source_z), 512, 512)
    for target in TARGETS:
        for role in ("W", "V"):
            a = arrays.get(role + "_" + target)
            if a is None or a.shape != expected or a.dtype != np.float32 or not np.isfinite(a).all():
                raise RouteError("PREPARED_ARRAY_LAYOUT", "W/V должны быть конечными float32 ZYX 512×512.")
        v = arrays["V_" + target]
        if v.min() < 0 or v.max() > 1:
            raise RouteError("DISPLAY_RANGE", "V должен находиться в [0,1].")


def export_prepared(project_directory, prepared, scene, arrays, cancel=None, progress=None, *, file_record=None):
    """No labels, interpolation, new preparation or model normalization enter here."""
    z, core = validate_binding(prepared["manifest"], scene, record_scene=prepared.get("scene_key"))
    if prepared.get("stale"):
        raise RouteError("PREPARED_STALE", "Для нового экспорта нужна актуальная версия W/V.")
    validate_images(arrays, z)
    binding = {"scene_key": scene["id"], "source_selectors": scene.get("selectors", {}),
               "channel_map": scene["channel_map"], "source_sha256": scene["source_sha256"],
               "artifact_sha256": prepared["artifact"]["sha256"], "preparation_manifest_hash": identity(prepared["manifest"])}
    if file_record and file_record.get("content_sha256") != scene["source_sha256"]:
        raise RouteError("PREPARED_SOURCE_MISMATCH", "Файл метаданных и W/V относятся к разным CZI.")
    export_id = identity({"schema": "czi-route.prepared-export/1", "export_revision":2,
                          "binding": binding, "source_metadata_hash": identity({"scene":scene,"file":file_record})})
    root = Path(project_directory) / "prepared_exports"
    destination = root / export_id
    if destination.exists():
        saved = json.loads((destination / "checks.json").read_text())
        required = {"working_images512.ome.tif", "annotation_view512.ome.tif", "image_preparation_manifest.json", "viewer_config.json"}
        if (saved.get("id") != export_id or set(saved.get("files", {})) != required
                or any(file_hash(destination / n) != h for n, h in saved["files"].items())):
            raise RouteError("PREPARED_EXPORT_CHANGED", "Изменён ранее опубликованный OME-экспорт.")
        return dict(saved, path=str(destination.relative_to(project_directory)))
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / (".partial-" + str(uuid.uuid4()))
    temporary.mkdir()
    try:
        sy, sx = prepared["manifest"]["geometry"]["target_spacing_yx_um"]
        dz = prepared["manifest"]["spacing_z_um"]
        meta = {"axes": "CZYX", "PhysicalSizeX": sx, "PhysicalSizeXUnit": "µm",
                "PhysicalSizeY": sy, "PhysicalSizeYUnit": "µm", "PhysicalSizeZ": dz, "PhysicalSizeZUnit": "µm",
                "Channel": {"Name": list(TARGETS)},
                "Plane": {"PositionZ": [(v-z[0])*dz for _ in TARGETS for v in z], "PositionZUnit": ["µm"]*(3*len(z))}}
        files = {}
        for i, (role, name) in enumerate([("W", "working_images512.ome.tif"), ("V", "annotation_view512.ome.tif")]):
            check_cancel(cancel)
            image = np.stack([arrays[role + "_" + t] for t in TARGETS])
            path = temporary / name
            tifffile.imwrite(path, image, ome=True, photometric="minisblack", metadata=meta)
            with tifffile.TiffFile(path) as f:
                if f.series[0].axes != "CZYX" or not np.array_equal(f.asarray(), image):
                    raise RouteError("OME_ROUNDTRIP", "OME readback не сохранил пиксели или оси CZYX.")
                import xml.etree.ElementTree as ET
                pixels = ET.fromstring(f.ome_metadata).find(".//{*}Pixels")
                for axis, value in [("X", sx), ("Y", sy), ("Z", dz)]:
                    if float(pixels.attrib["PhysicalSize" + axis]) != value:
                        raise RouteError("OME_PHYSICAL_METADATA", "OME readback не сохранил физический масштаб.")
                planes = pixels.findall("{*}Plane")
                if len(planes) != 3*len(z) or [float(p.attrib["PositionZ"]) for p in planes] != meta["Plane"]["PositionZ"]:
                    raise RouteError("OME_SOURCE_Z", "OME readback не сохранил наблюдаемые позиции Z.")
            files[name] = file_hash(path)
            if progress:
                progress(i+1, 2, "OME: точные пиксели, CZYX и физические координаты проверены")
        atomic_json(temporary / "image_preparation_manifest.json", {
            "schema": "czi-route.prepared-export/1", "export_revision":2, "id": export_id, **binding,
            "source_scene": scene, "source_file": file_record,
            "source_file_metadata_state": "AVAILABLE" if file_record else "NOT_AVAILABLE_IN_THIS_PROJECT",
            "source_z": z, "core_source_z": core, "relative_z_origin_source_z": z[0],
            "image_roles": {"W": "WORKING_DIGITAL_ADU", "V": "PRESENTATION_ONLY_0_1"},
            "original_manifest": prepared["manifest"], "files": files, "scientific_qualification": False})
        atomic_json(temporary / "viewer_config.json", {
            "schema": "czi-route.image-view/1", "axes": "CZYX", "channels": list(TARGETS),
            "source_z": z, "core_source_z": core, "spacing_zyx_um": [dz, sy, sx],
            "source_z_is_observed": True, "display_interpolation_is_not_acquisition": True,
            "working_units": "DIGITAL_ADU", "V_interval": [0, 1], "model_normalization": False})
        for name in ("image_preparation_manifest.json", "viewer_config.json"):
            files[name] = file_hash(temporary / name)
        saved = {"schema": "czi-route.prepared-export-checks/1", "id": export_id, "state": "READY_TECHNICAL",
                 "files": files, "pixel_roundtrip": True, "axes_roundtrip": True, "physical_roundtrip": True,
                 "scientific_qualification": False}
        atomic_json(temporary / "checks.json", saved)
        check_cancel(cancel)
        for p in temporary.iterdir():
            with p.open("rb") as f:
                os.fsync(f.fileno())
        os.rename(temporary, destination)
        descriptor = os.open(root, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        return dict(saved, path=str(destination.relative_to(project_directory)))
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
