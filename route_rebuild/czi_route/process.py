"""One owned foreground worker; cancellation never retries a calculation."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import time
import uuid
from pathlib import Path

from .core import RouteError, Cancelled, atomic_json


def execute_worker(python: str, request: dict, workspace: Path, cancel=None, progress=None, timeout=3600, tick=None) -> dict:
    directory = Path(workspace) / "worker_jobs" / str(uuid.uuid4())
    directory.mkdir(parents=True, exist_ok=False)
    atomic_json(directory / "request.json", request)
    package_root = Path(__file__).resolve().parents[1]
    dependency_paths = [str(package_root)]
    if request.get("operation") in {"measure_suitability", "training_flow_targets", "engineering_training", "probe_training_backend", "synthetic_3d_route", "full_cellpose_route", "project_application", "grouped_training", "transfer_evaluation"}:
        overlay = package_root.parent / "dependencies/cellpose-native"
        if (overlay / "skimage/__init__.py").is_file():
            dependency_paths.append(str(overlay))
    environment = dict(os.environ, PYTHONPATH=os.pathsep.join(dependency_paths), OPENBLAS_NUM_THREADS="1",
                       OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", QT_QPA_PLATFORM="offscreen",
                       QT_API="pyside6", PYTHONNOUSERSITE="1")
    # This interpreter supplies third-party dependencies only. It never executes
    # any old application entry point or helper.
    command = [str(Path(python).expanduser()), "-B", "-m", "czi_route.worker", str(directory)]
    started = time.monotonic()
    with (directory / "worker.log").open("wb") as log:
        child = subprocess.Popen(command, cwd=package_root, env=environment, stdout=log,
                                 stderr=subprocess.STDOUT, start_new_session=True)
        try:
            while child.poll() is None:
                if tick is not None:
                    tick()
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                if time.monotonic() - started > timeout:
                    raise RouteError("WORKER_TIME_LIMIT", "Рабочий процесс достиг заданного лимита времени.")
                status = directory / "progress.json"
                if progress and status.exists():
                    try:
                        value = json.loads(status.read_text())
                        progress(value["completed"], value["total"], value["message"])
                    except (OSError, ValueError, KeyError):
                        pass
                time.sleep(0.1)
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGTERM)
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait(timeout=5)
    result_path = directory / "result.json"
    if not result_path.exists():
        raise RouteError("WORKER_FAILED_WITHOUT_RESULT", "Рабочий процесс завершился без результата.",
                         exit_code=child.returncode, log=str(directory / "worker.log"))
    result = json.loads(result_path.read_text())
    if child.returncode != 0 or result.get("ok") is not True:
        error = result.get("error", {})
        raise RouteError(error.get("code", "WORKER_FAILED"), error.get("message", "Ошибка рабочего процесса."),
                         **error.get("details", {}), log=str(directory / "worker.log"))
    return dict(result["value"], worker_directory=str(directory), actual_exit_code=child.returncode)
