"""S14 source design requirements; no actual fold assignment, training or inference."""
from dataclasses import dataclass
from hashlib import sha256
import re

from compass_czi63x.contracts import canonical
from compass_czi63x.sources import parse_json
from compass_czi63x_ui.source_profile import SourceProfileView, bounded_source_file
from .foundation_client import ClientError
from .screen_catalogue import screen_catalogue

@dataclass(frozen=True)
class ScenarioTargetRequirement:
    scenario_id: str
    target: str
    kind: str
    design_json: str


@dataclass(frozen=True)
class ResearchViewRequirement:
    view_id: str
    title: str
    unit: str | None
    source_binding_status: str
    proposed_binding: str


@dataclass(frozen=True)
class GeneralizationMethod:
    source: tuple
    cells: tuple[ScenarioTargetRequirement, ...]
    views: tuple[ResearchViewRequirement, ...]
    nominal_cost_json: str
    rules: str
    questions: str
    document: str
    template_sha256: str | None
    template_status: str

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
            source = next(x for x in profile.protocols if x.source_id == "P19")
            raw = read(source.path)
            if sha256(raw).hexdigest() != source.sha256:
                raise ValueError("P19 SHA mismatch")
            doc = parse_json(raw, "P19 research source")
            if (doc["protocol_id"] != "CZI63X-GENERALIZATION-001" or doc["revision"] != "0.3"
                    or source.revision != "0.3" or doc["status"] != "SPECIFIED_PROVISIONAL_NOT_IMPLEMENTED_NOT_EXECUTED"
                    or source.document_status.raw != doc["status"]):
                raise ValueError("unsupported research source")
            # P19 v0.2 binds no scenario template. Never infer an active dependency
            # from provenance adjacency or expand nominal counts into assigned rows.
            cells = []
            cost = doc["cost"]
            if any(cost[k] != v for k, v in (("outer_scenarios", 14), ("outer_target_checkpoints", 42),
                    ("inner_fits_per_outer_target", 2), ("inner_target_fits", 84),
                    ("nominal_total_training_runs", 126))):
                raise ValueError("nominal design changed")
            catalogue = screen_catalogue()
            guide_raw = read(catalogue["source_path"])
            inventory_raw = read("docs/design/registers/chart_inventory_101.json")
            if (sha256(guide_raw).hexdigest() != catalogue["source_sha256"]
                    or sha256(inventory_raw).hexdigest() != catalogue["chart_inventory_sha256"]):
                raise ValueError("research view catalogue SHA mismatch")
            section = guide_raw.decode("utf-8").split("### 4.3. E21–E31:", 1)[1].split("### 4.4.", 1)[0]
            proposed = {}
            for line in section.splitlines():
                match = re.fullmatch(r"\| (E\d{2}) \| (.*?) \| (.*?) \|", line)
                if match:
                    identity, title, binding = match.groups()
                    if identity in proposed:
                        raise ValueError("duplicate research view binding")
                    proposed[identity] = (title, binding)
            expected = {f"E{i:02}" for i in range(21, 32)}
            rows = next(s["views"] for s in catalogue["screens"] if s["screen_id"] == "S14")
            if set(proposed) != expected or len(rows) != 11 or {x["view_id"] for x in rows} != expected:
                raise ValueError("incomplete research inventory")
            views = []
            for row in rows:
                if row["renderer_implementation"] != "MISSING" or row["observed_results_present"]:
                    raise ValueError("source row is not observed research")
                title, binding = proposed[row["view_id"]]
                if title != row["title"]:
                    binding = "Guide title: " + title + "\n" + binding
                views.append(ResearchViewRequirement(row["view_id"], row["title"], row["unit"],
                                                      row["source_binding_status"], binding))
            rules = "\n\n".join((
                "DOCUMENT_ONLY — current P19 definition. Scenario template: NOT_BOUND; actual immutable plan: NOT_REGISTERED. "
                "Nominal source counts are not scenario assignments, project IDs, biological n or observed coverage.",
                "Actual immutable plan, eligible/runnable/blocked/completed counts, checkpoint hashes, "
                "freeze barrier, ETA/resource cost, full-design summary: NOT_PROVIDED.",
                "Nominal source budget only: 42 outer + 84 inner = 126 planned trajectories. "
                "Publication/audit is not execution and does not enqueue these fits.",
                "Evidence levels:\n" + canonical(doc["evidence_levels"]),
                "Checkpoint vs procedure:\n" + canonical(doc["checkpoint_vs_procedure"]),
                "Existing data budget:\n" + canonical(doc["data_budget"]),
                "Fixed programme:\n" + canonical(doc["fixed_linear_program"]),
                "Per-fold route and TRAIN-fitted reference/test-use lineage (document only):\n"
                + canonical(doc["segmentation_routes"]),
                "Grouped research adapter — proposed, not pooled product permission:\n"
                + canonical(doc["training_extension_to_adapter_0_1"]),
                "Leakage firewall:\n" + canonical(doc["leakage_firewall"]),
                "Aggregation/claims:\n" + canonical(doc["aggregation_and_claims"]),
                "NO_CHECK_GT / INSUFFICIENT_GROUP_TRAIN_SUPPORT are possible backend reasons, not assigned "
                "to these source rows. No new annotation tasks or missing local models are created to fill a matrix.",
                "O21 is unresolved: strict original freeze barrier remains; PENDING/RUNNING/PAUSED cannot "
                "release CHECK. Terminal missing-model closure is a proposal, not accepted policy. "
                "After CHECK a new study revision retains reuse history.",
                "EXACT_CHECKPOINT_TEST may be independently eligible with its own immutable checkpoint, "
                "qualified held-out biological n and CHECK GT; absent procedure folds do not prove it ineligible. "
                "Diagonal/off-diagonal location never establishes novelty.",
                "Local/common/research generations remain distinct; primary common C is not replaced by research. "
                "One project is biological n; 42 cells, channels, scenes and folds do not increase n. "
                "Unknown pretraining/test-use lineage stays UNKNOWN_OR_CONTAMINATED.",
                "Affected T34 remains BLOCKED_NORMALIZATION_PROFILE until O06/O15 resolution. "
                "No k=1/default profile, CHECK tuning, invented ETA or scientific values.",
                "Expected research events are generalization.eligibility_changed, training.selection_finished, "
                "model.frozen, report.frozen, job.state_changed and generation.stale; this availability panel "
                "does not claim a connected research event consumer or modify the shared event cursor.",
            ))
            questions = "\n\n".join(
                f"{q.id}: {q.status.text}; resolved={q.resolved}\n{q.missing}\n{q.boundary}"
                for name in ("O05", "O06", "O07", "O15", "O21")
                for q in (next(x for x in profile.open_questions if x.id == name),))
            return cls(("P19", source.revision, source.document_status.raw, source.sha256),
                       tuple(cells), tuple(views), canonical(cost), rules, questions, canonical(doc), None, "NOT_BOUND")
        except (ValueError, TypeError, KeyError, IndexError, StopIteration, OSError) as exc:
            raise ClientError("UI_GENERALIZATION_DOCUMENT_UNSUPPORTED",
                              "Pinned P19/template/research inventory недоступны или изменены.") from exc
