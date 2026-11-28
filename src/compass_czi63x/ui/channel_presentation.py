"""Raw XML channel view, never a binary C/target/unit-normalized observation."""
from dataclasses import dataclass
from hashlib import sha256
import json
from compass_czi63x.contracts import canonical
from compass_czi63x.metadata_scalar_extraction import P01_BINDINGS
from compass_czi63x.native_channel_xml_view import NativeChannelXmlRequest,NativeChannelXmlView
from compass_czi63x.queue_contract import hash_value
from .foundation_client import ClientError,Snapshot
from .native_report_presentation import NativeReportPresentation
from .source_inventory import DictionaryView


@dataclass(frozen=True)
class ChannelReadAttempt:
    report:NativeReportPresentation
    dictionary_view:DictionaryView
    request:NativeChannelXmlRequest

    @classmethod
    def create(cls,report,dictionary_snapshot,profile_snapshot,*,namespace_id,fingerprint,limits):
        try:
            if not isinstance(report,NativeReportPresentation):raise ValueError("No original saved report")
            for snap,resource in ((dictionary_snapshot,"metadata-dictionary"),(profile_snapshot,"source-profile")):
                if (not isinstance(snap,Snapshot) or snap.resource_id!=resource or snap.environment_kind!="DOCUMENT_ONLY"
                    or snap.state!="READY" or snap.blockers):raise ValueError("Unconfirmed P01 resource")
            view=DictionaryView.parse(dictionary_snapshot,profile_snapshot,
                expected_fingerprint=fingerprint,expected_project_id=namespace_id)
            dictionary=view.dictionary.to_dict()
            template={k:v for k,v in dictionary.items() if k not in {"source_fingerprint","dictionary_sha256"}}
            binding=P01_BINDINGS.get(dictionary["protocol_revision"])
            if (binding is None or dictionary["source_sha256"]!=binding[0]
                or sha256(canonical(template).encode()).hexdigest()!=binding[1]):raise ValueError("P01 template mismatch")
            saved=report.report.to_dict()
            request=NativeChannelXmlRequest.from_dict(dict(schema_version="native-unbound-channel-xml-request/1",
                namespace_id=namespace_id,source_fingerprint=fingerprint,environment_kind=saved["environment_kind"],
                expected_manifest_sha256=saved["manifest_sha256"],expected_payload_sha256=saved["payload_sha256"],
                expected_dictionary_sha256=dictionary["dictionary_sha256"],limits=limits)).require_report(
                    report.report,dictionary=view.dictionary)
            return cls(report,view,request)
        except (ValueError,TypeError,KeyError,RecursionError) as error:
            raise ClientError("UI_INVALID_CHANNEL_XML_CONTEXT","Исходный отчёт/P01/явные лимиты XML inventory не связаны.") from error


@dataclass(frozen=True)
class ChannelPresentation:
    snapshot:Snapshot
    attempt:ChannelReadAttempt
    view:NativeChannelXmlView

    @classmethod
    def from_snapshot(cls,snapshot,attempt):
        try:
            saved=attempt.report.report.to_dict()
            if (not isinstance(snapshot,Snapshot) or snapshot.resource_id!="native-channel-xml-inventory/"+saved["artifact_id"]
                or snapshot.environment_kind!=saved["environment_kind"] or snapshot.state!="READY" or snapshot.blockers
                or snapshot.revision!=hash_value(snapshot.data)):raise ValueError("Unbound raw channel snapshot")
            view=NativeChannelXmlView.from_dict(snapshot.data,request=attempt.request,
                report=attempt.report.report,dictionary=attempt.dictionary_view.dictionary)
            return cls(snapshot,attempt,view)
        except (ValueError,TypeError,KeyError,RecursionError) as error:
            raise ClientError("UI_INVALID_CHANNEL_XML_RESPONSE",
                "Raw XML inventory не совпал с отчётом/P01/лимитами или добавил недоказанную C/роль/единицы.") from error

    @staticmethod
    def record_cells(row):
        encode=lambda v:json.dumps(v,ensure_ascii=True)
        name=next(v for v in row["fields"] if v["field_key"]=="channel_Name")
        text=(encode(name["candidates"][0]["text"]) if len(name["candidates"])==1 else
              name["status"]+"; candidates="+str(len(name["candidates"])))
        return (str(row["xml_record_index"]),encode(row["xml_channel_id"]),row["xml_channel_id_status"],
                text,"null [NOT_ESTABLISHED]",row["native_channel_binding"])

    def summary_rows(self):
        data=self.view.to_dict()
        return (
            ("XML scope",data["xml_scope"]),
            ("Selector исходного capture — не фильтр global XML",canonical(data["input_capture_selector"])),
            ("Global XML status / reason",data["global_xml_status"]+" / "+(data["global_xml_reason_code"] or "NOT_PROVIDED")),
            ("XML channel records",str(data["xml_channel_record_count"]) if data["xml_channel_record_count"] is not None else "UNKNOWN — null"),
            ("P01 channel definitions — raw",str(data["channel_field_definition_count"])),
            ("Native C ranges — только reference",canonical(data["native_c_ranges_by_dimension_set"])),
            ("C ↔ XML channel binding",data["native_c_to_xml_channel_binding"]),
            ("Binding policy",data["binding_policy"]),
            ("Semantic target role",data["target_role_mapping"]),
            ("Unit interpretation",data["unit_interpretation"]),
            ("Normalized MetadataObservation",data["normalized_metadata_observations"]),
            ("Duplicate XML IDs — не объединяются",canonical(data["duplicate_xml_channel_id_groups"])),
            ("Text representation",data["text_representation"]),
            ("Original XML",data["original_returned_xml"]),
            ("Лимиты этого ответа — исходные",canonical(data["limits"])),
            ("Source / calibration / n",data["source_freshness"]+" / "+data["physical_calibration"]+" / "+data["biological_n"]),
            ("Raw CZI / pixel / mask / science",data["raw_czi_io"]+" / "+data["pixel_read"]+" / "+data["mask_array_io"]+" / "+data["scientific_execution"]),
        )
