"""Source-pinned S09 model roles and identity requirements, never installed models."""
from dataclasses import dataclass
from hashlib import sha256

from compass_czi63x.contracts import canonical
from compass_czi63x.sources import parse_json
from compass_czi63x_ui.source_profile import bounded_source_file
from .foundation_client import ClientError
from .training_method import TrainingMethod


ROUTE_SOURCE_PATH = "docs/design/sources/CZI63x_protocols_2026-10-20_v5/segmentation_routes_v0_3.json"
ROUTE_SOURCE_SHA256 = "68daf8fcae8c2b35363fbf2bcb992bde53e764b65793b33be33398053cafcd77"


@dataclass(frozen=True)
class ModelMethod:
    sources: tuple
    roles: tuple[tuple[str, str], ...]
    identity_rules: str
    common_rules: str
    questions: str
    documents: tuple[str, ...]
    route_document: str
    route_sha256: str

    @classmethod
    def from_profile(cls, profile):
        try:
            training = TrainingMethod.from_profile(profile)
            docs = {key: parse_json(raw.encode(), key) for key, raw in
                    zip(("P08", "P09", "P14"), training.documents)}
            sources = list(training.sources)
            for source_id, identifier, revision, status in (
                ("P12", "CZI63X-EXPERIMENT-COMPARE-001", "0.4", "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
                ("P19", "CZI63X-GENERALIZATION-001", "0.3", "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
            ):
                source = next(x for x in profile.protocols if x.source_id == source_id)
                path = bounded_source_file(profile.root, source.path)
                with path.open("rb") as stream:
                    raw = stream.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024 or sha256(raw).hexdigest() != source.sha256:
                    raise ValueError("model source SHA mismatch")
                doc = parse_json(raw, source_id + " model source")
                if (doc["protocol_id"] != identifier or doc["revision"] != revision
                        or source.revision != revision or doc["status"] != status
                        or source.document_status.raw != status):
                    raise ValueError("unsupported model source")
                sources.append((source_id, revision, status, source.sha256))
                docs[source_id] = doc
            if any(doc["segmentation_routes"] != docs["P09"]["segmentation_routes"]
                   for doc in docs.values()):
                raise ValueError("model route source mismatch")
            with bounded_source_file(profile.root, ROUTE_SOURCE_PATH).open("rb") as stream:
                route_raw = stream.read(65537)
            if len(route_raw) > 65536 or sha256(route_raw).hexdigest() != ROUTE_SOURCE_SHA256:
                raise ValueError("route definition SHA mismatch")
            route = parse_json(route_raw, "segmentation route definition")
            if (route["schema_version"] != "compass.segmentation-route-definition/0.3"
                    or route["revision"] != "0.3"
                    or route["status"] != "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"
                    or route["routes"] != ["DENSE_ORTHOGONAL_3D_REFERENCE", "ADAPTIVE_ORTHOGONAL_3D",
                                           "SLICE_2D_STITCH_ANISOTROPIC"]):
                raise ValueError("unsupported route definition")
            registry = docs["P09"]["model_registry"]
            inner, final = docs["P08"]["linear_phases"][1], docs["P08"]["linear_phases"][3]
            roles = (
                ("BASE", "Закреплённая исходная модель; expected source pins не являются load receipt."),
                ("LOCAL_FT", final["action"] + "\n" + final["stop"]),
                ("COMMON_C", "Три фактических final target artifacts; источник/донор заранее принят по O05 до CHECK."),
                ("OUTER_RESEARCH", docs["P19"]["checkpoint_vs_procedure"]["outer_cv"]),
            )
            identity = "\n\n".join((
                "DOCUMENT_ONLY — требования к identity; actual model collection/count/path/file SHA/tensor SHA: NOT_PROVIDED.",
                "Expected base from P08 (не фактически загруженные веса):\n" + canonical(docs["P08"]["model"]),
                "P09 required fields:\n" + "\n".join(registry["required_fields"]),
                "Readiness: " + registry["readiness"],
                "Loading guard: " + registry["loading_guard"],
                "Version lock: " + registry["version_lock"],
                "Generation update: " + registry["model_update"],
                "Предварительный метод сегментации: " + canonical(docs["P09"]["segmentation_routes"]),
                "Квалификация маршрута: " + docs["P08"]["inference_route"]["qualification"],
                "Actual grid/width/stride/indices/link thresholds and route qualification: NOT_PROVIDED. "
                "Предложенный метод не выбран по умолчанию и не является model-load receipt.",
                "Inner checkpoint: " + inner["model_role"],
                "Import receipt != actual weight load receipt. Expected base SHA никогда не заполняет null FT identity. "
                "Нет сетевой загрузки или default-model fallback.",
            ))
            common = "\n\n".join((
                "DOCUMENT_ONLY — release/lineage policy, не текущие ModelSetRelease или назначение.",
                "Primary scope:\n" + canonical(docs["P12"]["scope"]),
                "Common readiness:\n" + canonical(docs["P12"]["readiness"]),
                "Exact C vs procedure:\n" + canonical(docs["P19"]["checkpoint_vs_procedure"]),
                "Однородность маршрута: " + docs["P12"]["readiness"]["mixed_routes"],
                "Outer TRAIN reference/plan: " + docs["P19"]["inference_and_evaluation"]["route"],
                "Freeze: " + docs["P19"]["training_extension_to_adapter_0_1"]["policy_freeze"],
                "CHECK никогда не выбирает donor/model/epoch/recipe. Research grouped adapter не разрешает pooled product training.",
                "O05 блокирует общий C, но не самостоятельные A/B или допустимый LOCAL_C. "
                "Для потребителя frozen common C локальная аннотация не требуется. "
                "NO_INNER_GAIN/отсутствующий target не заменяется base и не создаёт final artifact.",
                "O06/O15 unresolved: affected T34 BLOCKED_NORMALIZATION_PROFILE. Нет библиотечных default parameters.",
            ))
            questions = "\n\n".join(
                f"{q.id}: {q.status.text}; resolved={q.resolved}\n{q.missing}\n{q.boundary}"
                for name in ("O05", "O06", "O15")
                for q in (next(x for x in profile.open_questions if x.id == name),))
            return cls(tuple(sources), roles, identity, common, questions,
                       tuple(canonical(docs[k]) for k in ("P08", "P09", "P14", "P12", "P19")),
                       canonical(route), ROUTE_SOURCE_SHA256)
        except (ValueError, TypeError, KeyError, StopIteration, OSError) as exc:
            raise ClientError("UI_MODEL_DOCUMENT_UNSUPPORTED",
                              "Закреплённые model/lineage источники недоступны или изменены.") from exc
