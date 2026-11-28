"""Immutable originals for bounded saved REPORT bytes; no raw/array/worker IO."""
from dataclasses import dataclass
from urllib.parse import quote
from compass_czi63x.contracts import identifier,canonical
from compass_czi63x.records import sha
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.report_file_contract import (REPORT_FILES,ReportFileReadRequest,
    ReportFileReadGrant,ReportFileChunkRequest,ReportFileChunkReceipt)
from .foundation_client import ClientError,Snapshot


def error(message):
    return ClientError("UI_INVALID_REPORT_FILE_ORIGINAL",message)


@dataclass(frozen=True)
class ReportFileOriginal:
    namespace_id: str
    source_fingerprint: str
    environment_kind: str
    workspace: WorkspaceIdentityView
    artifact: ArtifactStorageStatus

    @classmethod
    def capture(cls, *, namespace_id, source_fingerprint, environment_kind, workspace, artifact):
        try:
            if (not identifier(namespace_id) or not sha(source_fingerprint)
                    or environment_kind not in {"REAL","SYNTHETIC"}
                    or not isinstance(workspace,WorkspaceIdentityView)
                    or not isinstance(artifact,ArtifactStorageStatus)):
                raise ValueError("independent original objects required")
            workspace=WorkspaceIdentityView.from_dict(workspace.to_dict())
            artifact=ArtifactStorageStatus.from_dict(artifact.to_dict())
            w=workspace.to_dict();a=artifact.to_dict();meta=a["spec"]["metadata"]
            if (w["namespace_id"]!=namespace_id or w["source_fingerprint"]!=source_fingerprint
                    or w["environment_kind"]!=environment_kind or meta["environment_kind"]!=environment_kind
                    or a["state"]!="COMMITTED" or a["reason_code"] is not None
                    or meta["role"]!="REPORT" or meta["format"] not in REPORT_FILES
                    or a["descriptor"] is None or a["descriptor"]["binary_readable"] is not False):
                raise ValueError("unsupported, foreign or non-committed original")
            return cls(namespace_id,source_fingerprint,environment_kind,workspace,artifact)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:
            raise error("Нужны исходные COMMITTED REPORT, workspace и точный namespace/источники.") from exc

    def validated(self):
        return type(self).capture(namespace_id=self.namespace_id,source_fingerprint=self.source_fingerprint,
            environment_kind=self.environment_kind,workspace=self.workspace,artifact=self.artifact)

    @property
    def key(self):
        return (self.namespace_id,self.source_fingerprint,self.environment_kind,
                self.workspace.revision,hash_value(self.artifact.to_dict()))

    @property
    def artifact_id(self):
        return self.artifact.to_dict()["spec"]["metadata"]["id"]


@dataclass(frozen=True)
class ReportFileGrantAttempt:
    original: ReportFileOriginal
    request: ReportFileReadRequest

    @classmethod
    def create(cls,original,*,max_artifact_bytes,max_chunk_bytes):
        try:
            if not isinstance(original,ReportFileOriginal):
                raise ValueError("original not supplied")
            original=original.validated();a=original.artifact.to_dict()
            request=ReportFileReadRequest.from_dict(dict(schema_version="report-file-read-request/1",
                artifact_id=original.artifact_id,namespace_id=original.namespace_id,
                source_fingerprint=original.source_fingerprint,environment_kind=original.environment_kind,
                expected_workspace_revision=original.workspace.revision,
                expected_spec_sha256=hash_value(a["spec"]),expected_manifest_sha256=a["manifest_sha256"],
                expected_content_sha256=a["descriptor"]["artifact"]["content_sha256"],
                max_artifact_bytes=max_artifact_bytes,max_chunk_bytes=max_chunk_bytes))
            if a["spec"]["byte_limit"]>max_artifact_bytes:
                raise ClientError("UI_REPORT_VERIFICATION_BUDGET_TOO_SMALL",
                                  "Явный бюджет меньше заявленного предела ArtifactSpec; запрос не отправлен.")
            return cls(original,request)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:
            raise error("Нужны исходный артефакт и явные допустимые byte budgets.") from exc

    def validated(self):
        try:
            request=ReportFileReadRequest.from_dict(self.request.to_dict())
            r=request.to_dict()
            expected=type(self).create(self.original,max_artifact_bytes=r["max_artifact_bytes"],
                                       max_chunk_bytes=r["max_chunk_bytes"])
            if expected.request.to_dict()!=r:
                raise ValueError("request differs from independent originals")
            return expected
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:
            raise error("Запрос чтения отличается от исходного workspace/spec/manifest/content.") from exc

    @property
    def key(self):
        return self.original.key+(hash_value(self.request.to_dict()),)

    @property
    def path(self):
        return "/v1/artifacts/"+quote(self.original.artifact_id,safe="")+"/report-read-grants"


@dataclass(frozen=True)
class ReportFileGrantPresentation:
    snapshot: Snapshot
    attempt: ReportFileGrantAttempt
    grant: ReportFileReadGrant

    @classmethod
    def parse(cls,snapshot,*,attempt):
        try:
            if not isinstance(attempt,ReportFileGrantAttempt) or not isinstance(snapshot,Snapshot):
                raise ValueError("original request/snapshot not supplied")
            attempt=attempt.validated()
            grant=ReportFileReadGrant.from_dict(snapshot.data).require_original(attempt.request).require_status(
                attempt.original.artifact.to_dict())
            if (snapshot.resource_id!="report-file-grant/"+attempt.original.artifact_id
                    or snapshot.environment_kind!=attempt.original.environment_kind
                    or snapshot.state!="READY" or snapshot.blockers or snapshot.revision!=grant.sha256):
                raise ValueError("grant envelope differs from original")
            return cls(snapshot,attempt,grant)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:
            raise error("Разрешение чтения не связано с исходным запросом и сохранённым артефактом.") from exc

    def validated(self):
        expected = type(self).parse(self.snapshot,attempt=self.attempt)
        if not isinstance(self.grant,ReportFileReadGrant) or self.grant.to_dict()!=expected.grant.to_dict():
            raise error("Typed grant отличается от исходного snapshot.")
        return expected

    @property
    def key(self):
        return self.attempt.key+(self.grant.sha256,)

    @property
    def rows(self):
        d=self.grant.to_dict()
        return (("Файл отчёта",d["file"]["path"]),("Размер файла, байт",str(d["file"]["size_bytes"])),
            ("Предел одного ответа, байт",str(d["request"]["max_chunk_bytes"])),
            ("Полный файл", "Ещё не прочитан этим UI; разрешение не является загрузкой"),
            ("Свежесть исходного CZI","Не перепроверялась"),
            ("Изображения / маски / наука","Доступ к массивам не предоставлен; научный запуск NOT_RUN"))


@dataclass(frozen=True)
class ReportFileChunkAttempt:
    view: ReportFileGrantPresentation
    request: ReportFileChunkRequest

    @classmethod
    def create(cls,view,*,offset,byte_count):
        try:
            if not isinstance(view,ReportFileGrantPresentation):
                raise ValueError("original grant not supplied")
            view=view.validated()
            request=ReportFileChunkRequest.from_dict(dict(schema_version="report-file-chunk-request/1",
                grant=view.grant.to_dict(),offset=offset,byte_count=byte_count))
            return cls(view,request)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:
            raise error("Нужны исходный grant и точный положительный диапазон без сокращения.") from exc

    def validated(self):
        try:
            r=ReportFileChunkRequest.from_dict(self.request.to_dict()).to_dict()
            expected=type(self).create(self.view,offset=r["offset"],byte_count=r["byte_count"])
            if expected.request.to_dict()!=r:
                raise ValueError("foreign original grant")
            return expected
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:
            raise error("Диапазон не связан с исходным разрешением.") from exc

    @property
    def key(self):
        return self.view.key+(hash_value(self.request.to_dict()),)

    @property
    def path(self):
        return "/v1/artifacts/"+quote(self.view.attempt.original.artifact_id,safe="")+"/report-file-bytes"


@dataclass(frozen=True)
class ReportFileSpan:
    attempt: ReportFileChunkAttempt
    receipt: ReportFileChunkReceipt
    data: bytes
    http_status: int

    @classmethod
    def capture(cls,*,attempt,receipt,data,http_status):
        try:
            if not isinstance(attempt,ReportFileChunkAttempt) or not isinstance(receipt,ReportFileChunkReceipt):
                raise ValueError("original chunk/receipt absent")
            attempt=attempt.validated()
            receipt=ReportFileChunkReceipt.from_dict(receipt.to_dict()).require_request(attempt.request).require_bytes(data)
            if type(http_status) is not int or http_status not in {200,304}:
                raise ValueError("unsupported response")
            r=receipt.to_dict()
            if r["offset"]==0 and r["byte_count"]==r["file_size_bytes"] and r["chunk_sha256"]!=r["file_sha256"]:
                raise ValueError("whole report hash differs from original file")
            return cls(attempt,receipt,data,http_status)
        except (ValueError,TypeError,KeyError,AttributeError,RecursionError) as exc:
            raise error("Ответ, диапазон, receipt и фактические bytes не согласованы.") from exc

    def validated(self):
        return type(self).capture(attempt=self.attempt,receipt=self.receipt,data=self.data,http_status=self.http_status)

    @property
    def key(self):
        return self.attempt.key+(self.receipt.sha256,)

    @property
    def text(self):
        try:return self.data.decode("utf-8",errors="strict")
        except UnicodeDecodeError:
            return "Фрагмент не является самостоятельной UTF-8 строкой; это не ошибка целого файла. Точные bytes доступны во вкладке HEX."

    @property
    def whole_file_verified(self):
        r=self.receipt.to_dict()
        return r["offset"]==0 and r["byte_count"]==r["file_size_bytes"] and r["chunk_sha256"]==r["file_sha256"]

    @property
    def rows(self):
        r=self.receipt.to_dict()
        return (("HTTP",str(self.http_status)),("Смещение / получено байт",str(r["offset"])+" / "+str(r["byte_count"])),
            ("Размер целого файла",str(r["file_size_bytes"])),("SHA256 фрагмента",r["chunk_sha256"]),
            ("Полный файл","Bytes целого файла сверены по исходному SHA256" if self.whole_file_verified
             else "Это фрагмент; bytes целого файла не прочитаны"),
            ("Исходные данные / наука","NOT_REVALIDATED / NOT_RUN"))
