"""Read data formats only. No source program, plugin or pickle is loaded."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import tifffile

from .core import RouteError, TARGETS, MODEL_SHA256, check_cancel, file_hash, identity
from .geometry import physical_grid

ACCEPTED_CONFIG = "793abd949e83daccdd7a6ca97e3231e0d7865251e19b32587a13c18b4c982df8"
ACCEPTED_FREEZE = "b89f06469c028f69d70e2f5dd785781fcfcf7f364d429e83769571275548a2ce"
ACCEPTED_TASKS = "a60497dda4afbb2ec115319152c8458aa1e92ddfe49c8d68eec025a1d9ad40b6"
OWNER_ACCEPTANCE = "8a906b952df3ad5a58072e488e75f3d1fcb576ed6470a9a55c021d1da5dbbe97"
PRELIMINARY = "OWNER_ACCEPTED_PRELIMINARY_PROFILE"


def verified_path(base: Path, item: dict, cancel=None) -> Path:
    path = Path(item["path"]).expanduser()
    if not path.is_absolute():
        path = base / path
    if not path.is_file() or file_hash(path, cancel) != item["sha256"]:
        raise RouteError("IMPORTED_ARTIFACT_CHANGED", "Импортируемый файл отсутствует или изменён.", path=str(path))
    if item.get("bytes") is not None and path.stat().st_size != item["bytes"]:
        raise RouteError("IMPORTED_ARTIFACT_SIZE", "Размер файла не соответствует манифесту.", path=str(path))
    return path


def verified_json(base, item, cancel=None):
    return json.loads(verified_path(base, item, cancel).read_text())


def import_external_measurements(path: Path, scenes: list[dict], cancel=None, progress=None) -> dict:
    """Re-read pinned object S/B/C/D, never the previous calculated Q score."""
    config = json.loads(path.read_text())
    if config.get("schema") == "czi-route.components/1":
        # The portable scalar package must retain the same native bindings as
        # the fully pinned source-data reader below; it cannot replace a native
        # record with its earlier metadata-only snapshot.
        native = [s for s in scenes if s.get("state") in {"METADATA_READY", "METADATA_REQUIRES_ATTENTION"}]
        bindings, incoming = {}, []
        for scene in config.get("imported_scenes", []):
            matches = []
            for current in native:
                axes = set(scene.get("selectors", {})) | set(current.get("selectors", {}))
                if (scene["source_sha256"] == current["source_sha256"] and
                        all(scene.get("selectors", {}).get(a,0) == current.get("selectors", {}).get(a,0) for a in axes)):
                    matches.append(current)
            if len(matches) > 1:
                raise RouteError("DUPLICATE_NATIVE_SCENE", "Несколько нативных записей относятся к одной сцене CZI.")
            if not matches:
                incoming.append(scene)
                continue
            current = matches[0]
            if scene["channel_map"] != current["channel_map"]:
                raise RouteError("IMPORTED_CHANNEL_MAPPING_MISMATCH", "Соответствие каналов нативной сцены отличается от сохранённых измерений.")
            if scene["shape_yx"] != current["shape_yx"] or scene["spacing_xyz_um"] != current["spacing_xyz_um"]:
                raise RouteError("MEASUREMENT_GEOMETRY_MISMATCH", "Физическая геометрия нативной сцены отличается от сохранённых измерений.")
            bindings[scene["id"]] = current
        config["imported_scenes"] = incoming
        for record in config["scenes"]:
            current = bindings.get(record["scene_key"])
            if current:
                if (record.get("source_sha256") != current["source_sha256"] or
                        not set(record.get("expected_z", [])) <= set(current["source_z"])):
                    raise RouteError("MEASUREMENT_SOURCE_MISMATCH", "Источник или приобретённые Z измерений не соответствуют нативной сцене.")
                record["scene_key"] = current["id"]
        changed = {old: current["id"] for old,current in bindings.items() if old != current["id"]}
        if changed:
            config.setdefault("import_provenance", {})["native_scene_bindings"] = changed
        return config
    if config.get("schema") != "czi63x-external-scalar-recompute-plan/1":
        raise RouteError("UNSUPPORTED_MEASUREMENT_DATA", "Неизвестный формат закреплённых измерений.")
    pins = config["inputs"]
    data = {name: verified_json(path.parent, pins[name], cancel) for name in
            ("rank2", "planes", "prior_component_pins", "run_settings", "preparation_index", "score_evidence")}
    baseline = Path(config["source_run"])
    profiles = {(c["key"], c["target"]): c for c in data["rank2"]["channels"]}
    geometry = {s["scene_key"]: s for s in data["preparation_index"]}
    settings = {s["key"]: s for s in data["run_settings"]["scenes"]}
    manifests = {(e["key"], e["target"]): e for e in data["score_evidence"]}
    existing = {(s["source_sha256"], s.get("selectors", {}).get("S", 0)): s for s in scenes}
    imported_scenes, channel_records = {}, {}
    accepted = file_hash(path) == ACCEPTED_CONFIG
    for number, plane in enumerate(data["planes"]):
        check_cancel(cancel)
        old_key = f"{plane['file_id']}_S{plane['scene']:03d}"
        target = plane["target"]
        item = settings[old_key]
        geom = geometry[old_key]
        digest = geom["source_CZI_sha256"]
        scene = existing.get((digest, plane["scene"]))
        if scene is not None and scene["channel_map"] != {t:v["index"] for t,v in item["channels"].items()}:
            raise RouteError("IMPORTED_CHANNEL_MAPPING_MISMATCH", "Соответствие каналов текущей сцены отличается от исходных измерений.")
        if scene is None:
            scene = imported_scenes.setdefault(old_key, {
                "id": old_key, "scene_key": old_key, "file_id": plane["file_id"],
                "source_sha256": digest, "file_name": Path(item["source"]).name,
                "name": item["scene_name"], "selectors": {"S": plane["scene"]},
                "shape_yx": [item["ny"], item["nx"]],
                "source_z": list(range(item["zlo"], item["zlo"] + item["nz"])),
                "spacing_xyz_um": [item["sx"], item["sy"], item["dz"]],
                "channel_map": {t: v["index"] for t, v in item["channels"].items()},
                "focus_positions": {}, "coverage": {}, "errors": [{"code": "NATIVE_SOURCE_NOT_IMPORTED"}],
                "state": "IMPORTED_MEASUREMENTS_ONLY", "biological_n_increment": 0,
                "import_lineage": {"config_sha256": file_hash(path), "preparation_index": pins["preparation_index"]}})
        key = (scene["id"], target)
        if key not in channel_records:
            profile = profiles[(old_key, target)]
            evidence = manifests[(old_key, target)]
            manifest = verified_json(path.parent, {"path": evidence["manifest"], "sha256": evidence["manifest_sha256"]}, cancel)
            summary_path = verified_path(path.parent, {"path": evidence["summary"], "sha256": evidence["summary_sha256"]}, cancel)
            if profile["profile"] != plane["score_profile"]:
                raise RouteError("MEASUREMENT_PROFILE_MISMATCH", "Профиль плоскости не соответствует каналу.")
            channel_records[key] = {
                "scene_key": scene["id"], "source_sha256": digest, "target": target,
                "profile_id": profile["profile"], "model_sha256": data["run_settings"]["model_sha256"],
                "candidate_hash": identity(manifest), "probe_profile_hash": identity(profile["probes"]),
                "expected_z": scene["source_z"], "core_source_z": geom["core_source_Z_0based"],
                "planes": [], "source_flags": profile["flags"], "source_qualified": False,
                "admission": PRELIMINARY if accepted and profiles[(old_key, "DAPI_nucleus")]["profile"] == "da14fbb0ac1080d2d1b8" else "PRELIMINARY_UNQUALIFIED",
                "source_summary_sha256": file_hash(summary_path), "original_scene_key": old_key}
        relative = plane["objects_target"]
        if relative not in data["prior_component_pins"]:
            raise RouteError("OBJECT_FILE_NOT_PINNED", "Не закреплён файл target-компонентов.", path=relative)
        objects = verified_json(baseline, {"path": relative, "sha256": data["prior_component_pins"][relative]}, cancel)
        if not isinstance(objects, list) or len(objects) != plane["target_count"]:
            raise RouteError("OBJECT_ROSTER_MISMATCH", "Количество target-кандидатов не соответствует перечню.")
        converted = []
        for obj in objects:
            reasons = {"C": obj.get("contrast_reason") or "CONTRAST_UNAVAILABLE",
                       "B": obj.get("boundary_reason") or "BOUNDARY_UNAVAILABLE",
                       "S": "PROBE_UNAVAILABLE", "D": "PROBE_UNAVAILABLE"}
            converted.append({"id": obj["object_id"], **{k: obj.get(k) for k in ("S", "B", "C", "D")}, "reasons": reasons})
        channel_records[key]["planes"].append({"source_z": plane["source_z"], "objects": converted,
            "roster_complete": plane["status"] in {"COMPLETE", "PARTIAL", "NO_BASELINE_CANDIDATES"},
            "source_status": plane["status"], "source_objects_sha256": data["prior_component_pins"][relative]})
        if progress and number % 30 == 0:
            progress(number + 1, len(data["planes"]), "Чтение закреплённых S/B/C/D")
    return {"schema": "czi-route.components/1", "scenes": list(channel_records.values()),
            "imported_scenes": list(imported_scenes.values()),
            "import_provenance": {"configuration_sha256": file_hash(path), "source_data_pins": pins,
                                  "previous_program_executed": False, "scientific_qualification": False}}


def load_prepared_bundle(path: Path, scene: dict) -> tuple[dict, dict]:
    bundle = json.loads(path.read_text())
    if bundle.get("schema") != "czi-route.prepared-bundle/1":
        raise RouteError("UNSUPPORTED_PREPARED_BUNDLE", "Нужен манифест czi-route.prepared-bundle/1.")
    manifest = bundle["manifest"]
    from .prepared import validate_binding, validate_images
    validate_binding(manifest, scene, strict=True)
    if set(bundle.get("arrays", {})) != {role+"_"+t for t in TARGETS for role in ("W", "V")}:
        raise RouteError("PREPARED_IMAGE_ROSTER", "На этапе W/V импортируются только шесть image-массивов; маски имеют отдельный маршрут аннотации.")
    arrays = {}
    for key, record in bundle["arrays"].items():
        source = verified_path(path.parent, record)
        with np.load(source, allow_pickle=False) as archive:
            arrays[key] = archive[record.get("key", key)]
    validate_images(arrays, manifest["source_z"])
    manifest = dict(manifest, imported_bundle_sha256=file_hash(path))
    return arrays, manifest


def import_annotation_bundle(path: Path, project, cancel=None, progress=None) -> int:
    """Only immutable task/image/label inputs; previous edit stores are ignored."""
    package = json.loads(path.read_text())
    if package.get("schema") != "czi63x-local-annotation-tasks/1" or file_hash(path) != ACCEPTED_TASKS:
        raise RouteError("UNSUPPORTED_ANNOTATION_INPUT", "Выберите закреплённый data/tasks.json принятой партии.")
    freeze_path = path.parent.parent / "SELECTION_FREEZE_V2.json"
    if file_hash(freeze_path) != ACCEPTED_FREEZE or package["owner_acceptance_sha256"] != OWNER_ACCEPTANCE:
        raise RouteError("ANNOTATION_SCOPE_MISMATCH", "Идентичность принятого состава не совпадает.")
    freeze = json.loads(freeze_path.read_text())
    verified_path(path.parent, {"path": "GEOMETRY.json", "sha256": "b9dbec1899ba9f8caeb2b243413cca8cc802f1866db94a1b79d4ff75c6970ba1"}, cancel)
    config_path = path.parents[2] / "frozen_run_config_v2.json"
    config = verified_json(config_path.parent, {"path": str(config_path), "sha256": ACCEPTED_CONFIG}, cancel)
    settings = verified_json(config_path.parent, config["inputs"]["run_settings"], cancel)
    if settings["model_sha256"] != MODEL_SHA256:
        raise RouteError("PRELABEL_MODEL_MISMATCH", "Происхождение исходной предразметки не совпадает с закреплёнными весами.")
    selected = {s["scene_key"]: s for s in freeze["selected"]}
    if len(package["tasks"]) != 18 or len(selected) != 6:
        raise RouteError("ANNOTATION_ROSTER_MISMATCH", "Ожидаются 18 заданий шести сцен.")
    groups = defaultdict(list)
    for task in package["tasks"]:
        groups[task["scene_key"]].append(task)
    # Validate every input before making a project metadata change.
    prepared_records, task_records, scene_records = [], [], []
    for number, (scene_key, tasks) in enumerate(groups.items()):
        check_cancel(cancel)
        if scene_key not in selected or {t["target"] for t in tasks} != set(TARGETS):
            raise RouteError("ANNOTATION_TARGET_ROSTER", "Перечень каналов или сцен не соответствует заморозке.")
        first, chosen = tasks[0], selected[scene_key]
        if first["source_Z"] != chosen["core_source_Z_0based"]:
            raise RouteError("ANNOTATION_Z_MISMATCH", "Z задания не соответствует замороженному окну.")
        working_path = verified_path(path.parent, {"path": first["working_path"], "sha256": first["working_sha256"]}, cancel)
        view_path = verified_path(path.parent, {"path": first["view_path"], "sha256": first["view_sha256"]}, cancel)
        with tifffile.TiffFile(working_path) as f:
            if f.series[0].axes != "CZYX":
                raise RouteError("ANNOTATION_IMAGE_AXES", "Нужны явно записанные CZYX оси.")
            working = f.asarray()
        with tifffile.TiffFile(view_path) as f:
            if f.series[0].axes != "CZYX":
                raise RouteError("ANNOTATION_IMAGE_AXES", "Нужны явно записанные CZYX оси.")
            view = f.asarray()
        expected = (3, len(first["source_Z"]), 512, 512)
        if working.shape != expected or view.shape != expected or not np.isfinite(working).all() or not np.isfinite(view).all():
            raise RouteError("ANNOTATION_IMAGE_GEOMETRY", "Неверная геометрия или значения W/V.")
        if view.min() < 0 or view.max() > 1:
            raise RouteError("DISPLAY_RANGE", "V должен находиться в [0,1].")
        spacing = first["spacing_zyx_um"]
        if not np.allclose(np.asarray(spacing[1:]) * 512, first["FOV_yx_um"], rtol=1e-9):
            raise RouteError("ANNOTATION_FOV_MISMATCH", "Поле обзора не соответствует физическому шагу.")
        # Source native geometry is in the separately pinned frozen geometry data.
        geometries = json.loads((path.parent / "GEOMETRY.json").read_text())
        geom = next(g for g in geometries if g["scene_key"] == scene_key)
        geometry = physical_grid(tuple(geom["native_yx"]), tuple(geom["native_spacing_yx_um"]))
        if not np.allclose(geometry["target_spacing_yx_um"], spacing[1:], rtol=1e-10):
            raise RouteError("ANNOTATION_GEOMETRY_MISMATCH", "Сетка 512 не соответствует нативной геометрии.")
        arrays = {}
        for ci, target in enumerate(TARGETS):
            task = next(t for t in tasks if t["target"] == target)
            if task["role"] != chosen["assigned_role"] or task["source_Z"] != first["source_Z"]:
                raise RouteError("ANNOTATION_ROLE_MISMATCH", "Роль или Z канала не совпадают.")
            labels_path = verified_path(path.parent, {"path": task["initial_labels_path"], "sha256": task["initial_labels_sha256"]}, cancel)
            with np.load(labels_path, allow_pickle=False) as archive:
                labels = archive["labels"]
            if labels.shape != expected[1:] or labels.dtype != np.uint32:
                raise RouteError("ANNOTATION_LABEL_GRID", "Предразметка должна быть uint32 ZYX.")
            arrays["W_" + target], arrays["V_" + target] = working[ci].astype(np.float32), view[ci].astype(np.float32)
            arrays["labels_" + target] = labels
        manifest = {"schema": "czi-route.prepared/1", "source_sha256": chosen["source_unit"],
            "source_z": first["source_Z"], "spacing_z_um": spacing[0], "geometry": geometry,
            "scientific_qualification": False, "scope": "OWNER_ACCEPTED_PRELIMINARY_DEVELOPMENT",
            "source_annotation_scope": "LOCAL_MAC_ANNOTATION_ONLY",
            "current_use": "UBUNTU_ENGINEERING_REVIEW_ONLY" if sys.platform.startswith("linux") else "LOCAL_MAC_ANNOTATION",
            "initial_prediction_model_sha256": MODEL_SHA256,
            "import": {"tasks_sha256": ACCEPTED_TASKS, "freeze_sha256": ACCEPTED_FREEZE,
                       "working_sha256": first["working_sha256"], "view_sha256": first["view_sha256"],
                       "prelabels": [{"target": t["target"], "sha256": t["initial_labels_sha256"],
                                      "mapping": t["label_mapping"], "lost_IDs": t["lost_IDs"]} for t in tasks]}}
        artifact = project.save_arrays(arrays, manifest)
        prepared = {"scene_key": scene_key, "manifest": manifest, "artifact": artifact}
        prepared_records.append(prepared)
        scene_records.append({"id": scene_key, "scene_key": scene_key, "file_id": scene_key.split("_S")[0],
            "name": first["scene_name"], "file_name": first["file"], "source_sha256": chosen["source_unit"],
            "shape_yx": geom["native_yx"], "source_z": first["source_Z"], "selectors": {"S": chosen["scene"]},
            "spacing_xyz_um": [geom["native_spacing_yx_um"][1], geom["native_spacing_yx_um"][0], spacing[0]],
            "channel_map": {t["target"]: t["channel_index"] for t in tasks}, "focus_positions": {}, "coverage": {},
            "errors": [{"code": "NATIVE_SOURCE_NOT_IMPORTED"}], "state": "PRELIMINARY_ANNOTATION_INPUT", "biological_n_increment": 0})
        for task in tasks:
            task_id = identity({"source_tasks": ACCEPTED_TASKS, "task": task["id"]})
            task_records.append({"id": task_id, "scene_key": scene_key, "name": first["file"] + " · " + first["scene_name"] + " · " + task["target"],
                "target": task["target"], "role": task["role"], "source_z": task["source_Z"],
                "sample_id": ACCEPTED_FREEZE, "source_sha256": chosen["source_unit"], "prepared": prepared,
                "source_task_id": task["id"], "input_status": "IMPORTED_UNREVIEWED"})
            task_records[-1]["annotation_scope"] = manifest["current_use"]
        if progress:
            progress(number + 1, 6, "Импорт изображений и предразметки")
    records = [("scene", s["id"], s) for s in scene_records if project.get("scene", s["id"]) is None]
    records += [("prepared", p["scene_key"], p) for p in prepared_records]
    records += [("annotation_task", t["id"], t) for t in task_records]
    records.append(("imported_sample", ACCEPTED_FREEZE, {"original_freeze": freeze, "tasks_sha256": ACCEPTED_TASKS,
                    "scientific_qualification": False, "previous_annotation_state_imported": False}))
    project.put_many(records)
    return len(task_records)
