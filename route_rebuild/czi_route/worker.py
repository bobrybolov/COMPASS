"""Fresh isolated reader/model worker. No imports from prior applications."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import sys
import uuid
from pathlib import Path

import numpy as np

from .core import RouteError, atomic_json, file_hash, identity


def assistance(request: dict, directory: Path) -> dict:
    import torch
    from micro_sam import util, prompt_based_segmentation as prompts
    if importlib.metadata.version("micro-sam") != "1.8.14":
        raise RouteError("MICROSAM_VERSION_MISMATCH", "Нужна micro-sam 1.8.14.")
    checkpoint = Path(request["checkpoint"]).expanduser().resolve(strict=True)
    digest = file_hash(checkpoint)
    if digest != request["checkpoint_sha256"]:
        raise RouteError("ASSISTANCE_WEIGHT_MISMATCH", "Изменились веса помощника.")
    import xxhash
    registered = xxhash.xxh128()
    with checkpoint.open("rb") as stream:
        while chunk := stream.read(4 * 1024 * 1024):
            registered.update(chunk)
    if registered.hexdigest() != "fe9252a29f3f4ea53c15a06de471e186":
        raise RouteError("ASSISTANCE_MODEL_NOT_VIT_B_LM", "Файл не совпадает с закреплённой моделью microSAM vit_b_lm.")
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    input_path = Path(request["image_path"])
    if file_hash(input_path) != request["input_arrays_sha256"]:
        raise RouteError("ASSISTANCE_INPUT_CHANGED", "Изменились закреплённые входы помощника.")
    with np.load(input_path, allow_pickle=False) as source:
        image = source["image"]
        mask = source["mask"] if "mask" in source else None
    if file_hash(input_path) != request["input_arrays_sha256"]:
        raise RouteError("ASSISTANCE_INPUT_CHANGED", "Входы помощника изменились во время чтения.")
    conversion = request["conversion"]
    low, high = conversion["low"], conversion["high"]
    if not np.isfinite(image).all() or not np.isfinite([low, high]).all() or high <= low:
        raise RouteError("SAM_CONVERSION_INVALID", "Нужна закреплённая шкала working image для SAM.")
    normalized = np.rint(np.clip((image.astype(np.float64) - low) / (high - low), 0, 1) * 255).astype(np.uint8)
    predictor = util.get_sam_model(model_type="vit_b_lm", checkpoint_path=str(checkpoint), device="cpu")
    cache_root = directory.parent.parent / "microsam_embeddings"
    cache_root.mkdir(parents=True, exist_ok=True)
    image_hash = hashlib.sha256(np.ascontiguousarray(normalized).tobytes()).hexdigest()
    embedding_parameters = {"micro_sam": "1.8.14", "ndim": 2, "device": "CPUfloat32", "tiling": False, "model_type": "vit_b_lm"}
    if request.get("target") not in ("488_soma", "647_soma", "DAPI_nucleus") or not isinstance(request.get("source_z"),int) or not request.get("working_image_sha256"):
        raise RouteError("ASSISTANCE_LINEAGE_MISSING", "Для embeddings нужны target, acquired Z и хэш рабочего изображения.")
    cache_key = identity({"checkpoint_sha256": digest, "working_image_sha256": request["working_image_sha256"],
                          "target": request["target"], "source_z": request["source_z"],
                          "SAM_input_conversion_hash": identity(conversion), "embedding_parameter_hash": identity(embedding_parameters),
                          "image_uint8": image_hash, "shape": list(normalized.shape)})
    cache = cache_root / (cache_key + ".zarr")
    marker = cache_root / (cache_key + ".json")
    reused = cache.is_dir() and marker.is_file()
    if reused:
        embeddings = util.precompute_image_embeddings(predictor, normalized, save_path=str(cache), ndim=2, verbose=False)
    else:
        temporary_cache = cache_root / (cache_key + ".building-" + str(uuid.uuid4()) + ".zarr")
        embeddings = util.precompute_image_embeddings(predictor, normalized, save_path=str(temporary_cache), ndim=2, verbose=False)
        if cache.exists():
            os.replace(cache, cache_root / (cache_key + ".interrupted-" + str(uuid.uuid4()) + ".zarr"))
        os.replace(temporary_cache, cache)
    points = np.asarray(request.get("points_yx", []), dtype=np.float32).reshape(-1, 2)
    labels = np.asarray(request.get("point_labels", []), dtype=np.uint8)
    box = np.asarray(request["box_yxyx"], dtype=float) if request.get("box_yxyx") is not None else None
    if len(points) != len(labels) or not np.isin(labels, [0, 1]).all():
        raise RouteError("INVALID_SAM_PROMPTS", "Точки и positive/negative метки не согласованы.")
    if len(points) and (not np.isfinite(points).all() or np.any(points < 0) or np.any(points >= np.asarray(image.shape))):
        raise RouteError("SAM_PROMPT_OUTSIDE_IMAGE", "Точки помощника должны лежать внутри текущей YX плоскости.")
    if mask is not None and mask.any():
        prediction = prompts.segment_from_mask(predictor, mask.astype(bool), box=box,
                                               use_points=bool(len(points)),
                                               points=points if len(points) else None,
                                               labels=labels if len(points) else None,
                                               image_embeddings=embeddings)
    elif box is not None and len(points):
        prediction = prompts.segment_from_box_and_points(predictor, box, points, labels, image_embeddings=embeddings)
    elif box is not None:
        prediction = prompts.segment_from_box(predictor, box, image_embeddings=embeddings)
    elif len(points):
        prediction = prompts.segment_from_points(predictor, points, labels, image_embeddings=embeddings)
    else:
        raise RouteError("SAM_PROMPT_REQUIRED", "Задайте точки, рамку или маску выбранного объекта.")
    prediction = np.asarray(prediction)
    if prediction.ndim == 3 and prediction.shape[0] == 1:
        prediction = prediction[0]
    if prediction.shape != image.shape:
        raise RouteError("SAM_OUTPUT_GRID_MISMATCH", "Помощник вернул другую сетку.")
    output = directory / "suggestion.npy"
    np.save(output, prediction.astype(np.uint8), allow_pickle=False)
    embedding_hash = hashlib.sha256(np.ascontiguousarray(embeddings["features"]).tobytes()).hexdigest()
    if reused and json.loads(marker.read_text())["embedding_sha256"] != embedding_hash:
        raise RouteError("ASSISTANCE_EMBEDDING_CHANGED", "Изменился закреплённый embedding текущей плоскости.")
    atomic_json(marker, {"embedding_sha256": embedding_hash, "cache_key": cache_key, "checkpoint_sha256": digest})
    return {"suggestion_path": str(output), "suggestion_sha256": file_hash(output), "checkpoint_sha256": digest,
            "model_type": "vit_b_lm", "conversion_hash": identity(conversion),
            "working_image_sha256": request["working_image_sha256"], "target": request["target"], "source_z": request["source_z"],
            "embedding_parameter_hash": identity(embedding_parameters),
            "embedding_hash": embedding_hash, "input_sha256": file_hash(Path(request["image_path"])),
            "embedding_cache_key": cache_key, "embedding_cache_reused": reused, "automatic_commit": False}


def main(directory: Path) -> int:
    request = json.loads((directory / "request.json").read_text())
    progress = lambda completed, total, message: atomic_json(directory / "progress.json", {
        "completed": completed, "total": total, "message": message})
    try:
        operation = request["operation"]
        if operation == "import_czi":
            from .czi import import_czi
            value = import_czi(Path(request["path"]), progress=progress)
        elif operation == "read_scene":
            from .czi import read_scene
            arrays = read_scene(request["file"], request["scene"], progress=progress)
            target = directory / "native.npz"
            np.savez(target, **arrays)
            value = {"arrays_path": str(target), "sha256": file_hash(target)}
        elif operation == "assistance":
            value = assistance(request, directory)
        elif operation == "training_flow_targets":
            from .flow_targets import compute_flow_targets
            value = compute_flow_targets(request, directory)
        elif operation == "engineering_training":
            from .training_runtime import execute_engineering_run
            value = execute_engineering_run(request, progress)
        elif operation == 'research_queue':
            import ctypes,signal
            parent=os.getppid();ctypes.CDLL(None).prctl(1,signal.SIGTERM)
            if parent==1 or os.getppid()!=parent:raise RouteError('OWNER_PROCESS_ENDED','Родитель завершился до старта очереди исследования.')
            from .research_queue_runtime import execute
            value = execute(request, progress)
        elif operation == 'transfer_evaluation':
            import ctypes,signal
            parent=os.getppid();ctypes.CDLL(None).prctl(1,signal.SIGTERM)
            if parent==1 or os.getppid()!=parent:raise RouteError('OWNER_PROCESS_ENDED','Родитель завершился до T54.')
            from .transfer_runtime import execute
            value=execute(request,progress)
        elif operation == 'grouped_training':
            import ctypes,signal
            parent=os.getppid();ctypes.CDLL(None).prctl(1,signal.SIGTERM)
            if parent==1 or os.getppid()!=parent:raise RouteError('OWNER_PROCESS_ENDED','Родитель завершился до старта T52.')
            from .grouped_runtime import execute
            value = execute(request, progress)
        elif operation == "synthetic_3d_route":
            from .synthetic_route import execute_route
            value = execute_route(request, progress)
        elif operation == "full_cellpose_route":
            import ctypes,signal
            parent=os.getppid();ctypes.CDLL(None).prctl(1,signal.SIGTERM)
            if parent==1 or os.getppid()!=parent:raise RouteError('OWNER_PROCESS_ENDED','Процесс интерфейса завершился до старта.')
            from .full_route import execute_full_route
            value = execute_full_route(request, progress)
        elif operation == 'project_application':
            import ctypes,signal
            parent=os.getppid();ctypes.CDLL(None).prctl(1,signal.SIGTERM)
            if parent==1 or os.getppid()!=parent:raise RouteError('OWNER_PROCESS_ENDED','Родитель завершился до старта применения.')
            from .application_run import execute_application
            value=execute_application(request,progress)
        elif operation == 'observed_measurements':
            import ctypes,signal
            parent=os.getppid();ctypes.CDLL(None).prctl(1,signal.SIGTERM)
            if parent==1 or os.getppid()!=parent:raise RouteError('OWNER_PROCESS_ENDED','Родитель завершился до старта измерений.')
            from .measurements import execute_measurements
            value=execute_measurements(request,progress)
        elif operation in ('project_report','project_report_export'):
            import ctypes,signal
            parent=os.getppid();ctypes.CDLL(None).prctl(1,signal.SIGTERM)
            if parent==1 or os.getppid()!=parent:raise RouteError('OWNER_PROCESS_ENDED','Родитель завершился до создания отчёта.')
            from .project_report import create_report,export_report
            value=(create_report if operation=='project_report' else export_report)(request,progress)
        elif operation == "probe_training_backend":
            from .training_runtime import probe_training_backend
            value = probe_training_backend(request)
        elif operation == "prepare_training_contexts":
            from .training_context import prepare_contexts
            value = prepare_contexts(request,Path(request['workspace']),progress)
        elif operation == "preparation_generation":
            from .preparation_run import execute_run
            value = execute_run(request,progress)
        elif operation == "prepare_images":
            from .preparation import prepare_images
            from .backends import AuthorBackends
            source_path = Path(request["native_arrays_path"])
            if file_hash(source_path) != request["native_arrays_sha256"]:
                raise RouteError("NATIVE_CACHE_CHANGED", "Изменились нативные входы подготовки.")
            with np.load(source_path, allow_pickle=False) as source:
                arrays = {k: source[k] for k in source.files}
            images, manifest = prepare_images(arrays, request["scene"], request["window"],
                                               AuthorBackends(Path(request["author_backends"])), progress=progress)
            target = directory / "prepared.npz"
            np.savez_compressed(target, **images)
            value = {"arrays_path": str(target), "sha256": file_hash(target), "manifest": manifest}
        elif operation == "measure_suitability":
            from .suitability import measure_scene
            value = measure_scene(request, directory, progress=progress)
        else:
            raise RouteError("UNKNOWN_OPERATION", "Рабочая операция не поддерживается.")
        value["previous_application_modules"] = [n for n in sys.modules if n == "compass_czi63x" or n.startswith(("compass_czi63x.", "czi_batch.", "cziqc."))]
        atomic_json(directory / "result.json", {"ok": True, "value": value})
        return 0
    except Exception as error:
        payload = error.as_dict() if isinstance(error, RouteError) else {"code": type(error).__name__, "message": str(error), "details": {}}
        atomic_json(directory / "result.json", {"ok": False, "error": payload})
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
