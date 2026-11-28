"""Pinned TRAIN-only design and unresolved gates; no training/controller metrics are generated."""
from dataclasses import dataclass
from hashlib import sha256
from compass_czi63x.sources import parse_json
from compass_czi63x.contracts import canonical
from compass_czi63x_ui.source_profile import SourceProfileView, bounded_source_file
from .foundation_client import ClientError


@dataclass(frozen=True)
class TrainingMethod:
    sources: tuple[tuple[str, str, str, str], ...]
    phases: tuple[tuple[str, str], ...]
    rules: str
    recovery: str
    questions: str
    documents: tuple[str, ...]

    @classmethod
    def from_profile(cls, profile):
        if not isinstance(profile, SourceProfileView):
            raise TypeError("Expected pinned SourceProfileView")
        try:
            docs, sources = {}, []
            for source_id, id_key, identifier, revision, status in (
                ("P08", "protocol_id", "CZI63X-FINETUNE-ADAPTER-001", "0.3",
                 "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
                ("P09", "protocol_id", "CZI63X-APPLY3D-001", "0.3",
                 "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
                ("P14", "contract_id", "CZI63X-ANNSET-001-EVAL", "0.7",
                 "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
            ):
                source = next(x for x in profile.protocols if x.source_id == source_id)
                path = bounded_source_file(profile.root, source.path)
                with path.open("rb") as stream:
                    raw = stream.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024 or sha256(raw).hexdigest() != source.sha256:
                    raise ValueError("document SHA mismatch")
                doc = parse_json(raw, source_id + " training source")
                if (doc[id_key] != identifier or doc["revision"] != revision or source.revision != revision
                        or doc["status"] != status or doc["status"] != source.document_status.raw):
                    raise ValueError("unsupported training method")
                docs[source_id] = doc
                sources.append((source_id, revision, status, source.sha256))
            train, apply, evaluation = docs["P08"], docs["P09"], docs["P14"]
            if not (train["segmentation_routes"] == apply["segmentation_routes"]
                    == evaluation["segmentation_routes"]):
                raise ValueError("inconsistent route definition")
            phases = train["linear_phases"]
            expected = ("PREFLIGHT", "INNER_GROUPED_ADAPTATION", "SELECT_EXPOSURE",
                        "FINAL_TRAIN_A_PLUS_B", "FREEZE_AND_CHECK")
            if tuple(x["id"] for x in phases) != expected:
                raise ValueError("unsupported training phases")
            rules = "\n\n".join((
                "DOCUMENT_ONLY — предложенный локальный TRAIN-only adapter, не installed rule/run.",
                "Входы:\n" + "\n".join(train["input_contract"]["required"]),
                "Role firewall: " + train["input_contract"]["role_firewall"],
                "Предварительный route contract: " + canonical(train["inference_route"]),
                "План и reference: " + train["input_parameter_resolution"]["freeze"],
                "CHECK firewall: " + train["segmentation_routes"]["CHECK_firewall"],
                "Разрежение inference не уменьшает exhaustive TRAIN YX/ZX/ZY; "
                "route-method effects не становятся эффектом смены checkpoint weights.",
                "Positive support: " + train["input_contract"]["positive_support"],
                "Sampling: " + train["input_contract"]["ranking_role"],
                "Exposure: " + train["balanced_cycle"]["not_stock_epoch"],
                "Inner folds: " + canonical(phases[1]["folds"]) + "\n" + phases[1]["independence"],
                "Inner checkpoint role: " + phases[1]["model_role"],
                "Selection / NO_INNER_GAIN: " + phases[2]["action"],
                "Final from base: " + phases[3]["action"] + "\n" + phases[3]["stop"],
                "Контроллер: " + train["controller"]["valid_event"] + "\n"
                + train["controller"]["parameters"]["provenance"],
                "Нормализация: " + apply["normalization_and_geometry"]["support_definition"],
                "CHECK не мониторит epochs: " + evaluation["training_and_testing"]["CHECK_never_epoch_monitor"],
                "Fully-valid support может квалифицироваться отдельно; affected unknown cases требуют O07. "
                "T30 требует квалифицированный T34; до решения O06 сохраняется BLOCKED_NORMALIZATION_PROFILE.",
                "Прежние evaluation-ссылки — provenance; текущий P14 evaluation0.7. "
                "Resource/device notes старых Mac-публикаций не меняют target: только qualified Ubuntu profile.",
                "Research grouped adapter — отдельная область S14; он не разрешает pooled product training. "
                "Нет произвольной правки scientific settings после CHECK или подмены отсутствующего target base weights.",
            ))
            runtime = train["runtime_and_recovery"]
            recovery = "\n\n".join((
                "DOCUMENT_ONLY checkpoint contents:\n" + "\n".join(runtime["checkpoint_contents"]),
                "Pause/resume: " + runtime["pause_resume"],
                "Cancel/restart: " + runtime["cancel_restart"],
                "Atomicity: " + runtime["atomicity"],
                "Route lineage: " + train["integration"],
                "Смена device/runtime и cross-device resume требуют отдельной квалификации; "
                "документ не создаёт remote GPU checkpoint или admission.",
                "Weights-only != resumable training checkpoint. Actual optimizer/RNG/sampler/controller, "
                "cadence/M/LR prefix/committed validation refs: NOT_PROVIDED. Нет восстановления из одного имени файла.",
                "Техническая ошибка не является convergence/model-selection success. "
                "MODEL_UNAVAILABLE_NO_INNER_GAIN не создаёт финальный FT artifact.",
            ))
            qs = [next(x for x in profile.open_questions if x.id == name) for name in ("O06", "O07", "O15")]
            questions = "\n\n".join(
                f"{q.id}: {q.status.text}; resolved={q.resolved}\n{q.missing}\n{q.boundary}" for q in qs)
            return cls(tuple(sources), tuple((x["id"], canonical(x)) for x in phases), rules, recovery, questions,
                       tuple(canonical(docs[name]) for name in ("P08", "P09", "P14")))
        except (ValueError, TypeError, KeyError, StopIteration, OSError) as exc:
            raise ClientError("UI_TRAINING_DOCUMENT_UNSUPPORTED",
                              "P08/P09/P14 недоступны, изменены или не соответствуют закреплённому TRAIN-only методу.") from exc
