"""Read-only S15 projections of runtime-catalog/1, /2 and resource-observation/1.

Historical receipts, current observations and qualification remain separate axes.
No runtime probe, package import, device discovery or admission occurs in the UI.
"""
from dataclasses import dataclass

from compass_czi63x.contracts import closed
from compass_czi63x.runtime_contract import validate_catalog
from .foundation_client import ClientError, Snapshot


def _invalid(message="Некорректный runtime/resource contract."):
    raise ClientError("UI_INVALID_RESPONSE", message)


def _text(value):
    if not isinstance(value, str) or not value.strip():
        _invalid()
    return value


def _integer(value):
    if type(value) is not int or value < 0:
        _invalid()
    return value


def _exact(value, expected):
    if value != expected:
        raise ClientError("UI_UNSUPPORTED_SCHEMA", "Неподдерживаемое состояние runtime/resource contract.")
    return value


def _snapshot(snapshot, resource_id, environment_kind):
    if (not isinstance(snapshot, Snapshot) or snapshot.resource_id != resource_id
            or snapshot.environment_kind != environment_kind
            or snapshot.state != "READY" or snapshot.blockers):
        _invalid("Snapshot не соответствует запрошенной области или содержит blockers.")
    return snapshot.data


@dataclass(frozen=True)
class RuntimeProfileView:
    profile_id: str
    summary: tuple[str, ...]
    details: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class RuntimeCatalogView:
    revision: str
    profiles: tuple[RuntimeProfileView, ...]
    unqualified_roles: tuple[str, ...]
    source_warning: str
    source_details: tuple[tuple[str, str], ...]

    @classmethod
    def from_snapshot(cls, snapshot, expected_fingerprint):
        data = _snapshot(snapshot, "platform/environments", "DOCUMENT_ONLY")
        if data.get("schema_version") not in {"runtime-catalog/1", "runtime-catalog/2"}:
            raise ClientError("UI_UNSUPPORTED_SCHEMA", "Неподдерживаемый каталог окружений.")
        try:
            _exact(data.get("scientific_runtime_qualification"), "NOT_QUALIFIED")
            _exact(data.get("worker_dispatch"), "NOT_QUALIFIED")
            for profile in data.get("profiles", []):
                _exact(profile.get("current_availability"), "NOT_REVALIDATED")
                _exact(profile.get("scientific_qualification"), "NOT_QUALIFIED")
                if profile.get("installation") not in {"VERIFIED_AT_RECEIPT", "NOT_INSTALLED"}:
                    _exact(profile.get("installation"), "VERIFIED_AT_RECEIPT")
                if profile.get("import_compatibility") not in {"PASS_AT_RECEIPT", "NOT_RUN"}:
                    _exact(profile.get("import_compatibility"), "PASS_AT_RECEIPT")
            if data["schema_version"] == "runtime-catalog/2":
                binding = data.get("evidence_source_binding")
                if not isinstance(binding, dict):
                    _invalid("Не предоставлена привязка исторического runtime evidence.")
                _exact(binding.get("status"), "SOURCE_CHANGED_NOT_REVALIDATED")
            data = validate_catalog(data)
            if data["source_fingerprint"] != expected_fingerprint:
                _invalid("Каталог окружений относится к другому source fingerprint.")
            if len({p["profile_id"] for p in data["profiles"]}) != len(data["profiles"]):
                _invalid("Повторяющийся profile_id.")
            if data["schema_version"] == "runtime-catalog/2":
                binding = data["evidence_source_binding"]
                source_warning = (
                    "Источники изменены после исходных receipts [SOURCE_CHANGED_NOT_REVALIDATED]. "
                    "Каталог принят только документально; доступность окружений, модели и научная "
                    "квалификация не перепроверены. Старые receipts сохраняют исходную область.")
                source_details = (
                    ("Текущий source fingerprint", data["source_fingerprint"]),
                    ("Source fingerprint исходного каталога", binding["catalog_source_fingerprint"]),
                    ("SHA256 исходного каталога", binding["catalog_sha256"]),
                    ("Редакция документального adoption", binding["adoption_revision"]),
                    ("Source/evidence binding", binding["status"]),
                )
            else:
                source_warning = (
                    "Исторический каталог той же source revision. "
                    "Текущая доступность и научная квалификация не перепроверены.")
                source_details = (("Source fingerprint каталога", data["source_fingerprint"]),)
            profiles = []
            for p in data["profiles"]:
                installed = ("Установка подтверждена receipt [VERIFIED_AT_RECEIPT]"
                             if p["installation"] == "VERIFIED_AT_RECEIPT"
                             else "Нет receipt установки [NOT_INSTALLED]")
                imported = ("Импорт прошёл при receipt [PASS_AT_RECEIPT]"
                            if p["import_compatibility"] == "PASS_AT_RECEIPT"
                            else "Импорт не выполнялся [NOT_RUN]")
                details = [
                    ("Profile ID", p["profile_id"]), ("Роль", p["role"]),
                    ("Python профиля", p["python"]), ("Lock — путь", p["lock"]["path"]),
                    ("Lock — SHA256", p["lock"]["sha256"]),
                    ("Установка — историческая", installed),
                    ("Совместимость импорта — историческая", imported),
                    ("Текущая доступность", "Не перепроверена [NOT_REVALIDATED]"),
                    ("Научная квалификация", "Не квалифицирован [NOT_QUALIFIED]"),
                    ("Область evidence", p["scope"]),
                ]
                details.extend(source_details)
                if p["evidence"]:
                    for i, evidence in enumerate(p["evidence"], 1):
                        details += [
                            (f"Receipt {i} — job", evidence["job_id"]),
                            (f"Receipt {i} — terminal", "exit_code=0; actual_process_exited=true"),
                            (f"Receipt {i} — scope", evidence["scope"]),
                        ]
                else:
                    details.append(("Receipts", "0 записей в каталоге; актуальное наличие файлов не проверялось"))
                profiles.append(RuntimeProfileView(
                    p["profile_id"], (p["profile_id"], p["role"], p["python"],
                    p["installation"], p["import_compatibility"], "NOT_REVALIDATED"),
                    tuple(details)))
            return cls(snapshot.revision, tuple(profiles), tuple(data["unqualified_roles"]),
                       source_warning, source_details)
        except ClientError:
            raise
        except (ValueError, TypeError, KeyError) as exc:
            raise ClientError("UI_INVALID_RESPONSE", "Некорректный каталог окружений.") from exc


def quantity_text(value, unit):
    closed(value, {"availability", "value", "unit", "reason"})
    _exact(value["unit"], unit)
    if value["availability"] == "NUMERIC":
        _integer(value["value"])
        if value["reason"] is not None:
            _invalid()
        return f'{value["value"]} {unit} [NUMERIC]'
    if value["availability"] == "UNAVAILABLE":
        if value["value"] is not None:
            _invalid()
        return f'Не предоставлено [UNAVAILABLE]; {_text(value["reason"])}'
    _exact(value["availability"], "NUMERIC")


@dataclass(frozen=True)
class ResourceObservationView:
    revision: str
    environment_kind: str
    rows: tuple[tuple[str, str], ...]

    @classmethod
    def from_snapshot(cls, snapshot, environment_kind):
        data = _snapshot(snapshot, "platform/resources", environment_kind)
        if data.get("schema_version") != "resource-observation/1":
            raise ClientError("UI_UNSUPPORTED_SCHEMA", "Неподдерживаемое наблюдение ресурсов.")
        try:
            closed(data, {"schema_version", "observation_kind", "observed_monotonic_ns",
                          "boot_id", "clock_scope", "cpu", "memory", "workspace",
                          "devices", "cuda", "admission", "capacity"})
            _exact(data["observation_kind"], "LOCAL_OS_ENGINEERING")
            _exact(data["clock_scope"], "PROCESS_BOOT_ONLY_NO_SCIENTIFIC_ETA")
            tick = _integer(data["observed_monotonic_ns"])
            boot = data["boot_id"]
            if boot is not None:
                _text(boot)
            closed(data["cpu"], {"logical", "affinity"})
            closed(data["memory"], {"total", "available"})
            closed(data["workspace"], {"path", "filesystem", "total", "used", "free"})
            rows = [
                ("Namespace workspace", environment_kind),
                ("Вид наблюдения", "ОС локального сервера [LOCAL_OS_ENGINEERING]"),
                ("Boot ID", boot if boot is not None else "Не предоставлен; не равен пустому ID"),
                ("Monotonic sample, ns", str(tick)),
                ("Область времени", "Только process/boot; не wall-clock, deadline или научная ETA"),
                ("CPU — logical", quantity_text(data["cpu"]["logical"], "logical_cpu")),
                ("CPU — affinity", quantity_text(data["cpu"]["affinity"], "logical_cpu")),
                ("RAM — total", quantity_text(data["memory"]["total"], "byte")),
                ("RAM — available", quantity_text(data["memory"]["available"], "byte")),
                ("Workspace path", _text(data["workspace"]["path"])),
                ("Workspace filesystem", _text(data["workspace"]["filesystem"])),
            ]
            rows += [(f"Workspace — {key}", quantity_text(data["workspace"][key], "byte"))
                     for key in ("total", "used", "free")]
            devices = data["devices"]
            closed(devices, {"availability", "nvidia_nodes", "dri_nodes"})
            if devices["availability"] not in {"OBSERVED", "UNAVAILABLE"}:
                _exact(devices["availability"], "OBSERVED")
            rows.append(("Device nodes — sample status", devices["availability"]))
            for key in ("nvidia_nodes", "dri_nodes"):
                nodes = devices[key]
                if nodes is None:
                    text = "Наблюдение недоступно [UNAVAILABLE]; число узлов неизвестно"
                else:
                    if not isinstance(nodes, list):
                        _invalid()
                    for node in nodes:
                        _text(node)
                    text = f"{len(nodes)} наблюдаемых узлов [OBSERVED]"
                    text += "; " + "; ".join(nodes) if nodes else "; список наблюдения пуст"
                rows.append((f"Device nodes — {key}", text))
            cuda = data["cuda"]
            closed(cuda, {"availability", "reason", "device_count", "vram_bytes"})
            _exact(cuda, {"availability": "UNAVAILABLE", "reason": "CUDA_RUNTIME_NOT_QUALIFIED",
                          "device_count": None, "vram_bytes": None})
            admission = data["admission"]
            closed(admission, {"worker_dispatch", "allowed_operations", "policy_revision", "reason"})
            _exact(admission, {"worker_dispatch": "NOT_QUALIFIED", "allowed_operations": [],
                               "policy_revision": None, "reason": "T07_RESOURCE_ADMISSION_NOT_IMPLEMENTED"})
            capacity = data["capacity"]
            closed(capacity, {"status", "policy_question", "scientific_eta_seconds"})
            _exact(capacity, {"status": "NOT_MEASURED", "policy_question": "O16",
                              "scientific_eta_seconds": None})
            rows += [
                ("CUDA / VRAM", "Недоступны [CUDA_RUNTIME_NOT_QUALIFIED]; device_count=null; vram_bytes=null"),
                ("Worker dispatch", "Не квалифицирован [NOT_QUALIFIED]"),
                ("Admission", "T07_RESOURCE_ADMISSION_NOT_IMPLEMENTED; policy_revision=null"),
                ("Разрешённые операции", "0 разрешённых операций; список policy пуст"),
                ("Capacity", "Не измерена [NOT_MEASURED]; O16"),
                ("Научная ETA", "Не предоставлена [null]; не вычисляется из ресурсов"),
            ]
            return cls(snapshot.revision, environment_kind, tuple(rows))
        except ClientError:
            raise
        except (ValueError, TypeError, KeyError) as exc:
            raise ClientError("UI_INVALID_RESPONSE", "Некорректное наблюдение ресурсов.") from exc
