"""Exact saved-index READ-RPC binding; no pixel support or scientific inference."""
from dataclasses import dataclass
from compass_czi63x.contracts import canonical
from compass_czi63x.native_index_census_view import NativeIndexCensusRequest,NativeIndexCensusView
from compass_czi63x.queue_contract import hash_value
from .foundation_client import ClientError,Snapshot
from .native_report_presentation import NativeReportPresentation

STATUS_RU={
    "MATCHES_CARTESIAN_METADATA_BOUNDS":"Metadata-координаты совпали с контрольной декартовой областью",
    "DIFFERS_FROM_CARTESIAN_METADATA_BOUNDS":"Metadata-координаты отличаются от контрольной области",
    "AMBIGUOUS_RANGE_SETS":"Контрольные диапазоны metadata пересекаются",
    "UNSUPPORTED_INDEX_COMPARISON":"Сопоставление индекса не поддержано для этого layout",
}


@dataclass(frozen=True)
class CensusReadAttempt:
    report:NativeReportPresentation
    request:NativeIndexCensusRequest

    @classmethod
    def create(cls,report,*,namespace_id,fingerprint,limits):
        try:
            if not isinstance(report,NativeReportPresentation):raise ValueError("No bound saved report")
            data=report.report.to_dict()
            request=NativeIndexCensusRequest.from_dict(dict(schema_version="native-index-census-request/1",
                namespace_id=namespace_id,source_fingerprint=fingerprint,environment_kind=data["environment_kind"],
                expected_manifest_sha256=data["manifest_sha256"],expected_payload_sha256=data["payload_sha256"],
                limits=limits)).require_report(report.report)
            return cls(report,request)
        except (ValueError,TypeError,KeyError,RecursionError) as error:
            raise ClientError("UI_INVALID_CENSUS_CONTEXT","Исходный отчёт/pins и явные лимиты index audit не связаны.") from error


@dataclass(frozen=True)
class CensusPresentation:
    snapshot:Snapshot
    attempt:CensusReadAttempt
    view:NativeIndexCensusView

    @classmethod
    def from_snapshot(cls,snapshot,attempt):
        try:
            saved=attempt.report.report.to_dict()
            if (not isinstance(snapshot,Snapshot) or snapshot.resource_id!="native-index-census/"+saved["artifact_id"]
                    or snapshot.environment_kind!=saved["environment_kind"] or snapshot.state!="READY" or snapshot.blockers
                    or snapshot.revision!=hash_value(snapshot.data)):
                raise ValueError("Unbound census snapshot")
            view=NativeIndexCensusView.from_dict(snapshot.data,request=attempt.request,report=attempt.report.report)
            return cls(snapshot,attempt,view)
        except (ValueError,TypeError,KeyError,RecursionError) as error:
            raise ClientError("UI_INVALID_CENSUS_RESPONSE","Index audit не совпал с исходным отчётом/selector/лимитами.") from error

    def summary_rows(self):
        data=self.view.to_dict()
        count=lambda v:"NOT_ESTABLISHED — null" if v is None else str(v)
        list_count=lambda v:"NOT_ESTABLISHED — null" if v is None else str(len(v))
        return (
            ("Состояние metadata audit",STATUS_RU[data["status"]]+" ["+data["status"]+"]"),
            ("Контрольная область",data["comparison_reference"]),
            ("Исходные nonspatial axes — порядок",canonical(data["nonspatial_axes"])),
            ("Исходный selector",canonical(data["selector"])),
            ("Лимиты этого audit — исходные",canonical(data["limits"])),
            ("Metadata records",str(data["metadata_record_count"])),
            ("Уникальные metadata-координаты",str(data["observed_unique_coordinate_count"])),
            ("Контрольные Cartesian coordinates",count(data["expected_cartesian_coordinate_count"])),
            ("Совпавшие уникальные metadata-координаты",count(data["matched_unique_coordinate_count"])),
            ("Группы повторов / лишние повторные записи",str(data["duplicate_coordinate_count"])+" / "+str(data["duplicate_excess_record_count"])),
            ("Отсутствующие в контрольной области metadata-координаты",list_count(data["missing_cartesian_coordinates"])),
            ("Неожиданные metadata-координаты",list_count(data["unexpected_cartesian_coordinates"])),
            ("Layout blockers",canonical(data["layout_blockers"])),
            ("Pixel coverage",data["pixel_coverage"]),
            ("Physical geometry",data["physical_geometry"]),
            ("Biological n",data["biological_n"]),
            ("Source freshness",data["source_freshness"]),
            ("Raw CZI / mask / science",data["raw_czi_io"]+" / "+data["mask_modification"]+" / "+data["scientific_execution"]),
        )

    def diagnostics(self):
        data=self.view.to_dict();rows=[]
        for kind,key in (("DUPLICATE_METADATA_COORDINATES","duplicate_groups"),
                         ("INVALID_COORDINATE_RECORD","invalid_coordinate_records"),
                         ("MISSING_CARTESIAN_METADATA_COORDINATE","missing_cartesian_coordinates"),
                         ("UNEXPECTED_METADATA_COORDINATE","unexpected_cartesian_coordinates"),
                         ("OVERLAPPING_RANGE_SETS","range_set_overlap_groups")):
            values=data[key]
            if values is not None:
                rows.extend(dict(kind=kind,ordinal=i,value=row) for i,row in enumerate(values))
        return tuple(rows)
