"""Read-only S10 byte-job context. Work counters are not CZI/scientific evidence."""
from dataclasses import dataclass
from types import SimpleNamespace

from compass_czi63x.byte_io_profile import SCOPE, plan_from_spec
from .foundation_client import ClientError
from .queue_view import JobDetailView


@dataclass(frozen=True)
class ByteJobPresentation:
    text: str
    details: str

    @classmethod
    def from_detail(cls, detail):
        if not isinstance(detail, JobDetailView):
            raise ClientError("UI_INVALID_BYTE_JOB_CONTEXT", "Текущие job/spec не подтверждены.")
        spec = detail.spec.to_dict()
        if spec["scope"] != SCOPE:
            return None
        try:
            # Shared pure validator: no RegistryStore, source stat/read or dispatch.
            plan = plan_from_spec(spec, SimpleNamespace(
                project_id=spec["namespace_id"], source_fingerprint=spec["source_fingerprint"]))
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise ClientError("UI_INVALID_BYTE_JOB_CONTEXT",
                              "Связь задания проверки байтов с исходным планом не подтверждена.") from error
        value = plan.to_dict()
        source = value["source_record"]
        record = detail.record.to_dict()
        progress = record["progress"]
        if progress is None:
            work = "Прочитанные байты: не предоставлены; это не 0%."
        elif (progress["stage_id"] != "source-full-sha256" or progress["unit"] != "byte"
              or progress["completed"] > source["size_bytes"]
              or progress["total"] is not None and progress["total"] != source["size_bytes"]):
            work = "Прогресс не связан с ожидаемой стадией и размером файла; сведения о байтах не подтверждены."
        elif progress["total"] is None:
            work = ("Прочитано: " + str(progress["completed"])
                    + " байт; объём текущей стадии не предоставлен.")
        else:
            work = "Прочитано: " + str(progress["completed"]) + " / " + str(progress["total"]) + " байт."
            if progress["total"] == 0:
                work += " Нулевой объём байтов не подтверждает пригодность или пустой результат CZI."
        text = (
            "Сверка байтов зарегистрированного файла. Исходный проект: " + value["project_id"]
            + ".\nФайл: " + source["relative_path"] + "; заявленный размер: "
            + str(source["size_bytes"]) + " байт.\n" + work
            + "\nСчётчики и завершение задания не подтверждают чтение формата CZI, метаданных, пикселей "
              "или научный результат. Отчёт и текущая доступность файла здесь не перепроверены.")
        details = (
            "SOURCE_BYTE_IO\nPlan SHA256: " + plan.plan_sha256
            + "\nSource revision: " + source["id"]
            + "\nRoot: " + value["root"]
            + "\nRegistry revision: " + value["registry_revision"]
            + "\nSource manifest revision: " + value["source_manifest_revision"]
            + "\nDeclared full SHA256: " + (source["content_sha256"] or "NOT_PROVIDED")
            + "\nFreshness: NOT_REVALIDATED; report bytes: NOT_READ_BY_THIS_VIEW")
        return cls(text, details)
