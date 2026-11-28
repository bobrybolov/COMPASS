"""Original-input raw subblock page; no physical/scene interpretation."""
from dataclasses import dataclass
from hashlib import sha256
from compass_czi63x.contracts import canonical
from compass_czi63x.metadata_scalar_extraction import P01_BINDINGS
from compass_czi63x.native_subblock_fields_view import NativeSubblockFieldsRequest,NativeSubblockFieldsView
from compass_czi63x.queue_contract import hash_value
from .foundation_client import ClientError,Snapshot
from .native_report_presentation import NativeReportPresentation
from .source_inventory import DictionaryView

@dataclass(frozen=True)
class SubblockRead:
    report:NativeReportPresentation
    dictionary_view:DictionaryView
    request:NativeSubblockFieldsRequest

    @classmethod
    def create(cls,report,dictionary,profile,*,namespace_id,fingerprint,options):
        try:
            if not isinstance(report,NativeReportPresentation):raise ValueError("Original report required")
            for snap,resource in ((dictionary,"metadata-dictionary"),(profile,"source-profile")):
                if (not isinstance(snap,Snapshot) or snap.resource_id!=resource or snap.environment_kind!="DOCUMENT_ONLY"
                    or snap.state!="READY" or snap.blockers):raise ValueError("Original P01 resources required")
            view=DictionaryView.parse(dictionary,profile,expected_fingerprint=fingerprint,expected_project_id=namespace_id)
            d=view.dictionary.to_dict()
            template={k:v for k,v in d.items() if k not in {"source_fingerprint","dictionary_sha256"}}
            binding=P01_BINDINGS.get(d["protocol_revision"])
            if (binding is None or d["source_sha256"]!=binding[0]
                or sha256(canonical(template).encode()).hexdigest()!=binding[1]):raise ValueError("P01 template")
            saved=report.report.to_dict()
            request=NativeSubblockFieldsRequest.from_dict(dict(
                schema_version="native-raw-subblock-fields-request/1",namespace_id=namespace_id,
                source_fingerprint=fingerprint,environment_kind=saved["environment_kind"],
                expected_manifest_sha256=saved["manifest_sha256"],expected_payload_sha256=saved["payload_sha256"],
                expected_dictionary_sha256=d["dictionary_sha256"],**options)).require_report(report.report,dictionary=view.dictionary)
            return cls(report,view,request)
        except (ValueError,TypeError,KeyError,RecursionError) as error:
            raise ClientError("UI_INVALID_SUBBLOCK_CONTEXT","Исходный report/P01/page/лимиты не подтверждены.") from error

@dataclass(frozen=True)
class SubblockPresentation:
    snapshot:Snapshot
    attempt:SubblockRead
    view:NativeSubblockFieldsView

    @classmethod
    def from_snapshot(cls,snapshot,attempt):
        try:
            saved=attempt.report.report.to_dict()
            if (not isinstance(snapshot,Snapshot) or snapshot.resource_id!="native-subblock-fields/"+saved["artifact_id"]
                or snapshot.environment_kind!=saved["environment_kind"] or snapshot.state!="READY" or snapshot.blockers
                or snapshot.revision!=hash_value(snapshot.data)):raise ValueError("Wrong snapshot")
            view=NativeSubblockFieldsView.from_dict(snapshot.data,request=attempt.request,
                report=attempt.report.report,dictionary=attempt.dictionary_view.dictionary)
            return cls(snapshot,attempt,view)
        except (ValueError,TypeError,KeyError,RecursionError) as error:
            raise ClientError("UI_INVALID_SUBBLOCK_RESPONSE","Страница не совпала с исходным report/P01/page/координатами.") from error
