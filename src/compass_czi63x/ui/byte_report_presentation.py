"""Strict UI binding for the existing committed byte-report API."""
from dataclasses import dataclass
from compass_czi63x.artifact_report_contract import ArtifactReportView, FORMAT
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.contracts import canonical
from compass_czi63x.queue_contract import hash_value
from .foundation_client import ClientError, Snapshot


@dataclass(frozen=True)
class ByteReportPresentation:
    report: ArtifactReportView
    summary: str
    details: str
    rows: tuple[tuple[str, str], ...]

    @classmethod
    def from_snapshot(cls, snapshot, *, parent, environment):
        try:
            if not isinstance(parent, ArtifactStorageStatus):
                raise ValueError("Typed selected parent required")
            status = parent.to_dict()
            spec = status["spec"]
            artifact_id = spec["metadata"]["id"]
            if (status["state"] != "COMMITTED" or spec["metadata"]["format"] != FORMAT
                    or spec["metadata"]["environment_kind"] != environment
                    or not isinstance(snapshot, Snapshot)
                    or snapshot.resource_id != "artifact-report/" + artifact_id
                    or snapshot.environment_kind != environment
                    or snapshot.state != "READY" or snapshot.blockers):
                raise ValueError("Selected committed artifact context mismatch")
            report = ArtifactReportView.from_dict(snapshot.data)
            data = report.to_dict()
            if (snapshot.revision != hash_value(data)
                    or data["artifact_id"] != artifact_id
                    or data["environment_kind"] != environment
                    or data["manifest_sha256"] != status["manifest_sha256"]
                    or data["content_sha256"] != status["descriptor"]["artifact"]["content_sha256"]
                    or data["task_spec_sha256"] != spec["task_spec_sha256"]):
                raise ValueError("Report parent identity mismatch")
            result = data["payload"]["result"]
            source = data["payload"]["plan"]["source_record"]
            summary = (
                f"Среда: {environment}. Сохранённая сверка байтов: VERIFIED_DECLARED_BYTES.\n"
                f"Источник: {source['id']}; прочитано тогда: {result['bytes_read']} bytes.\n"
                "Текущее состояние исходника не перепроверялось [NOT_REVALIDATED]. "
                "CZI-формат, metadata, пиксели и наука: NOT_RUN. "
                "Просмотр JSON не открывает бинарные изображения."
            )
            rows = (
                ("Результат сохранённой сверки", "Байты соответствовали заявленному SHA256"),
                ("Файл из сохранённого плана", source["relative_path"]),
                ("Редакция источника", source["id"]),
                ("Проверено при запуске, bytes", str(result["bytes_read"])),
                ("SHA256 при сохранённой сверке", result["verified_sha256"]),
                ("Текущий исходный файл", "Не перепроверялся [NOT_REVALIDATED]"),
                ("Проверка формата CZI", "Не проводилась [NOT_RUN]"),
                ("Metadata / пиксели / научный анализ", "Не выполнялись [NOT_RUN]"),
            )
            return cls(report, summary, canonical(data), rows)
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise ClientError("UI_INVALID_BYTE_REPORT",
                              "Отчёт не соответствует выбранному принятому артефакту или его контракту.") from exc
