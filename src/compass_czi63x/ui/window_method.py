"""Pinned ZWIN v0.7 (numeric v0.6 retained) document view; no window/geometry calculation or runtime adoption."""
from dataclasses import dataclass
from hashlib import sha256

from compass_czi63x.sources import parse_json
from compass_czi63x.contracts import canonical
from compass_czi63x_ui.source_profile import SourceProfileView, bounded_source_file
from .foundation_client import ClientError


@dataclass(frozen=True)
class WindowMethod:
    source_sha256: str
    document_status: str
    scientific_status: str
    summary: str
    states_json: str
    document_json: str

    @classmethod
    def from_profile(cls, profile):
        if not isinstance(profile, SourceProfileView):
            raise TypeError("Expected a pinned SourceProfileView")
        try:
            source = next(x for x in profile.protocols if x.source_id == "P03")
            path = bounded_source_file(profile.root, source.path)
            with path.open("rb") as stream:
                raw = stream.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024 or sha256(raw).hexdigest() != source.sha256:
                raise ValueError("document SHA mismatch")
            doc = parse_json(raw, "P03 ZWIN source")
            if (doc["schema"] != "czi63x-zwindow-protocol-06" or doc["revision"] != "0.7"
                    or source.revision != "0.7"
                    or doc["document_status"] != "FROZEN_METHOD_DEFINITION"
                    or doc["document_status"] != source.document_status.raw
                    or doc["scientific_status"] != "PROVISIONAL_NOT_BIOLOGICALLY_QUALIFIED"
                    or doc["completion"]["scientific_qualification"] is not False
                    or doc["completion"]["accepted_crop"] is not None):
                raise ValueError("unsupported document revision/status")
            summary = "\n\n".join((
                "DOCUMENT_ONLY — определения, не измерения выбранной сцены.",
                "Геометрия: " + doc["coordinates"]["geometry_formula"],
                "Source-Z: " + doc["coordinates"]["indices"],
                "Центры: " + doc["coordinates"]["center_span_um"],
                "Voxel support: " + doc["coordinates"]["nominal_voxel_support_um"],
                "Primary AF488: " + doc["selection"]["primary_family"],
                "Optional object-H: " + doc["selection"]["object_tie"],
                "Нет object-H: " + doc["object_evidence"]["missing_objects"],
                "Low information: " + doc["selection"]["low_information_override"],
                "Шум: " + doc["noise"]["missing_model"],
                "Измерения: " + doc["raw_metrics"]["window_score"],
                "Sensitivity: " + str(doc["sensitivity"]["scenario_count"]) + " declared scenarios; "
                + doc["sensitivity"]["interpretation"],
                "Полный ожидаемый состав: " + doc["completion"]["inventory_coverage"],
                "Ограничения:\n" + "\n".join(doc["limitations"]),
            ))
            return cls(source.sha256, doc["document_status"], doc["scientific_status"], summary,
                       canonical(doc["statuses"]), canonical(doc))
        except (ValueError, TypeError, KeyError, StopIteration, OSError) as exc:
            raise ClientError("UI_WINDOW_DOCUMENT_UNSUPPORTED",
                              "P03 недоступен, изменён или не соответствует закреплённому ZWIN v0.7 (numeric v0.6 retained).") from exc
