"""Pinned P04/P05 documentary stages and roles; no preparation parameters are resolved here."""
from dataclasses import dataclass
from hashlib import sha256
from compass_czi63x.sources import parse_json
from compass_czi63x.contracts import canonical
from compass_czi63x_ui.source_profile import SourceProfileView, bounded_source_file
from .foundation_client import ClientError


@dataclass(frozen=True)
class PreparationMethod:
    sources: tuple[tuple[str, str, str, str], ...]
    stages: tuple[tuple[int, str, str, str], ...]
    roles: str
    rules: str
    xy_document: str
    preparation_document: str

    @classmethod
    def from_profile(cls, profile):
        if not isinstance(profile, SourceProfileView):
            raise TypeError("Expected pinned SourceProfileView")
        try:
            docs, sources = {}, []
            for source_id, protocol_id, revision, status in (
                ("P04", "CZI63X-XY512-001", "0.4",
                 "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
                ("P05", "CZI63X-ENH3D-001", "3.0",
                 "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
            ):
                source = next(x for x in profile.protocols if x.source_id == source_id)
                path = bounded_source_file(profile.root, source.path)
                with path.open("rb") as stream:
                    raw = stream.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024 or sha256(raw).hexdigest() != source.sha256:
                    raise ValueError("document SHA mismatch")
                doc = parse_json(raw, source_id + " preparation source")
                if (doc["protocol_id"] != protocol_id or doc["revision"] != revision
                        or source.revision != revision or doc["status"] != status
                        or doc["status"] != source.document_status.raw):
                    raise ValueError("unsupported preparation document")
                docs[source_id] = doc
                sources.append((source_id, revision, status, source.sha256))
            xy, prep = docs["P04"], docs["P05"]
            order = ("INPUT", "CALIBRATED_NATIVE", "SPITFIR_NATIVE",
                     "GAUSSIAN_XY_NATIVE", "SOFT_Z_NATIVE", "NORMALIZE_PRESENTATION_N",
                     "MCLAHE_NATIVE_PRESENTATION", "XY512", "RENDER_GEOMETRY", "PUBLISH")
            stages = prep["pipeline"]
            if (tuple(prep["linear_order"]) != order
                    or tuple(stage["id"] for stage in stages) != order
                    or tuple(stage["order"] for stage in stages) != tuple(range(1, 11))
                    or prep["automation"]["human_approval_required"] is not False
                    or prep["permissions_and_exclusions"]["mask_array_read"] is not False
                    or prep["permissions_and_exclusions"]["mask_array_write"] is not False
                    or prep["permissions_and_exclusions"]["PSF"] is not False):
                raise ValueError("unsupported ordering/permissions")
            if (xy["segmentation_routes"] != prep["segmentation_routes"]
                    or prep["segmentation_routes"]["revision"] != "0.3"
                    or prep["segmentation_routes"]["implementation_and_qualification"]
                       != "NOT_RUN; requires independent route-specific receipts"
                    or not isinstance(prep["future_execution"]["segmentation_barrier"], str)
                    or not prep["future_execution"]["segmentation_barrier"]):
                raise ValueError("unsupported preparation/inference boundary")
            active_z = next(x for x in profile.protocols if x.source_id == "P03")
            if active_z.revision != "0.7":
                raise ValueError("current ZWIN family mismatch")
            representation = prep["representation_contract"]
            roles = "\n\n".join(name + ": " + representation[key] for name, key in (
                ("Native raw — измерения", "raw"),
                ("W — вход модели, digital units", "working"),
                ("V — только представление", "presentation"),
                ("Геометрия display", "physical_view"),
            ))
            rules = "\n\n".join((
                "DOCUMENT_ONLY — определения метода; actual scalar/kernel/runtime/stage receipts: NOT_PROVIDED.",
                "Одно геометрическое преобразование XY512 в каждой W/V ветви после native SPITFIR и "
                "MCLAHE. P04 не запускается отдельным resize перед P05. " + next(stage for stage in stages if stage["id"] == "XY512")["ordering_constraint"],
                "Scalar lineage: " + prep["scalar_mask_contract"]["admission"],
                "Допустимые scalar inputs: " + prep["scalar_mask_contract"]["allowed"],
                "Missing scalar inputs: " + prep["scalar_mask_contract"]["use"],
                "Actual identity reason отсутствует, пока не получен stage receipt. Определения политики:\n"
                + canonical(prep["automatic_fault_policy"]),
                "P03 resolver v" + active_z.revision + " / " + active_z.sha256
                + "; прежние ссылки на ZWIN v0.2 — provenance. "
                "Raw numeric route v0.6 retained by document v0.7 не требует рейтинга/масок.",
                "Граница подготовки: " + prep["future_execution"]["segmentation_barrier"],
                "Segmentation routes v" + prep["segmentation_routes"]["revision"]
                + " относятся к последующему inference; implementation/qualification NOT_RUN. "
                "Этот экран не выбирает route, D, план или linking thresholds.",
                "Нет PSF, mask-array I/O, выбора по CHECK, sweep или ручной оценки/одобрения подготовки. "
                "V не является model input или authority для флюоресценции.",
                "READY_TECHNICAL/READY_WITH_IDENTITY_STAGES требуют фактического readback/commit. "
                "Наличие метода или schema не подтверждает готовность изображений/биологию.",
            ))
            return cls(tuple(sources), tuple((s["order"], s["id"], s["name_ru"], canonical(s)) for s in stages),
                       roles, rules, canonical(xy), canonical(prep))
        except (ValueError, TypeError, KeyError, StopIteration, OSError) as exc:
            raise ClientError("UI_PREPARATION_DOCUMENT_UNSUPPORTED",
                              "P04/P05 недоступны, изменены или не соответствуют закреплённому рецепту.") from exc
