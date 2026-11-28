"""Original saved-report/P01 binding for unbound raw context inventories."""
from dataclasses import dataclass
from hashlib import sha256
from compass_czi63x.contracts import canonical
from compass_czi63x.metadata_scalar_extraction import P01_BINDINGS
from compass_czi63x.native_context_xml_view import NativeContextXmlRequest,NativeContextXmlView
from compass_czi63x.queue_contract import hash_value
from .foundation_client import ClientError,Snapshot
from .native_report_presentation import NativeReportPresentation
from .source_inventory import DictionaryView

@dataclass(frozen=True)
class ContextReadAttempt:
    report:NativeReportPresentation
    dictionary_view:DictionaryView
    request:NativeContextXmlRequest

    @classmethod
    def create(cls,report,dictionary,profile,*,namespace_id,fingerprint,limits):
        try:
            if not isinstance(report,NativeReportPresentation):raise ValueError("Original report required")
            for snap,resource in ((dictionary,"metadata-dictionary"),(profile,"source-profile")):
                if (not isinstance(snap,Snapshot) or snap.resource_id!=resource or snap.environment_kind!="DOCUMENT_ONLY"
                    or snap.state!="READY" or snap.blockers):raise ValueError("Unconfirmed P01 resource")
            view=DictionaryView.parse(dictionary,profile,expected_fingerprint=fingerprint,expected_project_id=namespace_id)
            d=view.dictionary.to_dict();template={k:v for k,v in d.items() if k not in {"source_fingerprint","dictionary_sha256"}}
            binding=P01_BINDINGS.get(d["protocol_revision"])
            if (binding is None or d["source_sha256"]!=binding[0]
                or sha256(canonical(template).encode()).hexdigest()!=binding[1]):raise ValueError("P01 template differs")
            saved=report.report.to_dict()
            request=NativeContextXmlRequest.from_dict(dict(schema_version="native-unbound-context-xml-request/1",
                namespace_id=namespace_id,source_fingerprint=fingerprint,environment_kind=saved["environment_kind"],
                expected_manifest_sha256=saved["manifest_sha256"],expected_payload_sha256=saved["payload_sha256"],
                expected_dictionary_sha256=d["dictionary_sha256"],limits=limits)).require_report(report.report,dictionary=view.dictionary)
            return cls(report,view,request)
        except (ValueError,TypeError,KeyError,RecursionError) as error:
            raise ClientError("UI_INVALID_CONTEXT_XML_CONTEXT","Исходный report/P01/явные context capacities не связаны.") from error

@dataclass(frozen=True)
class ContextPresentation:
    snapshot:Snapshot
    attempt:ContextReadAttempt
    view:NativeContextXmlView

    @classmethod
    def from_snapshot(cls,snapshot,attempt):
        try:
            saved=attempt.report.report.to_dict()
            if (not isinstance(snapshot,Snapshot) or snapshot.resource_id!="native-metadata-context/"+saved["artifact_id"]
                or snapshot.environment_kind!=saved["environment_kind"] or snapshot.state!="READY" or snapshot.blockers
                or snapshot.revision!=hash_value(snapshot.data)):raise ValueError("Wrong context snapshot")
            view=NativeContextXmlView.from_dict(snapshot.data,request=attempt.request,
                report=attempt.report.report,dictionary=attempt.dictionary_view.dictionary)
            return cls(snapshot,attempt,view)
        except (ValueError,TypeError,KeyError,RecursionError) as error:
            raise ClientError("UI_INVALID_CONTEXT_XML_RESPONSE",
                "Context не совпал с исходным report/P01/capacities или добавил недоказанную привязку.") from error

    def summary_rows(self):
        d=self.view.to_dict()
        count=lambda key:"UNKNOWN — null" if d[key] is None else str(d[key])
        return (
            ("XML scope",d["xml_scope"]),
            ("Input capture selector — не фильтр global XML",canonical(d["input_capture_selector"])),
            ("Global XML status / reason",d["global_xml_status"]+" / "+(d["global_xml_reason_code"] or "NOT_PROVIDED")),
            ("P01 definitions — raw context",str(d["context_field_definition_count"])+" (1 binary reference, 5 objective, 4 scene, 2 file)"),
            ("XML objective records — не image binding",count("xml_objective_record_count")),
            ("XML scene records — не binary S / biological n",count("xml_scene_record_count")),
            ("Native S ranges — только исходная ссылка",canonical(d["native_s_ranges_by_dimension_set"])),
            ("Binary S / SceneSelector / image-objective binding",
                d["binary_s_to_xml_scene_binding"]+" / "+d["app_scene_selector_binding"]+" / "+d["image_objective_binding"]),
            ("C binding / role / units",d["native_c_to_xml_channel_binding"]+" / "+d["target_role_mapping"]+" / "+d["unit_interpretation"]),
            ("Normalized observations",d["normalized_metadata_observations"]),
            ("Binding policy",d["binding_policy"]),
            ("Duplicate objective XML IDs",canonical(d["duplicate_xml_objective_identity_groups"])),
            ("Duplicate scene XML Index",canonical(d["duplicate_xml_scene_identity_groups"])),
            ("Global offset correction",d["global_detector_offset_correction"]),
            ("Processing conclusion",d["processing_history_conclusion"]),
            ("Text representation",d["text_representation"]),
            ("Лимиты показанного ответа — исходные",canonical(d["limits"])),
            ("Source / geometry / n",d["source_freshness"]+" / "+d["physical_geometry"]+" / "+d["biological_n"]),
            ("Raw / pixel / mask / science",d["raw_czi_io"]+" / "+d["pixel_read"]+" / "+d["mask_array_io"]+" / "+d["scientific_execution"]),
        )
