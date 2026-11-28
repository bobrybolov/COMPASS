"""Fresh pinned Cellpose 2D targets from frozen corrected TRAIN components."""
from __future__ import annotations

import importlib.metadata
import json
import os
from pathlib import Path
import uuid

import numpy as np

from .core import RouteError, atomic_json, file_hash, identity

CELLPOSE_DYNAMICS_SHA256 = "6d68cfa5db9bbe788963456bf979e0d178aa6269543a2387374de25cf4838989"
TRAIN_ROLES = {"TRAIN", "TRAIN_DEVELOPMENT", "DEMO_TRAIN", "DEMO_TRAIN_DEVELOPMENT"}


def compute_flow_targets(request, directory):
    lineage = request.get("lineage", {})
    if request.get("role") not in TRAIN_ROLES or lineage.get("role") != request["role"]:
        raise RouteError("CHECK_TRAINING_FORBIDDEN", "CHECK недоступен генератору обучающих потоков.")
    if (not lineage.get("reference_id") or lineage.get("orientation") not in {"YX", "ZX", "ZY"}
            or not lineage.get("geometry_hash") or lineage.get("target") not in {"488_soma", "647_soma", "DAPI_nucleus"}):
        raise RouteError("FLOW_TARGET_LINEAGE", "Нужны frozen GT, ориентация, геометрия и целевой канал.")
    path = Path(request["input_path"])
    if file_hash(path) != request["input_sha256"]:
        raise RouteError("FLOW_TARGET_INPUT_CHANGED", "Изменились метки или поддержка полного сечения.")
    with np.load(path, allow_pickle=False) as data:
        labels, support = data["labels"], data["support"]
    if (labels.ndim != 2 or labels.dtype.kind not in 'ui' or np.any(labels < 0)
            or np.any(labels > np.iinfo(np.uint32).max)
            or labels.shape != support.shape or labels.size > 16_777_216):
        raise RouteError("FLOW_TARGET_GRID", "Нужны целые 2D-компоненты полного сечения в пределах ресурса.")
    if not np.isin(support, [0, 1]).all() or not support.all():
        raise RouteError("UNSUPPORTED_SUPPORT_POLICY", "Потоки для unknown support требуют отдельной политики O07.")
    if file_hash(path) != request["input_sha256"]:
        raise RouteError("FLOW_TARGET_INPUT_CHANGED", "Вход изменился во время чтения.")
    # Import only after role and support guards. No model weights, predictions,
    # raw/prelabel flows, CHECK arrays, or image normalization are involved.
    import torch
    from cellpose import dynamics
    version = importlib.metadata.version("cellpose")
    if version != "4.2.1.1" or file_hash(Path(dynamics.__file__)) != CELLPOSE_DYNAMICS_SHA256:
        raise RouteError("FLOW_BACKEND_MISMATCH", "Нужен закреплённый генератор Cellpose 4.2.1.1 с проверенным кодом.")
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    runtime = {n: importlib.metadata.version(n) for n in ["cellpose", "torch", "numpy", "fastremap", "scipy"]}
    inputs = {"lineage": lineage, "input_sha256": request["input_sha256"],
              "engineering_only": bool(request.get("engineering_only")), "runtime": runtime,
              "device": "cpu", "numerical_profile": "PINNED_STOCK_CPU_FLOAT32_OUTPUT",
              "dynamics_sha256": CELLPOSE_DYNAMICS_SHA256, "bridge_sha256": file_hash(Path(__file__)),
              "call": {"function": "labels_to_flows", "redo_flows": True, "niter": None,
                       "iteration_rule": "PINNED_SOURCE_2_TIMES_MAX_COMPONENT_EXTENT", "return_flows": True}}
    key = identity(inputs)
    root = Path(directory).parent.parent / "training_flow_targets"
    destination = root / key
    if destination.exists():
        manifest = json.loads((destination / "manifest.json").read_text())
        if manifest.get("id") != key or manifest.get("inputs") != inputs or file_hash(destination / 'flow_targets.npz') != manifest['sha256']:
            raise RouteError("FLOW_CACHE_CHANGED", "Повреждён неизменяемый кэш целевых потоков.")
        return dict(manifest, cache_reused=True, artifact_path=str(destination / "flow_targets.npz"))
    # The stock routine may renumber its private copy. Flow vectors depend on
    # shapes; retain an explicit backend-label ↔ source-component association.
    canonical = dynamics.labels_to_flows([labels.copy()], files=None, device=torch.device('cpu'),
                                         redo_flows=True, niter=None, return_flows=True)[0]
    if canonical.shape != (4, *labels.shape) or not np.isfinite(canonical).all():
        raise RouteError("FLOW_TARGET_OUTPUT", "Генератор вернул неполные или неконечные цели.")
    if not np.array_equal(canonical[1] > .5, labels > 0):
        raise RouteError("FLOW_TARGET_FOREGROUND", "Изменилась область foreground исправленной GT.")
    mapping = []
    for object_id in np.unique(labels):
        if not object_id:
            continue
        ids = np.unique(canonical[0][labels == object_id])
        if len(ids) != 1 or ids[0] <= 0:
            raise RouteError("FLOW_TARGET_ID_MAPPING", "Нарушена связь компоненты с backend ID.")
        mapping.append({"local_component_id": int(object_id), "backend_component_id": int(ids[0])})
    if len({row['backend_component_id'] for row in mapping}) != len(mapping):
        raise RouteError("FLOW_TARGET_ID_MAPPING", "Разные компоненты получили один backend ID.")
    if np.any(canonical[2:, labels == 0] != 0):
        raise RouteError("FLOW_BACKGROUND_NONZERO", "На известном фоне получен ненулевой целевой поток.")
    root.mkdir(parents=True, exist_ok=True)
    temporary = root / ('.writing-' + str(uuid.uuid4()))
    temporary.mkdir()
    artifact = temporary / 'flow_targets.npz'
    np.savez_compressed(artifact, flow_rc=canonical[2:].astype(np.float32), foreground=(labels > 0).astype(np.uint8),
                        labels_local=labels.astype(np.uint32), support=support.astype(np.uint8))
    manifest = {"schema": "czi-route.training-flow-targets/1", "id": key, "inputs": inputs,
                "sha256": file_hash(artifact), "shape_rc": list(labels.shape), "component_mapping": mapping,
                "flow_basis": ["ROW", "COLUMN"], "GT_vector_scale": 1, "loss_flow_multiplier": 5,
                "foreground_loss_support": "FULL_KNOWN_SECTION", "generated_before_tile_crop": True,
                "engineering_only": bool(request.get('engineering_only')), "model_weights_loaded": False,
                "scientific_qualification": "NOT_ESTABLISHED", "previous_application_modules":
                [n for n in __import__('sys').modules if n.startswith(('compass_czi63x', 'czi_batch.', 'cziqc.'))]}
    atomic_json(temporary / 'manifest.json', manifest)
    os.replace(temporary, destination)
    return dict(manifest, cache_reused=False, artifact_path=str(destination / 'flow_targets.npz'))
