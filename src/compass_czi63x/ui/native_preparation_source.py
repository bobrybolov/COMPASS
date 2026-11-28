"""Explicit S02 declared plan to S15 context; reads metadata only, never CZI or jobs."""
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from compass_czi63x.source_byte_binding import DeclaredBytePlan, make_byte_plan
from compass_czi63x.sources import load_profile
from .foundation_client import ClientError, Snapshot
from .native_plane_report_presentation import NativePlaneReportContext
from .source_inventory import SourceInventoryView, project_scope


def invalid(message):
    return ClientError("UI_NATIVE_PREPARATION_SOURCE_INVALID", message)


@dataclass(frozen=True)
class NativePreparationSourceRequest:
    source_plan: DeclaredBytePlan

    @classmethod
    def capture(cls, plan):
        if not isinstance(plan, DeclaredBytePlan):
            raise invalid("Нужен явно выбранный и проверенный локальный план файла.")
        try:
            return cls(DeclaredBytePlan.from_dict(plan.to_dict()))
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise invalid("Исходный план файла повреждён; подстановка параметров закрыта.") from error

    def validated(self):
        return type(self).capture(self.source_plan)

    @property
    def key(self):
        return self.source_plan.plan_sha256

    @property
    def identity(self):
        data = self.source_plan.to_dict()
        return dict(namespace_id=data["namespace_id"], source_fingerprint=data["source_fingerprint"],
                    environment_kind=data["source_record"]["environment_kind"])


@dataclass(frozen=True)
class NativePreparationSourceCapture:
    request: NativePreparationSourceRequest
    context: NativePlaneReportContext
    projects: Snapshot
    inventory: Snapshot

    @classmethod
    def capture(cls, *, request, context, projects, inventory):
        try:
            if (not isinstance(request, NativePreparationSourceRequest)
                    or not isinstance(context, NativePlaneReportContext)
                    or not isinstance(projects, Snapshot) or not isinstance(inventory, Snapshot)):
                raise ValueError("independent source context and snapshots required")
            request = request.validated()
            context = NativePlaneReportContext.capture(profile=context.profile,
                biological_project_id=context.biological_project_id, source=context.source,
                environment_kind=context.environment_kind, workspace=context.workspace)
            source = request.source_plan.to_dict()
            records = project_scope(projects)
            if (context.profile.project_id != source["namespace_id"]
                    or context.profile.source_fingerprint != source["source_fingerprint"]
                    or context.biological_project_id != source["project_id"]
                    or context.source.to_dict() != source["source_record"]
                    or projects.environment_kind != context.environment_kind
                    or context.environment_kind != source["source_record"]["environment_kind"]
                    or projects.revision != source["registry_revision"]
                    or source["project_id"] not in {record["id"] for record in records}):
                raise ValueError("project/profile/source/environment/revision differs")
            current = SourceInventoryView.parse(inventory, project_id=source["project_id"],
                                               environment_kind=context.environment_kind)
            rebuilt = make_byte_plan(current.snapshot.data,
                source_revision_id=source["source_record"]["id"],
                namespace_id=source["namespace_id"], source_fingerprint=source["source_fingerprint"],
                registry_revision=current.snapshot.revision, root=source["root"],
                chunk_bytes=source["chunk_bytes"], max_file_bytes=source["max_file_bytes"])
            if rebuilt.to_dict() != source:
                raise ValueError("current inventory differs from explicitly selected plan")
            return cls(request, context, projects, inventory)
        except ClientError:
            raise
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise invalid("Редакция проекта или декларации изменилась. Вернитесь к явному выбору файла.") from error

    def validated(self):
        return type(self).capture(request=self.request, context=self.context,
                                 projects=self.projects, inventory=self.inventory)


@dataclass(frozen=True)
class NativePreparationSourceReader:
    client: object
    profile_root: Path

    def read(self, request):
        if not isinstance(request, NativePreparationSourceRequest):
            raise invalid("Исходный план не предоставлен.")
        request = request.validated()
        source = request.source_plan.to_dict()
        generation = self.client.snapshot_cache_info()["generation"]
        endpoint = tuple(sorted(self.client.connection_endpoint().items()))

        def check():
            if tuple(sorted(self.client.connection_endpoint().items())) != endpoint:
                raise ClientError("UI_NATIVE_PREPARATION_ENDPOINT_CHANGED",
                    "Адрес сервера изменился; прежняя привязка файла не принята.", status=409)
            if self.client.snapshot_cache_info()["generation"] != generation:
                raise ClientError("UI_CACHE_INVALIDATED",
                    "Контекст чтения сброшен; прежний ответ не принят.")

        def read(function):
            check()
            try:
                return function()
            finally:
                check()

        workspace = read(lambda:self.client.workspace_identity(**request.identity))
        profile = load_profile(Path(self.profile_root),
                               expected_fingerprint=source["source_fingerprint"])
        snapshot = read(lambda:self.client.snapshot("/v1/profiles/source", force=True))
        if (profile.project_id != source["namespace_id"]
                or snapshot.resource_id != "source-profile"
                or snapshot.environment_kind != "DOCUMENT_ONLY" or snapshot.state != "READY"
                or snapshot.blockers or snapshot.revision != profile.profile_sha256
                or snapshot.data != profile.to_dict()):
            raise invalid("HTTP-профиль отличается от явно принятой локальной редакции.")
        projects = read(lambda:self.client.snapshot("/v1/projects", force=True))
        inventory = read(lambda:self.client.snapshot("/v1/projects/" + quote(source["project_id"], safe="")
                                         + "/sources", force=True))
        current = SourceInventoryView.parse(inventory, project_id=source["project_id"],
                                           environment_kind=request.identity["environment_kind"])
        records = [record for record in current.sources
                   if record.to_dict()["id"] == source["source_record"]["id"]]
        if len(records) != 1:
            raise invalid("Выбранная декларация отсутствует в текущем реестре.")
        context = NativePlaneReportContext.capture(profile=profile,
            biological_project_id=source["project_id"], source=records[0],
            environment_kind=request.identity["environment_kind"], workspace=workspace)
        result = NativePreparationSourceCapture.capture(
            request=request, context=context, projects=projects, inventory=inventory)
        after = read(lambda:self.client.workspace_identity(**request.identity))
        if after.revision != workspace.revision:
            raise ClientError("UI_NATIVE_PREPARATION_WORKSPACE_CHANGED",
                              "Хранилище изменилось во время чтения привязки; повтор выбирается отдельно.")
        check()
        return result
