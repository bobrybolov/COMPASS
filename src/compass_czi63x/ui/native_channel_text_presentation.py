"""P01.1 saved channel text; explicit bounded READ-RPC, never native IO or mapping."""
from dataclasses import dataclass
import json
from pathlib import Path
from urllib.parse import quote

from compass_czi63x.contracts import canonical
from compass_czi63x.metadata_channel_text_view import NativeChannelTextRequest, NativeChannelTextView
from compass_czi63x.queue_contract import hash_value
from compass_czi63x.sources import SourceProfile, load_profile
from .foundation_client import ClientError, Snapshot
from .native_report_presentation import NativeReportPresentation
from .source_inventory import DictionaryView


def invalid(message):
    return ClientError("UI_INVALID_CHANNEL_TEXT_CONTEXT", message)


def endpoint_key(client):
    return tuple(sorted(client.connection_endpoint().items()))


@dataclass(frozen=True)
class ChannelTextAttempt:
    report: NativeReportPresentation
    dictionary: DictionaryView
    request: NativeChannelTextRequest

    @classmethod
    def create(cls, report, dictionary, profile_snapshot, *, profile, limits, max_channels):
        try:
            if not isinstance(report, NativeReportPresentation) or not isinstance(profile, SourceProfile):
                raise ValueError("Independent pinned profile and original report required")
            if (not isinstance(profile_snapshot, Snapshot) or profile_snapshot.resource_id != "source-profile"
                    or profile_snapshot.environment_kind != "DOCUMENT_ONLY" or profile_snapshot.state != "READY"
                    or profile_snapshot.blockers or profile_snapshot.revision != profile.profile_sha256
                    or profile_snapshot.data != profile.to_dict()):
                raise ValueError("Full accepted local profile differs from server")
            if (not isinstance(dictionary, Snapshot) or dictionary.state != "READY" or dictionary.blockers):
                raise ValueError("Dictionary unavailable")
            definitions = DictionaryView.parse(dictionary, profile_snapshot,
                expected_fingerprint=profile.source_fingerprint, expected_project_id=profile.project_id)
            saved = report.report.to_dict()
            request = NativeChannelTextRequest.from_dict(dict(
                schema_version="native-channel-xml-text-request/1",
                namespace_id=profile.project_id, source_fingerprint=profile.source_fingerprint,
                environment_kind=saved["environment_kind"],
                expected_manifest_sha256=saved["manifest_sha256"],
                expected_payload_sha256=saved["payload_sha256"],
                expected_dictionary_sha256=definitions.dictionary.to_dict()["dictionary_sha256"],
                limits=limits, max_channels=max_channels)).require_report(report.report,
                    dictionary=definitions.dictionary)
            return cls(report, definitions, request)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise invalid("Отчёт, полный профиль P01.1, словарь и явные пределы не совпали.") from error

    @property
    def key(self):
        return hash_value(dict(report=self.report.report.to_dict(), request=self.request.to_dict(),
                               dictionary=self.dictionary.dictionary.to_dict()))


@dataclass(frozen=True)
class ChannelTextPresentation:
    snapshot: Snapshot
    attempt: ChannelTextAttempt
    view: NativeChannelTextView

    @classmethod
    def from_snapshot(cls, snapshot, attempt):
        try:
            if not isinstance(attempt, ChannelTextAttempt):
                raise ValueError("Original attempt required")
            saved = attempt.report.report.to_dict()
            if (not isinstance(snapshot, Snapshot)
                    or snapshot.resource_id != "metadata-channel-text/" + saved["artifact_id"]
                    or snapshot.environment_kind != saved["environment_kind"]
                    or snapshot.state != "READY" or snapshot.blockers
                    or snapshot.revision != hash_value(snapshot.data)):
                raise ValueError("Unbound snapshot/digest")
            view = NativeChannelTextView.from_dict(snapshot.data, request=attempt.request,
                report=attempt.report.report, dictionary=attempt.dictionary.dictionary)
            return cls(snapshot, attempt, view)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise ClientError("UI_INVALID_CHANNEL_TEXT_RESPONSE",
                "Ответ не совпал с исходным отчётом, семью текстовыми полями P01.1 и пределами.") from error

    @staticmethod
    def status_text(value):
        return {"PRESENT": "Текст записан", "PRESENT_EMPTY": "Записан пустой текст",
                "ABSENT": "Поле отсутствует", "UNREADABLE": "Не удалось прочитать",
                "VALID_EMPTY_RECORDED_COLLECTION": "Записанная коллекция пуста",
                "NOT_ESTABLISHED": "Не установлено"}.get(value, "Неизвестное состояние") + " [" + str(value) + "]"

    @staticmethod
    def record_cells(row):
        name = next(field for field in row["fields"] if field["field_key"] == "channel_Name")
        return (row["xml_element_ordinal"], json.dumps(row["recorded_xml_id"], ensure_ascii=True),
                json.dumps(name["raw_value"], ensure_ascii=True), name["status"],
                "Да" if row["duplicate_recorded_xml_id"] else "Нет", "Не установлен [NOT_RESOLVED]")

    def summary_rows(self):
        data = self.view.to_dict()
        return (
            ("Среда / область чтения", data["environment_kind"] + " / " + data["read_scope"]),
            ("XML-коллекция / причина", self.status_text(data["collection_state"]) + " / " + str(data["collection_reason_code"])),
            ("XML элементов — не native C", str(data["xml_channel_element_count"]) if data["xml_channel_element_count"] is not None else "Не установлено [null]"),
            ("Покрытие этого извлечения", "7 текстовых определений из 76; остальные 69 вне области этого extractor"),
            ("Native C / биологический маркер", data["native_channel_mapping"] + " / " + data["biological_role_mapping"]),
            ("Текущие байты CZI", data["current_source_freshness"]),
            ("Обработка / наука", data["processing_history"] + " / " + data["scientific_execution"]),
            ("Представление текста", data["raw_value_representation"]),
            ("SHA256 payload / manifest", data["input_payload_sha256"] + " / " + data["input_manifest_sha256"]),
            ("SHA256 словаря", data["dictionary_sha256"]),
            ("Явные пределы", canonical(data["limits"])),
        )


@dataclass(frozen=True)
class ChannelTextReadResult:
    presentation: ChannelTextPresentation
    workspace_revision: str
    endpoint: tuple
    cache_generation: int


@dataclass(frozen=True)
class ChannelTextReader:
    client: object
    profile_root: Path

    def read(self, report, *, namespace_id, fingerprint, limits, max_channels, previous=None):
        if not isinstance(report, NativeReportPresentation):
            raise invalid("Исходный сохранённый отчёт не предоставлен.")
        generation = self.client.snapshot_cache_info()["generation"]
        endpoint = endpoint_key(self.client)
        saved = report.report.to_dict()
        identity = dict(namespace_id=namespace_id, source_fingerprint=fingerprint,
                        environment_kind=saved["environment_kind"])
        before = self.client.workspace_identity(**identity)
        profile = load_profile(Path(self.profile_root), expected_fingerprint=fingerprint)
        if profile.project_id != namespace_id:
            raise invalid("Локальный проект не совпал с выбранным приложением.")
        profile_snapshot = self.client.snapshot("/v1/profiles/source", force=True)
        dictionary = self.client.snapshot("/v1/profiles/metadata-dictionary", force=True)
        attempt = ChannelTextAttempt.create(report, dictionary, profile_snapshot, profile=profile,
                                           limits=limits, max_channels=max_channels)
        if previous is not None:
            if (not isinstance(previous, ChannelTextReadResult)
                    or previous.endpoint != endpoint or previous.cache_generation != generation
                    or previous.workspace_revision != before.revision
                    or previous.presentation.attempt.key != attempt.key):
                raise invalid("Прежний ответ относится к другому исходному запросу или контексту.")
            ChannelTextPresentation.from_snapshot(previous.presentation.snapshot, attempt)
        if endpoint_key(self.client) != endpoint or self.client.snapshot_cache_info()["generation"] != generation:
            raise invalid("Адрес API или кэш изменился до отправки запроса.")
        status, body = self.client._request("POST",
            "/v1/artifacts/" + quote(saved["artifact_id"], safe="") + "/metadata-channel-text",
            body=attempt.request.data_json.encode(),
            etag=None if previous is None else previous.presentation.snapshot.revision,
            workspace_revision=before.revision, require_snapshot_etag=True)
        if status == 304:
            if previous is None or body is not None:
                raise invalid("304 без точного прежнего ответа.")
            snapshot = previous.presentation.snapshot
        elif status == 200 and body is not None:
            snapshot = Snapshot.parse(body)
        else:
            raise invalid("Неподдерживаемый исход чтения XML-текста.")
        view = ChannelTextPresentation.from_snapshot(snapshot, attempt)
        after_profile = self.client.snapshot("/v1/profiles/source", force=True)
        after_dictionary = self.client.snapshot("/v1/profiles/metadata-dictionary", force=True)
        after = self.client.workspace_identity(**identity)
        if (after.revision != before.revision or after_profile != profile_snapshot
                or after_dictionary != dictionary or endpoint_key(self.client) != endpoint
                or self.client.snapshot_cache_info()["generation"] != generation):
            raise invalid("Контекст изменился во время чтения; ответ не принят.")
        return ChannelTextReadResult(view, before.revision, endpoint, generation)
