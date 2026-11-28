"""Bounded binary report RPC; no JSON coercion of bytes, fallback, cache or auto POST."""
from dataclasses import dataclass
from http.client import HTTPConnection,HTTPException
from compass_czi63x.contracts import canonical
from compass_czi63x.sources import parse_json
from compass_czi63x.workspace_identity import HEADER as WORKSPACE_HEADER
from compass_czi63x.report_file_contract import ReportFileChunkReceipt
from .foundation_client import ClientError,Snapshot
from .report_file_presentation import (ReportFileGrantAttempt,ReportFileGrantPresentation,
    ReportFileChunkAttempt,ReportFileSpan)

ERROR_LIMIT=2*1024*1024
RECEIPT_HEADER_LIMIT=8192


def invalid(message):
    return ClientError("UI_INVALID_REPORT_FILE_RESPONSE",message)


def one(response,name):
    values=response.headers.get_all(name) or []
    if len(values)!=1:
        raise invalid("Нужен один точный "+name+" заголовок.")
    return values[0]


@dataclass(frozen=True)
class ReportFileReader:
    client: object

    def _workspace(self,original,generation):
        current=self.client.workspace_identity(namespace_id=original.namespace_id,
            source_fingerprint=original.source_fingerprint,environment_kind=original.environment_kind)
        if current.revision!=original.workspace.revision:
            raise ClientError("UI_REPORT_FILE_WORKSPACE_CHANGED","Рабочее пространство изменилось; исходный запрос отозван.")
        if self.client.snapshot_cache_info()["generation"]!=generation:
            raise ClientError("UI_CACHE_INVALIDATED","Контекст чтения отчёта сброшен.")

    def grant(self,attempt):
        if not isinstance(attempt,ReportFileGrantAttempt):
            raise invalid("Исходный запрос report grant не предоставлен.")
        attempt=attempt.validated();generation=self.client.snapshot_cache_info()["generation"]
        self._workspace(attempt.original,generation)
        _,value=self.client._request("POST",attempt.path,body=canonical(attempt.request.to_dict()).encode(),
                                    workspace_revision=attempt.original.workspace.revision)
        view=ReportFileGrantPresentation.parse(Snapshot.parse(value),attempt=attempt)
        self._workspace(attempt.original,generation)
        return view

    def chunk(self,attempt,*,previous=None):
        if not isinstance(attempt,ReportFileChunkAttempt):
            raise invalid("Исходный grant/range не предоставлен.")
        attempt=attempt.validated()
        if previous is not None:
            if not isinstance(previous,ReportFileSpan):
                raise invalid("Предыдущий фрагмент не подтверждён.")
            previous=previous.validated()
            if previous.attempt.key!=attempt.key or previous.attempt.request.to_dict()!=attempt.request.to_dict():
                raise ClientError("UI_REPORT_FILE_PREVIOUS_MISMATCH",
                                  "Прежний фрагмент относится к другому original grant/range.")
        generation=self.client.snapshot_cache_info()["generation"]
        original=attempt.view.attempt.original
        self._workspace(original,generation)
        result=self._binary(attempt,previous)
        self._workspace(original,generation)
        return result

    def _binary(self,attempt,previous):
        # Fixed same-origin route and original workspace; no generic URL or redirect follows.
        request=attempt.request.to_dict()
        endpoint=self.client.connection_endpoint()
        connection=HTTPConnection(endpoint["host"],endpoint["port"],timeout=self.client._timeout)
        headers={"Authorization":"Bearer "+self.client._token,"Content-Type":"application/json",
                 WORKSPACE_HEADER:attempt.view.attempt.original.workspace.revision}
        if previous is not None:headers["If-None-Match"]='"'+previous.receipt.sha256+'"'
        try:
            connection.request("POST",attempt.path,body=canonical(request).encode(),headers=headers)
            response=connection.getresponse()
            content_type=one(response,"Content-Type").split(";",1)[0].strip().lower()
            schema=one(response,"X-Compass-Schema")
            length_text=one(response,"Content-Length")
            if (not length_text.isascii() or not length_text.isdecimal() or len(length_text)>10
                    or response.headers.get_all("Transfer-Encoding")):
                raise invalid("Нужен точный ограниченный Content-Length без Transfer-Encoding.")
            length=int(length_text)
            if response.status>=400:
                if content_type!="application/json" or schema!="compass.api/1":
                    raise invalid("Ошибка API не содержит ожидаемый JSON error envelope.")
                if length>ERROR_LIMIT:
                    raise ClientError("UI_RESPONSE_TOO_LARGE","Error envelope превышает предел.")
                raw=response.read(ERROR_LIMIT+1)
                if len(raw)!=length:
                    raise invalid("Error envelope неполон или превышает объявленный размер.")
                try:value=parse_json(raw,"report file error")
                except ValueError as exc:raise invalid("Некорректный error JSON.") from exc
                raise ClientError.from_envelope(value,status=response.status)
            if response.status not in {200,304}:
                raise ClientError("UI_UNSUPPORTED_HTTP_STATUS","Неподдерживаемый статус чтения отчёта.",
                                  status=response.status)
            if content_type!="application/octet-stream" or schema!="report-file-bytes/1":
                raise invalid("Нужны точные report-file-bytes/1 и application/octet-stream.")
            raw_receipt=one(response,"X-Compass-Chunk-Receipt")
            if len(raw_receipt.encode())>RECEIPT_HEADER_LIMIT:
                raise invalid("Заголовок receipt превышает предел.")
            try:
                value=parse_json(raw_receipt.encode(),"report chunk receipt header")
                if canonical(value)!=raw_receipt:raise ValueError("non-canonical receipt")
                receipt=ReportFileChunkReceipt.from_dict(value).require_request(attempt.request)
            except (ValueError,TypeError,KeyError,RecursionError) as exc:
                raise invalid("Receipt не связан с исходным grant/range.") from exc
            if one(response,"ETag")!='"'+receipt.sha256+'"':
                raise invalid("ETag отличается от digest полного chunk receipt.")
            if response.status==304:
                if previous is None or length!=0 or receipt.to_dict()!=previous.receipt.to_dict():
                    raise invalid("304 не подтверждён точным прежним grant/range/receipt.")
                if response.read(1):
                    raise invalid("304 содержит неожиданные bytes.")
                data=previous.data
            else:
                if length!=request["byte_count"] or length>request["grant"]["request"]["max_chunk_bytes"]:
                    raise invalid("Размер ответа отличается от точного запроса; сокращение запрещено.")
                data=response.read(length+1)
                if len(data)!=length:
                    raise invalid("Фрагмент ответа неполон или превышает точный диапазон.")
            return ReportFileSpan.capture(attempt=attempt,receipt=receipt,data=data,http_status=response.status)
        except (OSError,HTTPException) as exc:
            raise ClientError("UI_CONNECTION_ERROR","Связь при чтении байтов отчёта прервана; автоматического повтора нет.") from exc
        finally:
            connection.close()
