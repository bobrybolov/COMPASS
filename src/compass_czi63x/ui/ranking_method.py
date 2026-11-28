"""Pinned P02 document view, not an installed/qualified ranking profile."""
from dataclasses import dataclass
from hashlib import sha256

from compass_czi63x.sources import parse_json
from compass_czi63x.contracts import canonical
from compass_czi63x_ui.source_profile import SourceProfileView, bounded_source_file
from .foundation_client import ClientError


@dataclass(frozen=True)
class RankingMethod:
    source_sha256: str
    document_status: str
    stages: tuple[str, ...]
    probes: tuple[str, ...]
    document_json: str
    calibration_question: str

    @classmethod
    def from_profile(cls, profile):
        if not isinstance(profile, SourceProfileView):
            raise TypeError("Expected a pinned SourceProfileView")
        try:
            source = next(x for x in profile.protocols if x.source_id == "P02")
            path = bounded_source_file(profile.root, source.path)
            with path.open("rb") as stream:
                raw = stream.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024 or sha256(raw).hexdigest() != source.sha256:
                raise ValueError("document SHA mismatch")
            document = parse_json(raw, "P02 ranking source")
            if (document["protocol_id"] != "CZI63X-RANK-001" or document["revision"] != "2.1"
                    or source.revision != "2.1" or document["status"] != source.document_status.raw
                    or document["scientific_acceptance"] is not False):
                raise ValueError("unsupported ranking document revision/status")
            stages = document["stages"]
            probes = document["probe_plan"]["reference_probes"]
            if (not isinstance(stages, list) or not all(isinstance(x, str) for x in stages)
                    or not isinstance(probes, list) or len(probes) != 8
                    or not all(isinstance(x, str) for x in probes)):
                raise ValueError("incomplete reference method")
            question = next(x for x in profile.open_questions if x.id == "O04")
            note = (f"{question.id}: {question.status.text}; resolved={question.resolved}\n"
                    f"{question.missing}\n{question.boundary}")
            return cls(source.sha256, source.document_status.text, tuple(stages),
                       tuple(probes), canonical(document), note)
        except (ValueError, TypeError, KeyError, StopIteration, OSError) as exc:
            raise ClientError("UI_RANKING_DOCUMENT_UNSUPPORTED",
                              "P02 недоступен, изменён или не соответствует закреплённому документу.") from exc
