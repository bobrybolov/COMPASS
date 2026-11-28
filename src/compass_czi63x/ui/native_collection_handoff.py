"""Independent immutable UI collection handoff; no IO, execution or server schema."""
from dataclasses import dataclass

from compass_czi63x.contracts import require
from compass_czi63x.source_byte_binding import DeclaredBytePlan
from compass_czi63x.native_plane_collection_plan import NativePlaneCollectionPlan
from .native_plane_report_presentation import NativePlaneReportContext


@dataclass(frozen=True)
class NativeCollectionIntentHandoff:
    context: NativePlaneReportContext
    source_plan: DeclaredBytePlan
    plan: NativePlaneCollectionPlan

    @classmethod
    def capture(cls, *, context, source_plan, plan):
        require(isinstance(context, NativePlaneReportContext)
                and isinstance(source_plan, DeclaredBytePlan)
                and isinstance(plan, NativePlaneCollectionPlan),
                "Нужны независимые исходные контекст, source plan и collection plan.",
                code="UI_COLLECTION_HANDOFF_ORIGINALS_REQUIRED")
        context = NativePlaneReportContext.capture(profile=context.profile,
            biological_project_id=context.biological_project_id, source=context.source,
            environment_kind=context.environment_kind, workspace=context.workspace)
        source_plan = DeclaredBytePlan.from_dict(source_plan.to_dict())
        plan = NativePlaneCollectionPlan.from_dict(plan.to_dict())
        source = source_plan.to_dict()
        require(plan.source_plan.data_json == source_plan.data_json
                and source["namespace_id"] == context.profile.project_id
                and source["project_id"] == context.biological_project_id
                and source["source_fingerprint"] == context.profile.source_fingerprint
                and source["source_record"] == context.source.to_dict()
                and source["source_record"]["environment_kind"] == context.environment_kind,
                "План коллекции отличается от независимого исходного контекста.",
                code="UI_COLLECTION_HANDOFF_SOURCE_MISMATCH", status=409)
        return cls(context, source_plan, plan)

    def validated(self):
        return type(self).capture(context=self.context, source_plan=self.source_plan, plan=self.plan)

    @property
    def key(self):
        return self.context.key + (self.source_plan.plan_sha256, self.plan.plan_sha256)
