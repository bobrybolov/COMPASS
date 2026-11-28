"""Frozen scalar READ-RPC bindings; presentation only, no raw or geometry access."""
from dataclasses import dataclass
from hashlib import sha256
from compass_czi63x.contracts import canonical
from compass_czi63x.metadata_scalar_extraction import XmlExtractionLimits, P01_BINDINGS
from compass_czi63x.metadata_scalar_view import NativeScalarRequest, NativeScalarView
from compass_czi63x.queue_contract import hash_value
from .foundation_client import ClientError, Snapshot
from .native_report_presentation import NativeReportPresentation
from .source_inventory import DictionaryView


@dataclass(frozen=True)
class ScalarReadAttempt:
    report: NativeReportPresentation
    dictionary_view: DictionaryView
    request: NativeScalarRequest

    @classmethod
    def create(cls, report, dictionary_snapshot, profile_snapshot, *, namespace_id, fingerprint, limits):
        try:
            if not isinstance(report, NativeReportPresentation):
                raise ValueError("Unbound saved report")
            for snapshot, resource in ((dictionary_snapshot, "metadata-dictionary"),
                                       (profile_snapshot, "source-profile")):
                if (not isinstance(snapshot, Snapshot) or snapshot.resource_id != resource
                        or snapshot.state != "READY" or snapshot.blockers
                        or snapshot.environment_kind != "DOCUMENT_ONLY"):
                    raise ValueError("Unbound source/dictionary snapshot")
            dictionary_view = DictionaryView.parse(dictionary_snapshot, profile_snapshot,
                expected_fingerprint=fingerprint, expected_project_id=namespace_id)
            dictionary = dictionary_view.dictionary
            data = dictionary.to_dict()
            template = {k:v for k,v in data.items() if k not in {"dictionary_sha256", "source_fingerprint"}}
            binding = P01_BINDINGS.get(data["protocol_revision"])
            if (binding is None or data["source_sha256"] != binding[0]
                    or sha256(canonical(template).encode()).hexdigest() != binding[1]):
                raise ValueError("Full P01 template mismatch")
            saved = report.report.to_dict()
            request = NativeScalarRequest.from_dict(dict(
                schema_version="native-global-scalar-request/1", namespace_id=namespace_id,
                source_fingerprint=fingerprint, environment_kind=saved["environment_kind"],
                expected_manifest_sha256=saved["manifest_sha256"],
                expected_payload_sha256=saved["payload_sha256"],
                expected_dictionary_sha256=data["dictionary_sha256"],
                limits=XmlExtractionLimits.from_dict(limits).to_dict()))
            request.require_report(report.report, dictionary=dictionary)
            return cls(report, dictionary_view, request)
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise ClientError("UI_INVALID_SCALAR_CONTEXT",
                "Сохранённый отчёт, полный P01 и явные лимиты не связаны.") from error


@dataclass(frozen=True)
class ScalarPresentation:
    snapshot: Snapshot
    attempt: ScalarReadAttempt
    view: NativeScalarView

    @classmethod
    def from_snapshot(cls, snapshot, attempt):
        try:
            saved = attempt.report.report.to_dict()
            if (not isinstance(snapshot, Snapshot)
                    or snapshot.resource_id != "native-global-scalars/" + saved["artifact_id"]
                    or snapshot.environment_kind != saved["environment_kind"]
                    or snapshot.state != "READY" or snapshot.blockers
                    or snapshot.revision != hash_value(snapshot.data)):
                raise ValueError("Scalar snapshot context/hash mismatch")
            view = NativeScalarView.from_dict(snapshot.data, request=attempt.request,
                report=attempt.report.report, dictionary=attempt.dictionary_view.dictionary)
            return cls(snapshot, attempt, view)
        except (ValueError, TypeError, KeyError, RecursionError) as error:
            raise ClientError("UI_INVALID_SCALAR_RESPONSE",
                "Ответ полей не совпадает с исходным отчётом, P01, lineage или лимитами.") from error

    def coverage_rows(self):
        return tuple((row["field_key"], row["state"], str(len(row["observation_ids"])),
                      row["reason_code"] or "NOT_PROVIDED")
                     for row in self.view.to_dict()["coverage"])

    def observations_for(self, field_key):
        return tuple(row for row in self.view.to_dict()["observations"] if row["field_key"] == field_key)
