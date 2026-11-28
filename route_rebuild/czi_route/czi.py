"""Bounded CZI import and scoped XML extraction using aicspylibczi 3.3.1."""
from __future__ import annotations

import hashlib
import importlib.metadata
import itertools
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

from .core import RouteError, TARGETS, check_cancel, file_hash, identity, read_specification


def source_identity(path: Path) -> dict:
    stat = Path(path).stat()
    return {"device": stat.st_dev, "inode": stat.st_ino, "size_bytes": stat.st_size,
            "mtime_ns": stat.st_mtime_ns, "ctime_ns": stat.st_ctime_ns}


def assert_source(record: dict) -> Path:
    path = Path(record["path"])
    if not path.is_file() or source_identity(path) != record["identity"]:
        raise RouteError("SOURCE_CHANGED", "Исходный CZI изменён или недоступен.", path=str(path))
    return path


def strip_namespaces(element: ET.Element) -> ET.Element:
    for node in element.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    return element


def xml_values(root: ET.Element, path: str) -> dict:
    """Absolute scoped paths only; preserve absent versus present-empty."""
    if not path.startswith("/"):
        return {"state": "NOT_XML_FIELD", "values": [], "reason": "BINARY_OR_DERIVED_FIELD"}
    attribute = None
    if "/@" in path:
        path, attribute = path.rsplit("/@", 1)
    prefix = "/" + root.tag
    if path != prefix and not path.startswith(prefix + "/"):
        return {"state": "ABSENT", "values": [], "reason": "SOURCE_SCOPE_NOT_PRESENT"}
    relative = "." + path[len(prefix):]
    nodes = root.findall(relative)
    values = []
    for node in nodes:
        if attribute is not None:
            if attribute in node.attrib:
                values.append(node.attrib[attribute])
        else:
            values.append("" if node.text is None else node.text.strip())
    if not values:
        return {"state": "ABSENT", "values": [], "reason": "ELEMENT_OR_ATTRIBUTE_ABSENT"}
    return {"state": "EMPTY" if all(v == "" for v in values) else "RECORDED", "values": values,
            "reason": "PRESENT_EMPTY_ELEMENT" if all(v == "" for v in values) else None}


def _number(text):
    try:
        value = float(text)
        return value if np.isfinite(value) else None
    except (ValueError, TypeError):
        return None


def resolve_channels(root: ET.Element) -> tuple[list[dict], dict, list[dict]]:
    channels, mapping, errors = [], {}, []
    path = "./Metadata/Information/Image/Dimensions/Channels/Channel"
    for position, element in enumerate(root.findall(path)):
        label = element.attrib.get("Name", "")
        fluor = element.findtext("Fluor", default="")
        actual_id = element.attrib.get("Id")
        match = re.fullmatch(r"Channel:(\d+)", actual_id or "")
        index = int(match.group(1)) if match else None
        candidates = set()
        for value in (label, fluor):
            value = value.casefold()
            candidates.update(t for marker, t in (("488", TARGETS[0]), ("647", TARGETS[1]), ("dapi", TARGETS[2])) if marker in value)
        laser = [_number(x.text) for x in element.findall("./LightSourcesSettings/LightSourceSettings/Wavelength")]
        target = next(iter(candidates)) if len(candidates) == 1 else None
        if target is not None and index is not None and target not in mapping:
            mapping[target] = index
        else:
            errors.append({"code": "CHANNEL_MAPPING_AMBIGUOUS", "channel_id": actual_id,
                           "name": label, "fluor": fluor, "candidate_targets": sorted(candidates)})
        channels.append({"index": index, "xml_position": position, "id": actual_id, "name": label,
                         "fluor": fluor, "actual_laser_wavelength_nm": laser,
                         "target": target, "mapping_basis": "EXPLICIT_FLUOR_AND_CHANNEL_NAME" if target else "UNRESOLVED"})
    if set(mapping) != set(TARGETS) or len(set(mapping.values())) != 3:
        errors.append({"code": "THREE_TARGET_CHANNEL_MAPPING_REQUIRED"})
    return channels, mapping, errors


def _field_dictionary(root: ET.Element, dimensions: list, pixel_type: str, subblocks=()) -> dict:
    spec = read_specification("metadata_protocol_v1_1.json")
    output = {}
    for field in spec["selected_fields"]:
        row = {key: field[key] for key in ("source_path", "scope", "unit_policy")}
        if field["key"] == "binary_dimension_ranges":
            row.update(state="RECORDED", values=dimensions, reason=None)
        elif field["key"] == "binary_pixel_type":
            row.update(state="RECORDED", values=[pixel_type], reason=None)
        elif field["scope"] == "subblock / plane":
            values = [{"coordinates": block["coordinates"], **xml_values(strip_namespaces(ET.fromstring(block["xml"])), field["source_path"])} for block in subblocks]
            states = {v['state'] for v in values}
            state = 'RECORDED' if 'RECORDED' in states else 'EMPTY' if 'EMPTY' in states else 'ABSENT'
            reason = (None if state == 'RECORDED' else 'PRESENT_EMPTY_ELEMENT' if state == 'EMPTY'
                      else 'NO_VALUE_IN_AVAILABLE_SUBBLOCKS' if values else 'NO_SUBBLOCK_METADATA')
            row.update(state=state, values=values, reason=reason)
        else:
            row.update(xml_values(root, field["source_path"]))
        output[field["key"]] = row
    return output


def bind_scene_channels(scene, file_record, mapping):
    indices = {c["index"] for c in file_record["channels"] if c["index"] is not None}
    if set(mapping) != set(TARGETS) or len(set(mapping.values())) != 3 or not set(mapping.values()) <= indices:
        raise RouteError("CHANNELS_NOT_ONE_TO_ONE", "Каждому target нужен отдельный реальный канал.")
    errors = [e for e in scene["errors"] if e["code"] not in {"CHANNEL_MAPPING_AMBIGUOUS", "THREE_TARGET_CHANNEL_MAPPING_REQUIRED",
              "PLANE_COVERAGE_GAP_OR_DUPLICATE", "FOCUS_POSITIONS_MISSING", "FOCUS_STEP_MISMATCH"}]
    focus, coverage = {}, {}
    for target,ci in mapping.items():
        positions,counts = [],[]
        for z in scene["source_z"]:
            hits = [b for b in file_record["subblocks"] if b["coordinates"].get("C",0)==ci and b["coordinates"].get("Z",0)==z
                    and all(b["coordinates"].get(a,0)==v for a,v in scene["selectors"].items())]
            positions.append(hits[0]["focus_native"] if len(hits)==1 else None);counts.append(len(hits))
        focus[target] = positions
        coverage[target] = {"expected":len(counts),"counts_by_z":counts,"complete":all(c==1 for c in counts)}
        if not coverage[target]["complete"]:errors.append({"code":"PLANE_COVERAGE_GAP_OR_DUPLICATE","target":target})
        if any(v is None for v in positions):errors.append({"code":"FOCUS_POSITIONS_MISSING","target":target})
        elif scene["spacing_xyz_um"][2] is not None and not np.all(np.abs(np.diff(positions)-scene["spacing_xyz_um"][2])<=1e-5):
            errors.append({"code":"FOCUS_STEP_MISMATCH","target":target})
    return dict(scene,channel_map=mapping,channel_mapping_basis="EXPLICIT_OPERATOR_MAPPING",focus_positions=focus,
                coverage=coverage,errors=errors,state="METADATA_READY" if not errors else "METADATA_REQUIRES_ATTENTION")


def import_czi(path: Path, cancel=None, progress=None, *, calculate_hash=True) -> dict:
    from aicspylibczi import CziFile
    if importlib.metadata.version("aicspylibczi") != "3.3.1":
        raise RouteError("READER_VERSION_MISMATCH", "Нужен закреплённый aicspylibczi 3.3.1.")
    path = Path(path).expanduser().resolve(strict=True)
    if not path.is_file() or path.name.startswith("._") or path.suffix.casefold() != ".czi" or "63x" not in path.name.casefold():
        raise RouteError("INPUT_FILTER", "Нужен CZI с 63x в имени; служебные ._ файлы исключены.")
    before = source_identity(path)
    check_cancel(cancel)
    if progress:
        progress(0, 0, "Чтение метаданных CZI")
    reader = CziFile(str(path))
    try:
        dimensions = [{k: list(v) for k, v in shape.items()} for shape in reader.get_dims_shape()]
        root = strip_namespaces(reader.meta)
        xml = ET.tostring(root, encoding="unicode")
        channels, channel_map, errors = resolve_channels(root)
        spacing = []
        for axis in "XYZ":
            value = _number(root.findtext(f"./Metadata/Scaling/Items/Distance[@Id='{axis}']/Value"))
            spacing.append(value * 1e6 if value is not None and value > 0 else None)
        if any(v is None for v in spacing):
            errors.append({"code": "PHYSICAL_SCALE_MISSING", "spacing_xyz_um": spacing})
        mosaic = bool(reader.is_mosaic())
        if mosaic:
            errors.append({"code": "MOSAIC_REQUIRES_TILE_PROFILE", "message": "Метаданные сохранены; обработка мозаики требует отдельного tile-профиля."})
        subblocks = []
        for coordinates, block_xml in reader.read_subblock_metadata(unified_xml=False):
            check_cancel(cancel)
            if isinstance(block_xml, bytes):
                block_xml = block_xml.decode("utf-8")
            block = strip_namespaces(ET.fromstring(block_xml))
            subblocks.append({"coordinates": {k: int(v) for k, v in coordinates.items()},
                              "xml": block_xml,
                              "focus_native": _number(block.findtext("./Tags/FocusPosition")),
                              "tags": {node.tag: node.text for node in block.findall("./Tags/*")}})
        if progress:
            progress(0, 0, "Проверка контрольной суммы источника")
        def hash_progress(completed, total):
            # MiB counters fit Qt's signed 32-bit progress range even for large CZI.
            unit = 1024**2
            done, size = (completed + unit - 1) // unit, (total + unit - 1) // unit
            progress(done, size, f"Проверка источника: {done} / {size} МиБ · SHA256")
        digest = file_hash(path, cancel, progress=hash_progress if progress else None) if calculate_hash else None
        identifier = identity({"path": str(path), "size_bytes": before["size_bytes"], "mtime_ns": before["mtime_ns"]})
        scenes = []
        names = {int(e.attrib["Index"]): e.attrib.get("Name") for e in root.findall("./Metadata/Information/Image/Dimensions/S/Scenes/Scene") if "Index" in e.attrib}
        for shape in dimensions:
            selectors = {axis: list(range(*bounds)) for axis, bounds in shape.items() if axis not in "XYZCMA"}
            axes = sorted(selectors)
            if np.prod([len(selectors[a]) for a in axes], dtype=np.int64) > 100000:
                raise RouteError("TOO_MANY_SELECTORS", "Слишком большой набор координат сцены.")
            combinations = itertools.product(*(selectors[a] for a in axes)) if axes else [()]
            for combination in combinations:
                fixed = dict(zip(axes, combination))
                si = fixed.get("S", 0)
                box = reader.get_scene_bounding_box(si) if not mosaic else None
                yx = [int(box.h), int(box.w)] if box is not None else [shape["Y"][1] - shape["Y"][0], shape["X"][1] - shape["X"][0]]
                source_z = list(range(*shape.get("Z", [0, 1])))
                focus = {}
                coverage = {}
                for target, ci in channel_map.items():
                    positions, counts = [], []
                    for z in source_z:
                        hits = [b for b in subblocks if b["coordinates"].get("C", 0) == ci and b["coordinates"].get("Z", 0) == z
                                and all(b["coordinates"].get(a, 0) == v for a, v in fixed.items())]
                        counts.append(len(hits))
                        positions.append(hits[0]["focus_native"] if len(hits) == 1 else None)
                    focus[target] = positions
                    coverage[target] = {"expected": len(source_z), "counts_by_z": counts,
                                        "complete": all(count == 1 for count in counts)}
                scene_errors = list(errors)
                if any(not r["complete"] for r in coverage.values()):
                    scene_errors.append({"code": "PLANE_COVERAGE_GAP_OR_DUPLICATE"})
                if spacing[2] is not None:
                    for target, positions in focus.items():
                        if any(x is None for x in positions):
                            scene_errors.append({"code": "FOCUS_POSITIONS_MISSING", "target": target})
                        elif len(positions) > 1 and not np.all(np.abs(np.diff(positions) - spacing[2]) <= 1e-5):
                            scene_errors.append({"code": "FOCUS_STEP_MISMATCH", "target": target})
                scene_key = identity({"file_id": identifier, "selectors": fixed})
                scenes.append({"id": scene_key, "scene_key": scene_key, "file_id": identifier,
                               "source_sha256": digest, "file_name": path.name, "name": names.get(si) or f"S{si}",
                               "selectors": fixed, "shape_yx": yx, "source_z": source_z,
                               "channel_map": channel_map, "spacing_xyz_um": spacing,
                               "focus_positions": focus, "coverage": coverage,
                               "errors": scene_errors, "state": "METADATA_READY" if not scene_errors else "METADATA_REQUIRES_ATTENTION",
                               "biological_n_increment": 0})
        if source_identity(path) != before:
            raise RouteError("SOURCE_CHANGED_DURING_IMPORT", "CZI изменился во время импорта.")
        return {"schema": "czi-route.czi-import/1", "file": {"id": identifier, "path": str(path),
                "identity": before, "content_sha256": digest, "reader": "aicspylibczi/3.3.1",
                "pixel_type": reader.pixel_type, "mosaic": mosaic, "dimensions": dimensions,
                "channels": channels, "channel_map": channel_map, "spacing_xyz_um": spacing,
                "metadata_xml": xml, "metadata_sha256": hashlib.sha256(xml.encode()).hexdigest(),
                "field_dictionary": _field_dictionary(root, dimensions, reader.pixel_type, subblocks),
                "subblocks": subblocks, "errors": errors}, "scenes": scenes,
                "scientific_qualification": False}
    finally:
        del reader


def read_scene(file_record: dict, scene: dict, cancel=None, progress=None, *, maximum_bytes=512 * 1024**2) -> dict[str, np.ndarray]:
    from aicspylibczi import CziFile
    path = assert_source(file_record)
    if set(scene["channel_map"]) != set(TARGETS):
        raise RouteError("CHANNEL_MAPPING_REQUIRED", "Сначала подтвердите соответствие трёх каналов.")
    if file_record["mosaic"]:
        raise RouteError("MOSAIC_REQUIRES_TILE_PROFILE", "Обработка мозаики без отдельного tile-профиля запрещена.")
    n, (height, width) = len(scene["source_z"]), scene["shape_yx"]
    if 3 * n * height * width * 2 > maximum_bytes:
        raise RouteError("STACK_MEMORY_BUDGET", "Стек превышает заданный бюджет памяти.", required_bytes=3 * n * height * width * 2)
    reader = CziFile(str(path))
    arrays = {}
    try:
        for ti, target in enumerate(TARGETS):
            planes = []
            for zi, z in enumerate(scene["source_z"]):
                check_cancel(cancel)
                constraints = dict(scene["selectors"], C=scene["channel_map"][target], Z=z)
                data, axes = reader.read_image(**constraints)
                # Explicitly remove only singleton non-spatial axes. Never a
                # general squeeze that could erase a singleton Y or X axis.
                axis_names = [a for a, _ in axes]
                for axis in range(len(axis_names) - 1, -1, -1):
                    if axis_names[axis] not in {"Y", "X"}:
                        if data.shape[axis] != 1:
                            raise RouteError("UNSELECTED_BINARY_AXIS", "Не выбрана бинарная координата CZI.", axis=axis_names[axis])
                        data = np.take(data, 0, axis=axis)
                        axis_names.pop(axis)
                if axis_names != ["Y", "X"] or data.shape != (height, width) or data.dtype != np.uint16:
                    raise RouteError("UNSUPPORTED_NATIVE_LAYOUT", "Ожидалась нативная uint16 YX плоскость.", axes=axis_names, shape=list(data.shape), dtype=str(data.dtype))
                planes.append(data)
                if progress:
                    progress(ti * n + zi + 1, 3 * n, "Чтение нативных слоёв")
            arrays[target] = np.stack(planes)
        assert_source(file_record)
        return arrays
    finally:
        del reader
