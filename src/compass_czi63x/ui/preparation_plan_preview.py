"""API1.31 intent consumer. No source verification, arrays, commands or execution."""
from dataclasses import dataclass
from hashlib import sha256
import json

from compass_czi63x.contracts import ContractError, canonical, identifier
from compass_czi63x.sources import SourceProfile
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from compass_czi63x.preparation_plan_contract import (
    PreparationPlanRequest, PreparationPlanView, build_preparation_plan,
)
from .foundation_client import ClientError, Snapshot

PATH = "/v1/preparation-plans/preview"


def _error(code, message):
    return ClientError(code, message)


@dataclass(frozen=True)
class PreparationPreviewContext:
    profile: SourceProfile
    biological_project_id: str
    environment_kind: str
    workspace: WorkspaceIdentityView

    @classmethod
    def capture(cls, *, profile, biological_project_id, environment_kind, workspace):
        if (not isinstance(profile, SourceProfile) or not identifier(biological_project_id)
                or environment_kind not in ("REAL", "SYNTHETIC")
                or not isinstance(workspace, WorkspaceIdentityView)):
            raise _error("UI_PREPARATION_CONTEXT_REQUIRED",
                         "Нужны исходный source profile, biological project и workspace.")
        try:
            workspace = WorkspaceIdentityView.from_dict(workspace.to_dict())
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise _error("UI_PREPARATION_WORKSPACE_MISMATCH", "Workspace identity не подтверждена.") from exc
        value = workspace.to_dict()
        if (value["namespace_id"] != profile.project_id
                or value["source_fingerprint"] != profile.source_fingerprint
                or value["environment_kind"] != environment_kind):
            raise _error("UI_PREPARATION_WORKSPACE_MISMATCH",
                         "Workspace относится к другому исходному namespace/environment.")
        return cls(profile, biological_project_id, environment_kind, workspace)


@dataclass(frozen=True)
class PreparationPreviewAttempt:
    context: PreparationPreviewContext
    request: PreparationPlanRequest

    @classmethod
    def capture(cls, request, *, context):
        if not isinstance(context, PreparationPreviewContext) or not isinstance(request, PreparationPlanRequest):
            raise _error("UI_PREPARATION_REQUEST_REQUIRED", "Нужен исходный typed request и captured context.")
        context = PreparationPreviewContext.capture(profile=context.profile,
            biological_project_id=context.biological_project_id,
            environment_kind=context.environment_kind, workspace=context.workspace)
        try:
            request = PreparationPlanRequest.from_dict(request.to_dict())
            value = request.to_dict()
            if value["schema_version"] != "preparation-plan-request/2":
                raise _error("UI_PREPARATION_PROJECT_REQUIRED",
                             "DTO/1: project association NOT_ESTABLISHED; нужен явный request/2.")
            if (value["biological_project_id"] != context.biological_project_id
                    or value["environment_kind"] != context.environment_kind):
                raise _error("UI_PREPARATION_PROJECT_MISMATCH",
                             "Исходный запрос относится к другому biological project/environment.")
            # Validate the definition and original profile without claiming upstream verification.
            build_preparation_plan(request, profile=context.profile)
        except ContractError as exc:
            raise ClientError(exc.code, exc.message_ru, status=exc.status) from exc
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise _error("UI_PREPARATION_REQUEST_INVALID",
                         "Исходный typed request повреждён или не декодируется; новый запрос не создан.") from exc
        return cls(context, request)

    @property
    def key(self):
        c = self.context
        return (c.biological_project_id, c.environment_kind, c.workspace.revision,
                c.profile.project_id, c.profile.source_fingerprint, c.profile.profile_sha256,
                sha256(self.request.data_json.encode()).hexdigest())


@dataclass(frozen=True)
class PreparationPreviewPresentation:
    attempt: PreparationPreviewAttempt
    snapshot: Snapshot
    view: PreparationPlanView

    @classmethod
    def parse(cls, value, *, attempt):
        if not isinstance(attempt, PreparationPreviewAttempt):
            raise _error("UI_PREPARATION_REQUEST_REQUIRED", "Исходная попытка отсутствует.")
        # Revalidate even typed wrappers: direct dataclass construction is not transport validation.
        attempt = PreparationPreviewAttempt.capture(attempt.request, context=attempt.context)
        snapshot = Snapshot.parse(value)
        try:
            view = PreparationPlanView.from_dict(snapshot.data, request=attempt.request,
                                                  profile=attempt.context.profile)
        except (ContractError, TypeError, KeyError, ValueError) as exc:
            raise _error("UI_PREPARATION_VIEW_MISMATCH",
                         "Ответ отличается от полного исходного запроса/профиля или содержит чужие результаты.") from exc
        data = view.to_dict()
        if (snapshot.resource_id != "preparation-plan/" + data["plan_sha256"]
                or snapshot.revision != sha256(canonical(data).encode()).hexdigest()
                or snapshot.environment_kind != attempt.context.environment_kind
                or snapshot.state != "READY" or snapshot.blockers != []):
            raise _error("UI_PREPARATION_SNAPSHOT_MISMATCH",
                         "Snapshot resource/revision/environment не соответствует исходному intent.")
        return cls(attempt, snapshot, view)

    def envelope(self):
        s = self.snapshot
        return dict(schema_version="snapshot/1", resource_id=s.resource_id, revision=s.revision,
                    environment_kind=s.environment_kind, state=s.state, data=s.data, blockers=s.blockers)

    @property
    def data(self):
        return self.view.to_dict()

    def domain_rows(self):
        g = self.attempt.request.to_dict()["geometry"]
        core_source = [g["source_z_indices"][i] for i in g["core_context_indices"]]
        return (
            ("observed_source_domain", "Заявленный source-Z", canonical(g["source_z_indices"]),
             "DECLARED; native raw не прочитан"),
            ("analysis_core", "Context indices → source-Z",
             canonical(g["core_context_indices"]) + " → " + canonical(core_source), "DECLARED"),
            ("minimum_halo", "Минимальный core + halo (включает core)",
             canonical(g["minimum_halo_source_z_indices"]), "DECLARED; не только внешний halo"),
            ("preparation_context", "Полный заявленный observed source",
             canonical(g["source_z_indices"]), g["context_policy"]),
            ("model_normalization_domain", "Домен model normalization", "null",
             g["model_normalization_reason"]),
        )

    def stage_rows(self):
        return tuple((r["semantic_target"], r["stage"], r["state"],
                      "null" if r["input_representation"] is None else r["input_representation"],
                      "null", "null", "null", r["reason"])
                     for r in self.data["stage_records"])

    def reference_rows(self):
        req = self.attempt.request.to_dict()
        refs = {r["channel"]: r for r in req["scalar_references"]}
        result = []
        for row in self.data["reference_evaluations"]:
            ref = refs.get(row["semantic_target"])
            result.append((row["semantic_target"], row["state"],
                           "; ".join(row["reasons"]) or "ELIGIBILITY_BY_DECLARATION_ONLY",
                           "null" if ref is None else canonical(ref["values_um"]),
                           canonical(row["absent_values"]),
                           row["verification"], row["scientific_qualification"]))
        return tuple(result)

    def representation_rows(self):
        return tuple((r["id"], r["role"], r["units"], r["state"], "null", r["reason"])
                     for r in self.data["representations"])


class PreparationPlanPreviewReader:
    """One guarded explicit read RPC; optional exact 304, no automatic retry or app cache."""
    def __init__(self, client):
        self.client = client

    def read(self, attempt, *, previous=None):
        if not isinstance(attempt, PreparationPreviewAttempt):
            raise _error("UI_PREPARATION_REQUEST_REQUIRED", "Нужен исходный typed request/2.")
        attempt = PreparationPreviewAttempt.capture(attempt.request, context=attempt.context)
        c = attempt.context
        identity = self.client.workspace_identity(namespace_id=c.profile.project_id,
            source_fingerprint=c.profile.source_fingerprint, environment_kind=c.environment_kind)
        if identity.revision != c.workspace.revision:
            raise _error("UI_PREPARATION_WORKSPACE_MISMATCH",
                         "Workspace сменился; исходный запрос автоматически не перепривязывается.")
        etag = None
        if previous is not None:
            if not isinstance(previous, PreparationPreviewPresentation) or previous.attempt.key != attempt.key:
                raise _error("UI_PREPARATION_PREVIOUS_MISMATCH", "304 context принадлежит другой попытке.")
            previous = PreparationPreviewPresentation.parse(previous.envelope(), attempt=attempt)
            etag = previous.snapshot.revision
        status, value = self.client._request("POST", PATH,
            body=attempt.request.data_json.encode("utf-8"), etag=etag,
            workspace_revision=c.workspace.revision)
        if status == 304:
            if previous is None:
                raise _error("UI_PREPARATION_ORPHAN_304", "304 без полного проверенного исходного snapshot.")
            return previous
        return PreparationPreviewPresentation.parse(value, attempt=attempt)
