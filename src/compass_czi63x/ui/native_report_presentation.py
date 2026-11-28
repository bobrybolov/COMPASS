"""Read-only UI binding for accepted native metadata reports; no raw IO or decoder."""
from dataclasses import dataclass
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.contracts import canonical, identifier
from compass_czi63x.native_metadata_report_contract import NativeMetadataReportView, FORMAT
from compass_czi63x.native_metadata_operation import NativeMetadataPlan
from compass_czi63x.native_metadata_profile import report_spec
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.records import sha
from .foundation_client import ClientError, Snapshot
from .source_inventory import SourceInventoryView


@dataclass(frozen=True)
class NativeReportPresentation:
    report: NativeMetadataReportView
    rows: tuple[tuple[str, str], ...]

    @property
    def source(self):
        return self.report.to_dict()["payload"]["plan"]["source_plan"]

    @classmethod
    def from_snapshot(cls, snapshot, *, parent, namespace_id, fingerprint):
        try:
            if not isinstance(parent, ArtifactStorageStatus) or not identifier(namespace_id) or not sha(fingerprint):
                raise ValueError("Explicit typed parent and application source binding required")
            status = parent.to_dict()
            spec = status["spec"]
            aid = spec["metadata"]["id"]
            env = spec["metadata"]["environment_kind"]
            if (status["state"] != "COMMITTED" or spec["metadata"]["format"] != FORMAT
                    or not isinstance(snapshot, Snapshot) or snapshot.resource_id != "artifact-report/" + aid
                    or snapshot.environment_kind != env or snapshot.state != "READY" or snapshot.blockers):
                raise ValueError("Selected committed native report context mismatch")
            report = NativeMetadataReportView.from_dict(snapshot.data)
            data = report.to_dict()
            source = data["payload"]["plan"]["source_plan"]
            result = data["payload"]["result"]
            capture = result["metadata_capture"]
            if (snapshot.revision != hash_value(data) or data["artifact_id"] != aid
                    or data["environment_kind"] != env or source["namespace_id"] != namespace_id
                    or source["source_fingerprint"] != fingerprint
                    or data["manifest_sha256"] != status["manifest_sha256"]
                    or data["content_sha256"] != status["descriptor"]["artifact"]["content_sha256"]
                    or data["task_spec_sha256"] != spec["task_spec_sha256"]
                    or canonical(spec) != canonical(report_spec(NativeMetadataPlan.from_dict(data["payload"]["plan"])))):
                raise ValueError("Report/parent/application identity mismatch")
            rows = (
                ("Среда сохранённого отчёта", env),
                ("Артефакт", aid),
                ("Проект приложения", source["namespace_id"]),
                ("Биологический проект в плане", source["project_id"]),
                ("Редакция источника", source["source_record"]["id"]),
                ("Путь из сохранённого плана", source["source_record"]["relative_path"]),
                ("Fingerprint протоколов", source["source_fingerprint"]),
                ("Ревизия реестра при сохранении", source["registry_revision"]),
                ("Манифест деклараций при сохранении", source["source_manifest_revision"]),
                ("SHA256 плана native metadata", result["plan_sha256"]),
                ("SHA256 capture", result["metadata_capture_sha256"]),
                ("Reader в сохранённом плане", capture["reader_identity"]["package"] + " / " + capture["reader_identity"]["version"]),
                ("Reader native extension SHA256 — сохранённый", capture["reader_identity"]["native_extension_sha256"]),
                ("Reader qualification — сохранённая", capture["reader_identity"]["scientific_qualification"]),
                ("SHA256 payload отчёта", data["payload_sha256"]),
                ("Размер payload UTF-8, bytes", str(data["payload_size_bytes"])),
                ("Исходные оси в порядке reader", capture["axes"]),
                ("Исходный pixel type — metadata", capture["pixel_type"]),
                ("Mosaic / согласованность формы", str(capture["mosaic"]) + " / " + str(capture["shape_is_consistent"])),
                ("Selector из сохранённого плана", canonical(data["payload"]["plan"]["selector"])),
                ("Текущие байты CZI", "Не перепроверялись [NOT_REVALIDATED]"),
                ("76 полей / пиксели / научный анализ", "Не выполнялись [NOT_RUN]"),
                ("Регистрация источника / изменение raw", "Не выполнялись [NOT_PERFORMED]"),
            )
            return cls(report, rows)
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise ClientError("UI_INVALID_NATIVE_METADATA_REPORT",
                "Native metadata report не соответствует выбранному артефакту, namespace или полному контракту.") from error


@dataclass(frozen=True)
class NativeInputObservation:
    state: str
    rows: tuple[tuple[str, str, str], ...]
    reason: str

    @classmethod
    def unconfirmed(cls, reason):
        return cls("NOT_PROVIDED", (), str(reason))

    @classmethod
    def compare(cls, report, registry, inventory):
        """Compare declared metadata snapshots only; never stat/hash a source."""
        try:
            source = report.source
            pid, env = source["project_id"], source["source_record"]["environment_kind"]
            if (not isinstance(registry, Snapshot) or registry.resource_id != "registry"
                    or registry.environment_kind != env or registry.state != "READY" or registry.blockers
                    or not sha(registry.revision) or registry.data["environment_kind"] != env
                    or not isinstance(inventory, Snapshot) or inventory.resource_id != "sources/" + pid
                    or inventory.environment_kind != env or inventory.state != "READY" or inventory.blockers):
                raise ValueError("Metadata snapshot identity/state not confirmed")
            SourceInventoryView.parse(inventory, project_id=pid, environment_kind=env)
            rdata, data = registry.data, inventory.data
            project = rdata["projects"].get(pid)
            if project is None:
                return cls("CHANGED", (), "Проект сохранённого плана отсутствует в прочитанном реестре.")
            if (project["id"] != pid or data["project_id"] != pid
                    or not isinstance(data["source_revisions"], list)
                    or project["source_manifest_revision"] != data["source_manifest_revision"]):
                raise ValueError("Registry and source snapshots do not share one manifest")
            sources = data["source_revisions"]
            ids = [row["id"] for row in sources]
            if len(ids) != len(set(ids)):
                raise ValueError("Duplicate source revision IDs")
            row = next((item for item in sources if item["id"] == source["source_record"]["id"]), None)
            record_same = row is not None and canonical(row) == canonical(source["source_record"])
            fmt = lambda value: "Не зарегистрирован [null]" if value is None else str(value)
            rows = (
                ("Ревизия реестра", source["registry_revision"], registry.revision),
                ("Манифест деклараций", source["source_manifest_revision"], fmt(data["source_manifest_revision"])),
                ("Редакция источника", source["source_record"]["id"],
                 row["id"] if row is not None else "Не зарегистрирована в прочитанном списке"),
                ("Запись декларации", "В сохранённом плане",
                 "Совпадает" if record_same else "Изменена / отсутствует"),
            )
            matched = (registry.revision == source["registry_revision"]
                       and data["source_manifest_revision"] == source["source_manifest_revision"] and record_same)
            return cls("MATCHED" if matched else "CHANGED", rows,
                "Сравнены только регистрационные pins. Текущие bytes/физические identities не перепроверялись.")
        except (ClientError, ValueError, TypeError, KeyError, RecursionError) as error:
            return cls.unconfirmed("Привязка текущих регистрационных snapshots не подтверждена: " + str(error))
