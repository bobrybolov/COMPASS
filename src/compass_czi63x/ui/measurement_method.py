"""Pinned measurement/QC definitions only; no numerical processing or metric rows."""
from dataclasses import dataclass
from hashlib import sha256

from compass_czi63x.contracts import canonical
from compass_czi63x.sources import parse_json
from compass_czi63x_ui.source_profile import SourceProfileView, bounded_source_file
from .foundation_client import ClientError


@dataclass(frozen=True)
class MeasurementMethod:
    sources: tuple
    families: tuple[tuple[str, str], ...]
    support_rules: str
    questions: str
    documents: tuple[str, ...]

    @classmethod
    def from_profile(cls, profile):
        if not isinstance(profile, SourceProfileView):
            raise TypeError("Expected source-pinned profile")
        specs = (
            ("P10", "protocol_id", "CZI63X-MEASURE3D-001", "0.7", "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
            ("P11", "protocol_id", "CZI63X-REPORT-001", "0.6", "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
            ("P13", "protocol_id", "CZI63X-COMPARE-001", "0.6", "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
            ("P14", "contract_id", "CZI63X-ANNSET-001-EVAL", "0.7", "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
            ("P15", "protocol_id", "CZI63X-SPLITMERGE-001", "0.4", "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
            ("P16", "protocol_id", "CZI63X-PRIORITY-OBJECT-QC-001", "0.4", "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
            ("P17", "protocol_id", "CZI63X-PREPARATION-COMPARE-001", "0.3", "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"),
        )
        try:
            docs, sources = {}, []
            for name, key, identifier, revision, status in specs:
                source = next(x for x in profile.protocols if x.source_id == name)
                with bounded_source_file(profile.root, source.path).open("rb") as stream:
                    raw = stream.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024 or sha256(raw).hexdigest() != source.sha256:
                    raise ValueError("measurement source SHA mismatch")
                doc = parse_json(raw, name + " measurement source")
                if (doc[key] != identifier or source.revision != revision or doc["revision"] != revision
                        or doc["status"] != status or source.document_status.raw != status):
                    raise ValueError("unsupported measurement definition")
                docs[name] = doc
                sources.append((name, revision, status, source.sha256))
            measure, compare, candidate, qc, arms = (docs[k] for k in ("P10", "P13", "P15", "P16", "P17"))
            route = measure["segmentation_routes"]
            if any(doc["segmentation_routes"] != route for doc in docs.values()):
                raise ValueError("inconsistent route definitions across measurement families")
            def sections(doc, keys):
                return canonical({key: doc[key] for key in keys})
            families = (
                ("Области / guard / counts", sections(measure, ("domains_and_volume", "guard_calibration", "counts"))),
                ("Native raw / net fluorescence", sections(measure, ("raw_transfer", "fluorescence"))),
                ("Физическая морфометрия", canonical(measure["morphometry"])),
                ("Common ROI / tissue / отношения", sections(compare, ("shared_domain", "ratio_rules", "tissue_and_complement"))),
                ("Эталоны и нормализация", sections(compare, ("normalization_chain", "reference_registry", "normalization_exclusions"))),
                ("Split/merge — кандидаты и GT", sections(candidate, ("automatic_candidates", "reference_based_evaluation", "full_project_metrics"))),
                ("Priority488 QC", sections(qc, ("required_object_evidence", "object_decision", "scene_statistics",
                                                   "scene_decision_order", "project_accounting", "effect_on_measurements"))),
                ("A/B/C — область контраста", sections(arms, ("arms", "planned_contrasts", "measurement_contract",
                                                               "evaluation_contract", "completion"))),
            )
            families += (("Маршрут / применимость QC", canonical({
                "route": route, "route_identity": measure["input_contract"]["route_identity"],
                "logit_basis_and_QC": qc["cellpose_metrics"][:2],
                "candidate_route_limit": candidate["route_limit"],
                "AB_BC_route_firewall": arms["same_inference_route_in_every_arm"]})),)
            support = "\n\n".join((
                "DOCUMENT_ONLY — ни один приведённый порог/профиль не является текущим вычисленным значением.",
                "Actual generation, object/scene ledger, numeric/eligible/expected counts, values, denominator/support/hash: NOT_PROVIDED.",
                "Actual route/profile/plan/grid/D-link reference/qualification/logit basis: NOT_PROVIDED. "
                "THREE_ORIENTATION_SUM and YX_SINGLE are distinct. Fused-logit metrics are null/NOT_APPLICABLE_ROUTE "
                "for stitching until its separate frozen QC profile is qualified; scene evidence UNKNOWN_QC_PROFILE, "
                "never automatic PASS or rescaled fused threshold.",
                "Raw authority: " + measure["input_contract"]["raw_authority"],
                "Missing raw/geometry: " + measure["input_contract"]["failure"],
                "Negative net: " + measure["fluorescence"]["corrected"],
                "Empty guard: " + measure["guard_calibration"]["empty_frame"],
                "Tissue authority: " + compare["tissue_and_complement"]["tissue_mask_authority"],
                "Unknown tissue: " + compare["tissue_and_complement"]["automation_and_missing"],
                "Native sum vs physical integral: " + compare["fluorescence_per_volume"]["native_sum_warning"],
                "Candidate is not true error: " + candidate["full_project_metrics"]["no_GT"],
                "QC missing original flow: " + qc["cellpose_metrics"][2]["limits"],
                "Empty prediction: " + qc["scene_statistics"]["empty"],
                "QC no deletion: " + qc["effect_on_measurements"],
                "Report MetricValue fields:\n" + "\n".join(docs["P11"]["data_contract"]["metric_value"]),
                "Known expected count=0 / valid-empty / missing inference / failed read — разные основания. "
                "UI не создаёт пустые маски или MetricValue строки из отсутствия данных. "
                "Фильтр представления не меняет scientific cohort или expected denominator.",
                "P15 text references EVAL0.2 as provenance; current P14 is EVAL0.6. "
                "Old ZWIN0.2 in P11 is provenance; current project source is ZWIN0.6. "
                "Исходные определения не закрывают O и не запускают свои внешние lifecycle инструкции.",
                "O06/O15 unresolved: affected T34 BLOCKED_NORMALIZATION_PROFILE; отсутствие "
                "guard/shell/tissue/reference блокирует только соответствующие величины. "
                "Нет k=1, shell=0 или автоматической новой аннотации.",
            ))
            questions = "\n\n".join(
                f"{q.id}: {q.status.text}; resolved={q.resolved}\n{q.missing}\n{q.boundary}"
                for name in ("O06", "O07", "O08", "O09", "O10", "O12", "O15", "O20")
                for q in (next(x for x in profile.open_questions if x.id == name),))
            return cls(tuple(sources), families, support, questions,
                       tuple(canonical(docs[name]) for name, *_ in specs))
        except (ValueError, TypeError, KeyError, StopIteration, OSError) as exc:
            raise ClientError("UI_MEASUREMENT_DOCUMENT_UNSUPPORTED",
                              "Закреплённые measurement/QC определения недоступны или изменены.") from exc
