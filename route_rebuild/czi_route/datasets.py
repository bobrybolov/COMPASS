"""Frozen TRAIN geometry datasets; additive records, immutable portable payloads."""
from __future__ import annotations

from dataclasses import dataclass
import io
import json
import os
import re
from pathlib import Path
import shutil
import uuid

import numpy as np
import tifffile

from .core import Cancelled, RouteError, atomic_bytes, atomic_json, file_hash, identity, TARGETS
from .project import now
from .sections import SectionGeometry, extract_section, section_index, tile_section, validate_volumes

SCHEMA = "czi-route.section-dataset/1"
HUMAN_CLASS = "HUMAN_CORRECTED_MODEL_ASSISTED_REFERENCE"


def train_role(role):
    return role in {"TRAIN", "TRAIN_DEVELOPMENT", "DEMO_TRAIN", "DEMO_TRAIN_DEVELOPMENT"}


def inside(root, relative):
    root = Path(root).resolve()
    path = (root / relative).resolve()
    if path == root or not path.is_relative_to(root):
        raise RouteError("DATASET_PATH_ESCAPE", "Артефакт должен находиться внутри своего каталога.")
    return path


def _same(value, expected, code="REFERENCE_INPUT_MISMATCH"):
    if value != expected:
        raise RouteError(code, "Замороженная разметка и её входы больше не совпадают.")


def source_pins():
    path = Path(__file__).parent / "spec/SOURCE_MANIFEST.json"
    manifest = json.loads(path.read_text())
    return {s["source_path"]: s["sha256"] for s in manifest["sources"]
            if any(key in s["source_path"] for key in ("07_YX_annotation", "08_Finetuning", "09_Project_inference", "decisions_and_open_questions"))}


@dataclass(frozen=True)
class ReferenceContext:
    reference: dict
    task: dict
    working: np.ndarray
    labels: np.ndarray
    support: np.ndarray
    geometry: SectionGeometry
    lineage: dict
    engineering: bool
    reference_directory: Path

    def section(self, orientation, index, tile=None):
        result = extract_section(self.working, self.labels, self.support, self.geometry, orientation, index)
        result.metadata.update(reference_id=self.reference["id"], target=self.task["target"],
                               role=self.task["role"], scene_key=self.task["scene_key"],
                               reference_class=self.reference["reference_class"])
        return tile_section(result, tile) if tile is not None else result


def sample_source_digest(member):
    # A missing binding must not be reconstructed from a task or another field.
    value = member.get("source_sha256")
    return value if isinstance(value, str) and re.fullmatch(r"[a-fA-F0-9]{64}", value) else None


def sample_core(member):
    """Return only explicit acquired coordinates, never infer a missing Z interval."""
    z = member.get("core_source_z")
    if (isinstance(z, list) and z and all(type(i) is int and i >= 0 for i in z)
            and all(a < b for a, b in zip(z, z[1:]))):
        return z
    return None


def annotation_task_metadata(project, task, *, training=False):
    """Current frozen membership and W binding; no image or GT file access."""
    if task is None:
        raise RouteError('ANNOTATION_TASK_MISSING','Выбранное задание отсутствует в проекте.')
    if training and not train_role(task.get("role")):
        raise RouteError("CHECK_TRAINING_FORBIDDEN", "Роль задания не допускает чтение для обучения.")
    if task.get("stale"):
        raise RouteError("ANNOTATION_INPUTS_SUPERSEDED", "Изображения или окно задания устарели; прежняя версия сохранена.")
    sample = project.get("sample", "current")
    if not sample or not sample.get("frozen") or sample.get("stale"):
        raise RouteError("FROZEN_SAMPLE_REQUIRED", "Нужен текущий зафиксированный состав TRAIN/CHECK.")
    members = [m for m in sample["selected"] if m["scene_key"] == task["scene_key"]]
    if len(members) != 1 or (training and not train_role(members[0]["role"])):
        raise RouteError("CHECK_TRAINING_FORBIDDEN", "Сцена отсутствует в текущем зафиксированном TRAIN.")
    member = members[0]
    _same(member['role'].removeprefix('DEMO_'), task['role'].removeprefix('DEMO_'))
    if training and (sample_source_digest(member) is None or sample_source_digest(task) is None):
        raise RouteError("TRAIN_SOURCE_SHA_INVALID", "Проверьте SHA-256 исходного CZI для TRAIN и привязку выборки.")
    _same(member["source_sha256"], task["source_sha256"])
    _same(member["core_source_z"], task["source_z"])
    window = project.get('window', task['scene_key'])
    if window is not None:
        from .reference_windows import require_reference_core
        scene = project.get('scene', task['scene_key'])
        if scene is None:
            raise RouteError('REFERENCE_INPUT_MISMATCH', 'Исходная сцена разметки отсутствует.')
        require_reference_core(scene, window, task['source_z'])
    if sample["freeze_id"] not in [task["sample_id"], *task.get("equivalent_sample_ids", [])]:
        raise RouteError("SAMPLE_LINEAGE_CHANGED", "Нужна явная связь задания с текущей версией выборки.")
    prepared = task['prepared']
    current_prepared = project.get('prepared', task['scene_key'])
    if current_prepared is None or current_prepared.get('stale'):
        raise RouteError('PREPARED_IMAGES_MISSING','Нужны актуальные W выбранной сцены.')
    if (current_prepared['artifact']['sha256']!=prepared['artifact']['sha256']
            or identity(current_prepared['manifest'])!=identity(prepared['manifest'])):
        from .working_identity import assert_compatible_receipt
        assert_compatible_receipt(project.directory,prepared,current_prepared,task['target'])
    pm=prepared['manifest']
    _same(pm['source_sha256'],task['source_sha256'])
    _same(pm.get('core_source_z',pm['source_z']),task['source_z'])
    if not set(task['source_z']) <= set(pm['source_z']):
        raise RouteError('REFERENCE_INPUT_MISMATCH','Core отсутствует в закреплённых W.')
    if task['target'] not in TARGETS:
        raise RouteError('TRAINING_TARGET','Неизвестный целевой канал.')
    return member, prepared


def reference_metadata(project, record, *, training=True):
    """Inventory and execution share this metadata gate before GT-file I/O."""
    if record is None:
        raise RouteError('FROZEN_REFERENCE_REQUIRED','Сначала сохраните законченную версию разметки TRAIN.')
    role=record.get('lineage',{}).get('role')
    if training and not train_role(role):
        raise RouteError('CHECK_TRAINING_FORBIDDEN','CHECK не имеет пути экспорта обучающих сечений.')
    task=project.get('annotation_task',record.get('task_id',''))
    member,prepared=annotation_task_metadata(project,task,training=training)
    _same(task['role'],role)
    from .freshness import reference_is_current
    import zlib
    try:
        current = reference_is_current(project, record)
    except (KeyError,TypeError,ValueError,zlib.error) as error:
        raise RouteError('ANNOTATION_STATE_INVALID','Сохранённое состояние черновика повреждено; прежние файлы GT сохранены.') from error
    if not current:
        raise RouteError("REFERENCE_DRAFT_CHANGED", "Разметка изменена после этой frozen версии. Проверьте слои и сохраните новую версию; прежние сечения и потоки остаются в истории.")
    lineage, pm = record['lineage'], prepared['manifest']
    core = [pm['source_z'].index(z) for z in task['source_z']]
    _same(lineage['working_sha256'], identity({'artifact':prepared['artifact']['sha256'],
                                             'array':'W_'+task['target'], 'core':core}))
    for field in ('source_z','target','source_sha256','scene_key'):
        _same(lineage[field], task[field])
    _same(lineage['geometry_hash'], identity(pm['geometry']))
    _same(lineage['preparation_manifest_hash'], identity(pm))
    sy, sx = pm['geometry']['target_spacing_yx_um']
    _same(lineage['spacing_zyx_um'], [pm['spacing_z_um'],sy,sx])
    return task, member, prepared


def annotation_task_status(project, task):
    try:
        annotation_task_metadata(project,task)
        return {'usable':True,'reason':None,'message':'Входы задания совпадают с текущей выборкой.'}
    except RouteError as error:
        return {'usable':False,'reason':error.code,'message':str(error)}
    except (KeyError,TypeError,ValueError) as error:
        return {'usable':False,'reason':'ANNOTATION_TASK_METADATA_INVALID','message':'Неполные метаданные задания: '+str(error)}


def reference_status(project, record, *, training=True):
    """Metadata-only status; file integrity is verified by the actual reader."""
    try:
        reference_metadata(project, record, training=training)
        return {'usable':True, 'reason':None, 'message':'Совпадают текущая выборка, черновик и W.'}
    except RouteError as error:
        return {'usable':False, 'reason':error.code, 'message':str(error)}
    except (KeyError, TypeError, ValueError) as error:
        return {'usable':False, 'reason':'REFERENCE_METADATA_INVALID',
                'message':'Неполные метаданные сохранённой версии: '+str(error)}


def load_reference(project, reference_id):
    """Metadata firewall comes before *any* source artifact/label array access."""
    from .annotation import encode_array
    record = project.get("reference", reference_id)
    task, member, prepared = reference_metadata(project, record)
    directory = inside(project.directory, record["path"])
    manifest = json.loads((directory / "GT_manifest.json").read_text())
    _same(manifest["id"], record["id"])
    _same(manifest["lineage"], record["lineage"])
    if not train_role(manifest["lineage"].get("role")):
        raise RouteError("CHECK_TRAINING_FORBIDDEN", "Роль frozen GT не допускает обучающие производные.")
    required = {"labels.ome.tif", "valid_support.ome.tif", "review.json", "source_task.json", "events.jsonl", "objects.json"}
    if not required.issubset(manifest["files"]):
        raise RouteError("REFERENCE_INCOMPLETE", "В версии разметки не хватает происхождения, review или массивов.")
    for name, digest in manifest["files"].items():
        if file_hash(inside(directory, name)) != digest:
            raise RouteError("FROZEN_REFERENCE_CHANGED", "Повреждён файл неизменяемой разметки.", filename=name)
    frozen_task = json.loads((directory / "source_task.json").read_text())
    for field in ("id", "role", "target", "source_sha256", "source_z", "scene_key"):
        _same(frozen_task[field], task[field])
    _same(frozen_task["prepared"]["artifact"]["sha256"], task["prepared"]["artifact"]["sha256"])
    _same(identity(frozen_task["prepared"]["manifest"]), identity(task["prepared"]["manifest"]))
    lineage = manifest["lineage"]
    pm = prepared["manifest"]
    core = [pm["source_z"].index(z) for z in task["source_z"]]
    artifact = inside(project.directory, prepared["artifact"]["path"])
    if file_hash(artifact) != prepared["artifact"]["sha256"]:
        raise RouteError("ARTIFACT_CHANGED", "Изменились закреплённые рабочие изображения.")
    # Read W only. Presentation V and stored prelabels are not training truth.
    with np.load(artifact, allow_pickle=False) as data:
        working = data["W_" + task["target"]][core]
    if file_hash(artifact) != prepared["artifact"]["sha256"]:
        raise RouteError("ARTIFACT_CHANGED", "Рабочие изображения изменились во время чтения.")
    labels = _volume(directory / "labels.ome.tif", working.shape)
    support = _volume(directory / "valid_support.ome.tif", working.shape)
    review = json.loads((directory / "review.json").read_text())
    if review["reviewed"] != [1] * len(task["source_z"]) or review["source_z"] != task["source_z"]:
        raise RouteError("REVIEW_INCOMPLETE", "Нужен явный обзор каждого core-слоя и фона.")
    geometry = SectionGeometry(tuple(working.shape), tuple(lineage["spacing_zyx_um"]), tuple(task["source_z"]))
    if geometry.shape[1:] != (512, 512):
        raise RouteError("TRAIN_GRID_REQUIRED", "Обучающие сечения требуют полный FOV XY512.")
    validate_volumes(working, labels, support, geometry)
    verification = manifest.get("validation_scope") == "ENGINEERING_GUI_TEST"
    freeze_inputs = {"lineage": lineage, "labels": encode_array(labels), "support": encode_array(support), "review": review["reviewed"]}
    if verification:
        freeze_inputs["validation_scope"] = "ENGINEERING_GUI_TEST"
    _same(identity(freeze_inputs), manifest["id"], "FROZEN_REFERENCE_CHANGED")
    engineering = (verification or project.meta("validation_scope") == "ENGINEERING_GUI_TEST"
                   or task.get("data_kind") == "SYNTHETIC_DEMONSTRATION")
    if not engineering and manifest["reference_class"] != HUMAN_CLASS:
        raise RouteError("HUMAN_REFERENCE_REQUIRED", "Для продуктового набора нужна зафиксированная человеческая разметка.")
    for array in (working, labels, support):
        array.setflags(write=False)
    return ReferenceContext(manifest, task, working, labels, support, geometry, lineage, engineering, directory)


def _volume(path, shape, *, mmap=False):
    array = tifffile.memmap(path) if mmap else tifffile.imread(path)
    if array.shape == tuple(shape):
        return array
    if shape[0] == 1 and array.shape == tuple(shape[1:]):
        return array.reshape(shape)
    raise RouteError("SECTION_ARRAY_GRID", "TIFF имеет другую acquired-сетку или порядок осей.")


def _tiff(path, array, axes, spacing):
    buffer = io.BytesIO()
    metadata = {"axes": axes}
    for axis, step in zip(axes, spacing):
        metadata.update({"PhysicalSize" + axis: step, "PhysicalSize" + axis + "Unit": "µm"})
    tifffile.imwrite(buffer, array, ome=True, photometric="minisblack", metadata=metadata)
    atomic_bytes(path, buffer.getvalue())


def _cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def dataset_identity(context):
    return {"reference_id": context.reference["id"], "lineage": context.lineage,
            "geometry_hash": context.geometry.manifest()["hash"], "source_pins": source_pins(),
            "exporter_sha256": {n: file_hash(Path(__file__).parent / n) for n in ("sections.py", "datasets.py")},
            "scope": "ENGINEERING_TEST_NOT_FOR_TRAINING" if context.engineering else "TRAIN_GEOMETRY_NOT_MODEL_NORMALIZED"}


def export_dataset(context, project_directory, cancel=None, progress=None):
    _cancel(cancel)
    if not train_role(context.task["role"]):
        raise RouteError("CHECK_TRAINING_FORBIDDEN", "CHECK не экспортируется для обучения.")
    inputs = dataset_identity(context)
    dataset_id = identity(inputs)
    root = Path(project_directory) / "datasets" / "sections"
    destination = root / dataset_id
    if destination.exists():
        existing = Dataset(destination)
        _same(existing.manifest["inputs"], inputs, "DATASET_INPUT_CHANGED")
        return dict(existing.manifest, path=str(destination.relative_to(project_directory)))
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / (".writing-" + str(uuid.uuid4()))
    temporary.mkdir()
    atomic_json(temporary / "write_state.json", {"state": "WRITING", "id": dataset_id})
    try:
        index = section_index(context.geometry, context.support, cancel, progress)
        _cancel(cancel)
        files = [("working_core.ome.tif", context.working.astype(np.float32)),
                 ("labels_core.ome.tif", context.labels.astype(np.uint32)),
                 ("valid_support_core.ome.tif", context.support.astype(np.uint8))]
        for i, (name, array) in enumerate(files):
            _cancel(cancel)
            _tiff(temporary / name, array, "ZYX", context.geometry.spacing)
            if progress:
                progress(i + 1, 4, "Сохранение неизменяемых W, разметки и поддержки")
        atomic_json(temporary / "section_index.json", index)
        _cancel(cancel)
        hashes = {n: file_hash(temporary / n) for n in [*(n for n, _ in files), "section_index.json"]}
        manifest = {"schema": SCHEMA, "id": dataset_id, "at": now(), "inputs": inputs,
                    "state": "GEOMETRY_DATASET_FROZEN", "files": hashes, "geometry": context.geometry.manifest(),
                    "reference_id": context.reference["id"], "reference_class": context.reference["reference_class"],
                    "source_task_id": context.task["id"], "scene_key": context.task["scene_key"],
                    "source_sha256": context.task["source_sha256"], "target": context.task["target"], "role": context.task["role"],
                    "engineering_only": context.engineering, "biological_n": 1,
                    "data_kind": context.task.get("data_kind", "REAL_OBSERVATIONS"),
                    "intensity_role": "W_ADU_NOT_MODEL_NORMALIZED", "normalization": None,
                    "training_readiness": "BLOCKED_NORMALIZATION_PROFILE",
                    "support_policy": "FULLY_VALID_INDEPENDENT" if context.support.all() else "UNSUPPORTED_SUPPORT_POLICY",
                    "section_count": index["section_count"], "orientations": index["orientations"],
                    "flow_targets": "NOT_GENERATED_THIS_STAGE", "scientific_qualification": "NOT_ESTABLISHED"}
        manifest["reference_object_count"] = int(np.count_nonzero(np.unique(context.labels)))
        manifest["unknown_voxels"] = int(np.count_nonzero(context.support == 0))
        atomic_json(temporary / "dataset_manifest.json", manifest)
        Dataset(temporary).verify()
        _cancel(cancel)
        atomic_json(temporary / "write_state.json", {"state": "READY_TO_PUBLISH", "id": dataset_id})
        os.replace(temporary, destination)
        parent = os.open(root, os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        if progress:
            progress(4, 4, "Индекс всех сечений сохранён; модельная нормализация остаётся отдельной")
        return dict(manifest, path=str(destination.relative_to(project_directory)))
    except BaseException as error:
        if temporary.exists():
            atomic_json(temporary / "write_state.json", {"state": "CANCELLED" if isinstance(error, Cancelled) else "INCOMPLETE",
                                                        "id": dataset_id, "error": str(error)})
        raise


class Dataset:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.manifest = json.loads((self.directory / "dataset_manifest.json").read_text())
        if self.manifest.get("schema") != SCHEMA or not train_role(self.manifest.get("role")):
            raise RouteError("CHECK_TRAINING_FORBIDDEN", "Набор не является поддержанным производным TRAIN.")
        if identity(self.manifest["inputs"]) != self.manifest["id"]:
            raise RouteError("DATASET_INPUT_CHANGED", "Изменилась идентичность набора.")
        inputs = self.manifest["inputs"]
        for field in ("role", "target", "source_sha256"):
            _same(self.manifest[field], inputs["lineage"][field], "DATASET_INPUT_CHANGED")
        _same(self.manifest["reference_id"], inputs["reference_id"], "DATASET_INPUT_CHANGED")
        _same(self.manifest["engineering_only"], inputs["scope"] == "ENGINEERING_TEST_NOT_FOR_TRAINING", "DATASET_INPUT_CHANGED")
        if not {"working_core.ome.tif", "labels_core.ome.tif", "valid_support_core.ome.tif", "section_index.json"}.issubset(self.manifest["files"]):
            raise RouteError("DATASET_INCOMPLETE", "В наборе не хватает обязательных файлов.")
        self.verify()
        g = self.manifest["geometry"]
        self.geometry = SectionGeometry(tuple(g["acquired_shape_zyx"]), tuple(g["spacing_zyx_um"]), tuple(g["acquired_source_z"]))
        _same(self.geometry.manifest(), g, "DATASET_GEOMETRY_CHANGED")
        _same(g["hash"], inputs["geometry_hash"], "DATASET_GEOMETRY_CHANGED")
        self.index = json.loads((self.directory / "section_index.json").read_text())
        count = sum(self.geometry.shape)
        _same(self.manifest["section_count"], count, "DATASET_INDEX_CHANGED")
        _same(len(self.index["sections"]), count, "DATASET_INDEX_CHANGED")

    def verify(self):
        for name, digest in self.manifest["files"].items():
            if file_hash(inside(self.directory, name)) != digest:
                raise RouteError("DATASET_PAYLOAD_CHANGED", "Повреждён файл сохранённого набора.", filename=name)

    def section(self, orientation, index, tile=None):
        arrays = [_volume(self.directory / n, self.geometry.shape, mmap=True) for n in
                  ("working_core.ome.tif", "labels_core.ome.tif", "valid_support_core.ome.tif")]
        validate_volumes(*arrays, self.geometry)
        result = extract_section(*arrays, self.geometry, orientation, index)
        result.metadata.update(dataset_id=self.manifest["id"], reference_id=self.manifest["reference_id"],
                               target=self.manifest["target"], role=self.manifest["role"])
        return tile_section(result, tile) if tile is not None else result


def export_pair(section, destination, *, engineering_only, flow=None, flow_receipt=None):
    """Standalone TIFFs, support, ID map and optional fresh full-section flows."""
    destination = Path(destination)
    if destination.exists():
        raise RouteError("PAIR_EXISTS", "Выберите новый каталог: существующее сечение не перезаписывается.")
    stage = destination.with_name(".writing-" + destination.name + "-" + str(uuid.uuid4()))
    stage.mkdir(parents=True)
    # OME axes describe rows and columns of this 2D representation, while the
    # physical Z/X/Y basis is explicit in metadata. No projection is made.
    for name, array in (("W.ome.tif", section.image.astype(np.float32)),
                        ("labels_local.ome.tif", section.labels.astype(np.uint32)),
                        ("labels_global.ome.tif", section.global_labels.astype(np.uint32)),
                        ("valid_support.ome.tif", section.support.astype(np.uint8))):
        _tiff(stage / name, array, "YX", section.metadata["spacing_rc_um"])
    atomic_json(stage / "local_to_global.json", section.mapping)
    if flow is not None:
        if flow.shape != (2, *section.image.shape) or not np.isfinite(flow).all() or flow_receipt is None:
            raise RouteError("FLOW_TARGET_OUTPUT", "Потоки должны соответствовать этому сечению и иметь происхождение.")
        for name, array in zip(("flow_row.ome.tif", "flow_column.ome.tif"), flow):
            _tiff(stage / name, array.astype(np.float32), "YX", section.metadata["spacing_rc_um"])
    manifest = dict(section.metadata, schema="czi-route.section-pair/1", engineering_only=engineering_only,
                    intensity_role="W_ADU_NOT_MODEL_NORMALIZED", flow_targets="NOT_GENERATED",
                    training_readiness="BLOCKED_NORMALIZATION_PROFILE",
                    files={p.name: file_hash(p) for p in stage.iterdir() if p.is_file()})
    if flow is not None:
        manifest.update(flow_targets="FRESH_CORRECTED_FULL_SECTION_BEFORE_TILE_CROP", flow_receipt=flow_receipt,
                        flow_basis=["ROW", "COLUMN"], flow_vector_scale=1, loss_flow_multiplier=5)
    atomic_json(stage / "section_manifest.json", manifest)
    os.replace(stage, destination)
    return manifest


def training_coverage(project):
    """Inventory metadata only; CHECK arrays are never consulted."""
    sample = project.get("sample", "current") or {}
    references = [r for r in project.list("reference") if train_role(r.get("lineage", {}).get("role"))
                  and reference_status(project,r)['usable']]
    tasks = {t["id"]: t for t in project.list("annotation_task")}
    rows = []
    selected = [m for m in sample.get("selected", []) if train_role(m["role"])]
    blockers = ["BLOCKED_NORMALIZATION_PROFILE", "FULL_3D_VALIDATOR_NOT_QUALIFIED"]
    for member in selected:
        source_sha = sample_source_digest(member)
        if source_sha is None and "TRAIN_SOURCE_SHA_INVALID" not in blockers:
            blockers.append("TRAIN_SOURCE_SHA_INVALID")
        for target in TARGETS:
            if source_sha is None:
                rows.append(dict(scene_key=member["scene_key"], target=target, role=member["role"],
                                 source_sha256=None, reference_id=None, state="TRAIN_SOURCE_SHA_INVALID"))
                continue
            candidates = [r for r in references if r.get("lineage", {}).get("scene_key") == member["scene_key"]
                          and r.get("lineage", {}).get("target") == target
                          and train_role(r.get("lineage", {}).get("role"))
                          and not tasks.get(r.get("task_id"), {"stale": True}).get("stale", False)]
            candidates.sort(key=lambda r: (r.get("at", ""), r["id"]))
            ref = candidates[-1] if candidates else None
            engineering = (ref is not None and (ref.get("validation_scope") == "ENGINEERING_GUI_TEST"
                           or project.meta("validation_scope") == "ENGINEERING_GUI_TEST"
                           or tasks.get(ref.get("task_id"), {}).get("data_kind") == "SYNTHETIC_DEMONSTRATION"
                           or ref.get("reference_class") != HUMAN_CLASS))
            state = "MISSING_FROZEN_REFERENCE" if ref is None else (
                "ENGINEERING_REFERENCE_ONLY" if engineering else "FROZEN_REFERENCE_AVAILABLE")
            rows.append({"scene_key": member["scene_key"], "target": target, "role": member["role"],
                         "source_sha256": source_sha, "reference_id": ref["id"] if ref else None, "state": state})
    return {"rows": rows, "expected_train_sources": len(selected), "expected_units": len(rows) if sample.get("frozen") else None,
            "frozen_sample": bool(sample.get("frozen") and not sample.get("stale")),
            "training_blockers": blockers,
            "CHECK_array_access": "FORBIDDEN", "biological_n": 1}
