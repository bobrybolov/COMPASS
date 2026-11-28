"""Read-only frozen native metadata job context; no source IO or admission claim."""
from dataclasses import dataclass
from types import SimpleNamespace

from compass_czi63x.contracts import canonical
from compass_czi63x.native_metadata_profile import plan_from_spec
from .foundation_client import ClientError
from .queue_view import JobDetailView


@dataclass(frozen=True)
class NativeJobPresentation:
    text: str
    details: str

    @classmethod
    def from_detail(cls, detail):
        if not isinstance(detail, JobDetailView):
            raise ClientError("UI_INVALID_NATIVE_JOB_CONTEXT", "Текущие native job/spec не подтверждены.")
        spec = detail.spec.to_dict()
        if spec["scope"] != "NATIVE_METADATA_IO":
            return None
        try:
            plan = plan_from_spec(spec, SimpleNamespace(project_id=spec["namespace_id"],
                source_fingerprint=spec["source_fingerprint"]))
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise ClientError("UI_INVALID_NATIVE_JOB_CONTEXT",
                "Связь native metadata задания с исходным планом не подтверждена.") from error
        value = plan.to_dict()
        source_plan = plan.source_plan.to_dict()
        source = source_plan["source_record"]
        progress = detail.record.to_dict()["progress"]
        if progress is None:
            work = "Прогресс не предоставлен; это не 0% и не пустой результат."
        elif progress["stage_id"] in {"source-full-sha256-before-native", "source-full-sha256-after-native"}:
            phase = ("до" if progress["stage_id"] == "source-full-sha256-before-native" else "после")
            if (progress["unit"] != "byte" or progress["completed"] > source["size_bytes"]
                    or progress["total"] is not None and progress["total"] != source["size_bytes"]):
                work = "Счётчик hash-стадии не связан с размером файла; native прогресс не подтверждён."
            else:
                total = "объём не предоставлен" if progress["total"] is None else str(progress["total"])
                work = f"Сверка SHA256 {phase} native metadata: {progress['completed']} / {total} байт."
                if progress["total"] == 0:
                    work += " Нулевые байты не означают valid-empty CZI."
        elif (progress["stage_id"] == "native-metadata-index" and progress["unit"] == "call"
                and progress["completed"] == 0 and progress["total"] == 1):
            work = "Вызов metadata index: 0 / 1; число metadata-записей не предоставлено."
        else:
            work = "Стадия или единицы не поддержаны native projection; исходный progress сохранён в таблице."
        text = ("Native metadata — сохранённый план задачи. Проект: " + source_plan["project_id"]
            + ".\nФайл: " + source["relative_path"] + "; заявленный размер: "
            + str(source["size_bytes"]) + " байт.\n" + work
            + "\nJob state и счётчики не подтверждают отчёт, свежесть CZI, пиксели, 76 полей или научный результат.")
        identity = value["reader_identity"]
        details = ("NATIVE_METADATA_IO\nPlan SHA256: " + plan.plan_sha256
            + "\nSource revision: " + source["id"]
            + "\nRegistry revision: " + source_plan["registry_revision"]
            + "\nSource manifest revision: " + source_plan["source_manifest_revision"]
            + "\nDeclared worker/runtime: " + spec["worker_profile_id"] + " / " + spec["runtime_profile_id"]
            + "\nDeclared reader identity: " + canonical(identity)
            + "\nExplicit execution generation: " + value.get("execution_generation", "NOT_PROVIDED — legacy plan")
            + "\nExplicit selector: " + canonical(value["selector"])
            + "\nOutput limits — ceilings, not observed counts: " + canonical(value["output_limits"])
            + "\nActual attempt admission/runtime caps: NOT_PROVIDED by job/1."
            + "\nDemand/profile/capability reason are not observed caps or process presence."
            + "\nFreshness: NOT_REVALIDATED; report bytes: NOT_READ_BY_THIS_VIEW"
            + "\nNo scientific or reader calibration qualification is inferred.")
        return cls(text, details)
