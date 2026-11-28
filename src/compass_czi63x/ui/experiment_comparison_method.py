"""Source-bound E01–E20 requirements and P12 rules, not comparison data."""
from dataclasses import dataclass
from hashlib import sha256
import re

from compass_czi63x.contracts import canonical
from compass_czi63x.sources import parse_json
from compass_czi63x_ui.source_profile import SourceProfileView, bounded_source_file
from .foundation_client import ClientError
from .screen_catalogue import screen_catalogue


@dataclass(frozen=True)
class ExperimentViewRequirement:
    view_id: str
    title: str
    unit: str | None
    source_binding_status: str
    proposed_binding: str


@dataclass(frozen=True)
class ExperimentComparisonMethod:
    source: tuple
    views: tuple[ExperimentViewRequirement, ...]
    rules: str
    questions: str
    document: str

    @classmethod
    def from_profile(cls, profile):
        if not isinstance(profile, SourceProfileView):
            raise TypeError("Expected source-pinned profile")
        try:
            def read(relative):
                with bounded_source_file(profile.root, relative).open("rb") as stream:
                    raw = stream.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024:
                    raise ValueError("source too large")
                return raw
            source = next(x for x in profile.protocols if x.source_id == "P12")
            raw = read(source.path)
            if sha256(raw).hexdigest() != source.sha256:
                raise ValueError("P12 SHA mismatch")
            doc = parse_json(raw, "P12 comparison source")
            if (doc["protocol_id"] != "CZI63X-EXPERIMENT-COMPARE-001" or doc["revision"] != "0.4"
                    or source.revision != "0.4" or doc["status"] != "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"
                    or source.document_status.raw != doc["status"]):
                raise ValueError("unsupported experiment source")
            catalogue = screen_catalogue()
            guide_raw, inventory_raw = read(catalogue["source_path"]), read("docs/design/registers/chart_inventory_101.json")
            if (sha256(guide_raw).hexdigest() != catalogue["source_sha256"]
                    or sha256(inventory_raw).hexdigest() != catalogue["chart_inventory_sha256"]):
                raise ValueError("comparison inventory SHA mismatch")
            section = guide_raw.decode("utf-8").split("### 4.2. E01–E20:", 1)[1].split("### 4.3.", 1)[0]
            proposed = {}
            for line in section.splitlines():
                match = re.fullmatch(r"\| (E\d{2}) \| (.*?) \| (.*?) \|", line)
                if match:
                    identity, title, binding = match.groups()
                    if identity in proposed:
                        raise ValueError("duplicate E proposal")
                    proposed[identity] = (title, binding)
            expected = {f"E{i:02}" for i in range(1, 21)}
            rows = next(x["views"] for x in catalogue["screens"] if x["screen_id"] == "S13")
            if set(proposed) != expected or len(rows) != 20 or {x["view_id"] for x in rows} != expected:
                raise ValueError("incomplete E01–E20")
            views = []
            for row in rows:
                if row["renderer_implementation"] != "MISSING" or row["observed_results_present"]:
                    raise ValueError("source is not an observed comparison")
                title, binding = proposed[row["view_id"]]
                if title != row["title"]:
                    binding = "Guide title: " + title + "\n" + binding
                views.append(ExperimentViewRequirement(row["view_id"], row["title"], row["unit"],
                                                      row["source_binding_status"], binding))
            rules = "\n\n".join((
                "DOCUMENT_ONLY — 20 expected E views; proposed bindings are not implemented comparison DTOs. "
                "Actual comparison snapshot/project metric rows/same-time contrasts/generation/coverage: NOT_PROVIDED.",
                "Route definition (document only):\n" + canonical(doc["segmentation_routes"]),
                "Main eight-project comparison requires a uniform frozen route policy. Mixed routes are "
                "ROUTE_VERSION_CONFOUNDED; route-method comparisons remain separate from AB/BC. "
                "Actual route/profile/plan/qualification/logit basis: NOT_PROVIDED.",
                "Scope:\n" + canonical(doc["scope"]),
                "Readiness / common model contract:\n" + canonical(doc["readiness"]),
                "Scientific inference limits:\n" + canonical(doc["inference"]),
                "Aggregation, anatomy, sampling, overlap:\n" + canonical(doc["aggregation"]),
                "Normalizations and permitted domains:\n" + canonical(doc["normalization"]),
                "Declared linear analysis:\n" + canonical(doc["linear_analysis"]),
                "Required immutable output fields:\n" + canonical(doc["output_contract"]),
                "One registered project is one biological n. Eight design slots are not eight observed projects. "
                "Objects/scenes/technical repeats cannot produce biological p/SEM/CI; independent projects are not longitudinal repeats.",
                "Main contrast needs one verified frozen COMMON C, exact weights/reference/recipe identities and "
                "metric-specific anatomy/sampling/fluorescence comparability. A release ID alone is not verification. "
                "MODEL_VERSION_CONFOUNDED blocks standardized contrasts while descriptive project rows remain separate.",
                "Actual registered CHECK availability limits accuracy, not independently qualified C measurements. "
                "No requirement for new GT in all eight projects and no best local model selected from effects/CHECK.",
                "Difference/fold/log2fold validity comes from actual metric domain/denominators, not a global switch. "
                "No epsilon/pseudocount, invented denominator or frontend aggregation; signed net values are not clipped.",
                "Unqualified/missing/stale/unsupported/valid-empty/numeric zero remain distinct with reason and support. "
                "Absent values and failed/QC scenes remain visible in actual coverage; no cohort filtering to improve results.",
                "O05/O06/O15 and other scoped questions remain open. T34 affected normalization remains blocked; "
                "source formulas do not install defaults or grant execution.",
                "P12 declares generalization separately; S14 does not replace this product comparison. "
                "Expected registry.changed/model_set.assigned/metric_ledger.updated/report.frozen/generation.stale "
                "events are not claimed connected by this source/read-only component.",
            ))
            questions = "\n\n".join(
                f"{q.id}: {q.status.text}; resolved={q.resolved}\n{q.missing}\n{q.boundary}"
                for name in ("O05", "O06", "O08", "O09", "O10", "O12", "O15", "O20")
                for q in (next(x for x in profile.open_questions if x.id == name),))
            return cls(("P12", source.revision, source.document_status.raw, source.sha256),
                       tuple(views), rules, questions, canonical(doc))
        except (ValueError, TypeError, KeyError, IndexError, StopIteration, OSError) as exc:
            raise ClientError("UI_EXPERIMENT_DOCUMENT_UNSUPPORTED",
                              "Pinned P12/guide/E01–E20 inventory недоступны или изменены.") from exc
