"""P06 budget/method document and current O03/O04 gates; never an assignment."""
from dataclasses import dataclass
from hashlib import sha256
from compass_czi63x.sources import parse_json
from compass_czi63x.contracts import canonical
from compass_czi63x_ui.source_profile import SourceProfileView, bounded_source_file
from .foundation_client import ClientError


@dataclass(frozen=True)
class SplitMethod:
    source_sha256: str
    revision: str
    status: str
    slots: tuple[tuple[str, float], ...]
    summary: str
    questions: str
    document_json: str

    @classmethod
    def from_profile(cls, profile):
        if not isinstance(profile, SourceProfileView):
            raise TypeError("Expected pinned SourceProfileView")
        try:
            source = next(x for x in profile.protocols if x.source_id == "P06")
            path = bounded_source_file(profile.root, source.path)
            with path.open("rb") as stream:
                raw = stream.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024 or sha256(raw).hexdigest() != source.sha256:
                raise ValueError("document SHA mismatch")
            doc = parse_json(raw, "P06 sampling source")
            if (doc["protocol_id"] != "CZI63X-ANNSET-001" or doc["revision"] != "0.5"
                    or source.revision != "0.5"
                    or doc["status"] != source.document_status.raw
                    or doc["status"] != "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"):
                raise ValueError("unsupported sampling source")
            selection = doc["selection_and_split"]
            if selection["count"] != {"physical_scenes": 6, "TRAIN": 2, "CHECK_LOCKED": 4,
                                      "channel_stacks_total": 18}:
                raise ValueError("unsupported sampling budget")
            train, check = selection["TRAIN_quantile_targets"], selection["CHECK_quantile_targets"]
            if len(train) != 2 or len(check) != 4:
                raise ValueError("incomplete slot definitions")
            slots = tuple(("TRAIN", x) for x in train) + tuple(("CHECK_LOCKED", x) for x in check)
            question_rows = [next(x for x in profile.open_questions if x.id == name)
                             for name in ("O03", "O04")]
            questions = "\n\n".join(
                f"{q.id}: {q.status.text}; resolved={q.resolved}\n{q.missing}\n{q.boundary}"
                for q in question_rows)
            active_z = next(x for x in profile.protocols if x.source_id == "P03")
            if active_z.revision != "0.7":
                raise ValueError("current P03 family mismatch")
            summary = "\n\n".join((
                "DOCUMENT_ONLY: бюджет и предложенный метод P06, не фактический split/annotation task.",
                "6 общих физических сцен, TRAIN2 / CHECK4, три целевых канала = 18 channel stacks. "
                "Фактические существующие TRAIN/CHECK восьми проектов берутся из реестров; "
                "2+4 не назначаются автоматически каждому проекту.",
                "Отбор: " + selection["quality_only"],
                "Целевая функция:\n" + "\n".join(selection["objective_lexicographic"]),
                "Неполные данные: " + selection["incomplete_or_infeasible"],
                "Freeze: " + selection["freeze"],
                "Происхождение source groups: O03 остаётся предложением, административные IDs "
                "не подтверждают независимость, closure или допустимость CHECK.",
                "Количество проверяемых YX плоскостей определяется фактическими core; "
                "162 из P06 — типовой пример, не текущий task count.",
                "Текущий P06 v0.5: прежние ссылки на P03 v0.2 — provenance. "
                "Действующий resolver P03 v" + active_z.revision + "; SHA256 " + active_z.sha256
                + ". H_rank выборки не заменяется raw H ZWIN. Старый запрет all-zero raw v0.2 "
                "не переносится на raw route v0.6.",
                "Inference routes принадлежат последующим этапам; " +
                doc["segmentation_routes"]["CHECK_firewall"] +
                ". Квалификация маршрутов NOT_RUN; этот экран не рассчитывает D/stride/link profile.",
                "CHECK не подбирает параметры, модель, эпоху, обработку или эталон. "
                "Нет ручной перестановки/замены CHECK или добавления сцен ради выполнимости.",
            ))
            return cls(source.sha256, doc["revision"], doc["status"], slots, summary, questions, canonical(doc))
        except (ValueError, TypeError, KeyError, StopIteration, OSError) as exc:
            raise ClientError("UI_SPLIT_DOCUMENT_UNSUPPORTED",
                              "P06 недоступен, изменён или не соответствует закреплённому sampling v0.5.") from exc
