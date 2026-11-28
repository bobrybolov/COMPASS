"""S02 selected FILES observations; no path editor, source IO, copy or retry."""
from dataclasses import dataclass
from urllib.parse import quote

from compass_czi63x.contracts import canonical, identifier
from compass_czi63x.input_copy_contract import InputCacheCopyPlan
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.selected_input_observation import (
    SelectedInputObservation, SelectedInputObservationConfiguration,
    SelectedInputObservationRequest, capability,
)
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import ClientError, Snapshot
from .import_selection_presentation import SavedSelections
from .input_copy_presentation import InputCopySelection, _registry


@dataclass(frozen=True)
class SelectedInputBinding:
    saved: SavedSelections
    selection_id: str
    namespace_id: str
    source_fingerprint: str
    project_id: str
    environment_kind: str

    @classmethod
    def capture(cls, saved, selection_id, *, namespace_id, source_fingerprint, project_id):
        try:
            checked = SavedSelections.parse(saved.snapshot, project_id=project_id,
                namespace_id=namespace_id, fingerprint=source_fingerprint,
                environment=saved.snapshot.environment_kind)
            data = checked.data.to_dict()
            item = next((row for row in data["items"]
                         if row["intent"]["id"] == selection_id), None)
            if (item is None or item["source_binding"] != "CURRENT"
                    or item["intent"]["selection"]["mode"] != "FILES"):
                raise ValueError("exact current saved FILES selection required")
            return cls(checked, selection_id, namespace_id, source_fingerprint,
                       project_id, checked.snapshot.environment_kind)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise ClientError("UI_SELECTED_INPUT_BINDING",
                "Выберите текущий сохранённый набор отдельных файлов.") from error

    def validated(self):
        return type(self).capture(self.saved, self.selection_id,
            namespace_id=self.namespace_id, source_fingerprint=self.source_fingerprint,
            project_id=self.project_id)

    @property
    def identity(self):
        return dict(namespace_id=self.namespace_id, source_fingerprint=self.source_fingerprint,
                    environment_kind=self.environment_kind)

    @property
    def intent(self):
        return next(row["intent"] for row in self.saved.data.to_dict()["items"]
                    if row["intent"]["id"] == self.selection_id)

    @property
    def key(self):
        return (self.project_id, self.environment_kind, self.namespace_id,
                self.source_fingerprint, self.saved.snapshot.revision,
                self.selection_id, hash_value(self.intent))

    @property
    def path(self):
        return "/v1/projects/" + quote(self.project_id, safe="") + "/selected-input-observations"


@dataclass(frozen=True)
class SelectedInputStatusView:
    snapshot: Snapshot
    configuration: SelectedInputObservationConfiguration | None

    @classmethod
    def parse(cls, snapshot, **identity):
        try:
            if (not isinstance(snapshot, Snapshot)
                    or snapshot.resource_id != "selected-input-observation-status"
                    or snapshot.state != "READY" or snapshot.blockers
                    or snapshot.environment_kind != identity["environment_kind"]
                    or snapshot.revision != hash_value(snapshot.data)):
                raise ValueError("status snapshot context/hash mismatch")
            data = snapshot.data
            if data["configuration_state"] not in {"AVAILABLE", "NOT_CONFIGURED", "BLOCKED"}:
                raise ValueError("unsupported configuration state")
            reason = data["reason_code"]
            if not identifier(reason):
                raise ValueError("explicit reason required")
            config = (None if data["configuration"] is None else
                      SelectedInputObservationConfiguration.from_dict(data["configuration"]))
            if config is not None and any(config.to_dict()[k] != v for k, v in identity.items()):
                raise ValueError("foreign configured namespace/source/environment")
            expected = capability(config, **identity,
                error=reason if data["configuration_state"] == "BLOCKED" else None)
            if data != expected:
                raise ValueError("status flags/configuration differ or grant execution")
            return cls(snapshot, config)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise ClientError("UI_INVALID_SELECTED_INPUT_STATUS",
                "Настройка получения сведений не соответствует текущему хранилищу и редакции.") from error

    @property
    def state(self):
        return self.snapshot.data["configuration_state"]


@dataclass(frozen=True)
class SelectedInputAttempt:
    binding: SelectedInputBinding
    workspace: WorkspaceIdentityView
    registry: Snapshot
    status: SelectedInputStatusView
    request: SelectedInputObservationRequest
    endpoint: tuple
    cache_generation: int


@dataclass(frozen=True)
class SelectedInputObservationView:
    attempt: SelectedInputAttempt
    snapshot: Snapshot
    observation: SelectedInputObservation

    @classmethod
    def parse(cls, snapshot, *, attempt):
        try:
            if (not isinstance(attempt, SelectedInputAttempt)
                    or not isinstance(snapshot, Snapshot)
                    or snapshot.resource_id != "selected-input-observation/" +
                        attempt.request.to_dict()["request_id"]
                    or snapshot.state != "READY" or snapshot.blockers
                    or snapshot.environment_kind != attempt.binding.environment_kind):
                raise ValueError("observation snapshot/original mismatch")
            result = SelectedInputObservation.from_dict(snapshot.data)
            data = result.to_dict()
            binding = attempt.binding.validated()
            if (snapshot.revision != result.sha256
                    or data["request"] != attempt.request.to_dict()
                    or data["request_sha256"] != attempt.request.sha256
                    or data["project_id"] != binding.project_id
                    or any(data[k] != v for k, v in binding.identity.items())
                    or attempt.status.configuration is None
                    or data["configuration"] != attempt.status.configuration.to_dict()
                    or data["configuration_revision"] != attempt.status.configuration.sha256
                    or data["selection_sha256"] != hash_value(binding.intent)
                    or [row["literal_path"] for row in data["rows"]] !=
                        binding.intent["selection"]["paths"]):
                raise ValueError("returned request/selection/configuration differs")
            return cls(attempt, snapshot, result)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise ClientError("UI_INVALID_SELECTED_INPUT_OBSERVATION",
                "Ответ не связан с исходным выбором, запросом и наблюдавшейся настройкой.") from error

    @property
    def plans(self):
        return tuple(InputCacheCopyPlan.from_dict(p)
                     for p in self.observation.to_dict()["copy_plans"])

    def copy_selection(self):
        binding = self.attempt.binding
        return InputCopySelection.capture(**binding.identity, project_id=binding.project_id,
            workspace=self.attempt.workspace, registry=self.attempt.registry, plans=self.plans)


@dataclass(frozen=True)
class SelectedInputOutcome:
    binding: SelectedInputBinding
    status: SelectedInputStatusView | None = None
    attempt: SelectedInputAttempt | None = None
    view: SelectedInputObservationView | None = None
    error: Exception | None = None
    post_started: bool = False


def _local_guard(client, binding, generation, endpoint, guard):
    if guard is not None and not guard():
        raise ClientError("UI_SELECTED_INPUT_CONTEXT_REVOKED",
                          "Контекст выбранного набора отозван; нового обращения к исходникам нет.")
    if (client.snapshot_cache_info()["generation"] != generation
            or tuple(sorted(client.connection_endpoint().items())) != endpoint):
        raise ClientError("UI_SELECTED_INPUT_RECIPIENT_CHANGED",
                          "Соединение или контекст изменились; исходный запрос не переназначен.")


def _current_selection(client, binding):
    snapshot = client.snapshot("/v1/projects/" + quote(binding.project_id, safe="") +
                               "/import-selections", force=True)
    current = SelectedInputBinding.capture(SavedSelections.parse(snapshot,
        project_id=binding.project_id, namespace_id=binding.namespace_id,
        fingerprint=binding.source_fingerprint, environment=binding.environment_kind),
        binding.selection_id, namespace_id=binding.namespace_id,
        source_fingerprint=binding.source_fingerprint, project_id=binding.project_id)
    if current.key != binding.key or current.saved.snapshot.data != binding.saved.snapshot.data:
        raise ClientError("UI_SELECTED_INPUT_SELECTION_CHANGED",
                          "Сохранённый выбор изменился; обновите его историю.")
    return current


def read_selected_input_status(client, binding, *, guard=None):
    binding = binding.validated()
    generation = client.snapshot_cache_info()["generation"]
    endpoint = tuple(sorted(client.connection_endpoint().items()))
    _local_guard(client, binding, generation, endpoint, guard)
    before = client.workspace_identity(**binding.identity)
    status = SelectedInputStatusView.parse(client.snapshot(
        "/v1/platform/selected-input-observation", force=True), **binding.identity)
    _local_guard(client, binding, generation, endpoint, guard)
    if client.workspace_identity(**binding.identity).revision != before.revision:
        raise ClientError("UI_SELECTED_INPUT_WORKSPACE_CHANGED", "Хранилище изменилось во время чтения настройки.")
    _local_guard(client, binding, generation, endpoint, guard)
    return status


def observe_selected_input(client, binding, request_id, *, guard=None):
    """One explicit STAT request; preserve its original on failure, never replay."""
    status = attempt = None
    post_started = False
    try:
        binding = binding.validated()
        generation = client.snapshot_cache_info()["generation"]
        endpoint = tuple(sorted(client.connection_endpoint().items()))
        _local_guard(client, binding, generation, endpoint, guard)
        workspace = client.workspace_identity(**binding.identity)
        _local_guard(client, binding, generation, endpoint, guard)
        registry = client.snapshot("/v1/registry", force=True)
        _registry(registry, revision=binding.saved.data.to_dict()["registry_revision"],
                  project_id=binding.project_id, environment_kind=binding.environment_kind)
        _local_guard(client, binding, generation, endpoint, guard)
        _current_selection(client, binding)
        _local_guard(client, binding, generation, endpoint, guard)
        status = SelectedInputStatusView.parse(client.snapshot(
            "/v1/platform/selected-input-observation", force=True), **binding.identity)
        if status.state != "AVAILABLE":
            return SelectedInputOutcome(binding, status=status)
        request = SelectedInputObservationRequest.from_dict(dict(
            schema_version="selected-input-observation-request/1", request_id=request_id,
            workspace_revision=workspace.revision, expected_registry_revision=registry.revision,
            expected_selection_revision=binding.saved.snapshot.revision,
            selection_id=binding.selection_id))
        attempt = SelectedInputAttempt(binding, workspace, registry, status, request, endpoint, generation)
        _local_guard(client, binding, generation, endpoint, guard)
        post_started = True
        code, value = client._request("POST", binding.path,
            body=canonical(request.to_dict()).encode(),
            workspace_revision=workspace.revision)
        if code != 200:
            raise ClientError("UI_SELECTED_INPUT_HTTP_STATUS",
                              "Для этого запроса нужен полный новый ответ; 304 не используется.")
        view = SelectedInputObservationView.parse(Snapshot.parse(value), attempt=attempt)
        _local_guard(client, binding, generation, endpoint, guard)
        if client.workspace_identity(**binding.identity).revision != workspace.revision:
            raise ClientError("UI_SELECTED_INPUT_WORKSPACE_CHANGED",
                              "Хранилище изменилось; планы не переданы.")
        _local_guard(client, binding, generation, endpoint, guard)
        _registry(client.snapshot("/v1/registry", force=True), revision=registry.revision,
                  project_id=binding.project_id, environment_kind=binding.environment_kind)
        _local_guard(client, binding, generation, endpoint, guard)
        _current_selection(client, binding)
        _local_guard(client, binding, generation, endpoint, guard)
        return SelectedInputOutcome(binding, status, attempt, view, post_started=True)
    except Exception as error:
        return SelectedInputOutcome(binding, status, attempt, error=error, post_started=post_started)
