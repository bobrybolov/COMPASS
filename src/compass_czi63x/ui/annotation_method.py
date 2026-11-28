"""P07 annotation semantics as pinned documentary context; no GT/edit/model state is invented."""
from dataclasses import dataclass
from hashlib import sha256
from compass_czi63x.sources import parse_json
from compass_czi63x.contracts import canonical
from compass_czi63x_ui.source_profile import SourceProfileView, bounded_source_file
from .foundation_client import ClientError


@dataclass(frozen=True)
class AnnotationMethod:
    source_sha256: str
    revision: str
    status: str
    review_rules: str
    model_binding: str
    questions: str
    document_json: str

    @classmethod
    def from_profile(cls, profile):
        if not isinstance(profile, SourceProfileView):
            raise TypeError("Expected pinned SourceProfileView")
        try:
            source = next(x for x in profile.protocols if x.source_id == "P07")
            path = bounded_source_file(profile.root, source.path)
            with path.open("rb") as stream:
                raw = stream.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024 or sha256(raw).hexdigest() != source.sha256:
                raise ValueError("document SHA mismatch")
            doc = parse_json(raw, "P07 annotation source")
            if (doc["protocol_id"] != "CZI63X-ANN3D-001" or doc["revision"] != "0.3"
                    or source.revision != "0.3" or doc["status"] != source.document_status.raw
                    or doc["status"] != "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"):
                raise ValueError("unsupported annotation source")
            stages = {stage["id"]: stage for stage in doc["linear_stages"]}
            sam = doc["versions"]["micro_sam"]
            if (sam["automatic_instance_generation"] is not False
                    or sam["volumetric_prompt_propagation"] is not False):
                raise ValueError("unsupported prompt propagation contract")
            active_z = next(x for x in profile.protocols if x.source_id == "P03")
            active_sample = next(x for x in profile.protocols if x.source_id == "P06")
            active_eval = next(x for x in profile.protocols if x.source_id == "P14")
            if (active_z.revision != "0.7" or active_sample.revision != "0.5"
                    or active_eval.revision != "0.7"):
                raise ValueError("current dependency family mismatch")
            correction, linkage = stages["CORRECT_YX"], stages["LINK_IDS"]
            review = "\n\n".join((
                "DOCUMENT_ONLY — определения P07, не зарегистрированная задача, review или frozen GT.",
                "Разметка: " + doc["scope"]["shape"],
                "Ручная работа: " + doc["scope"]["manual_work"],
                "Review: " + correction["review"],
                "Edit buffer / overlap: " + correction["transaction"],
                "Global IDs: " + linkage["action"],
                "Нельзя достраивать геометрию: " + linkage["geometry"],
                "ID conflicts: " + linkage["conflicts"],
                "Link completion: " + linkage["completion"],
                "Один проход: " + linkage["workflow"],
                "0 / unknown / IDs: " + doc["persistence"]["numeric_identity"],
                "Checkpoint: " + doc["persistence"]["checkpoint"],
                "Freeze: " + doc["persistence"]["immutable_freeze"],
                "Reference class: " + stages["INFER_AND_EVALUATE"]["reference_class"],
                "CHECK: " + stages["INFER_AND_EVALUATE"]["bias"],
                "Предварительный inference contract: " +
                canonical(doc["single_model_inference_route"]),
                "Автоматическая prediction-сшивка не подменяет ручное связывание GT. "
                "Этот экран не запускает route/D/linking и не создаёт CHECK training derivatives.",
                "Ссылки sampling0.2/ZWIN0.2/evaluation0.1 внутри P07 — provenance; "
                "активные sampling P06v" + active_sample.revision + ", ZWIN P03v" + active_z.revision
                + " и scope-specific evaluation" + active_eval.revision + " применяются через действующий resolver/integration. "
                "Количество реальных задач/core planes берётся из зарегистрированных manifests, не из примера162.",
            ))
            question_rows = [next(x for x in profile.open_questions if x.id == name)
                             for name in ("O11", "O07")]
            questions = "\n\n".join(
                f"{q.id}: {q.status.text}; resolved={q.resolved}\n{q.missing}\n{q.boundary}"
                for q in question_rows)
            model = ("DOCUMENT_ONLY microSAM specification — не installed/load receipt. "
                     "Registry xxh128 не является SHA256 checkpoint.\n"
                     + canonical(sam) + "\n\nEmbedding key: "
                     + canonical(stages["PREPARE_ASSISTANCE"]["cache_key"])
                     + "\nActual model/image/session/embedding refs: NOT_PROVIDED.")
            return cls(source.sha256, doc["revision"], doc["status"], review, model, questions, canonical(doc))
        except (ValueError, TypeError, KeyError, StopIteration, OSError) as exc:
            raise ClientError("UI_ANNOTATION_DOCUMENT_UNSUPPORTED",
                              "P07 недоступен, изменён или не соответствует закреплённому annotation v0.3.") from exc
