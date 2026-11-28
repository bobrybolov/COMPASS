"""Documentary pending preparation plan; internal UI projection, never a wire DTO."""
from dataclasses import dataclass
import json
from .foundation_client import ClientError
from .preparation_method import PreparationMethod

STAGE_INPUTS=(
    ("INPUT","source/channel/geometry/core/reference identities"),
    ("CALIBRATED_NATIVE","measured calibration or an explicit stage identity receipt"),
    ("SPITFIR_NATIVE","actual R and admitted R-noise; exact installed backend"),
    ("GAUSSIAN_XY_NATIVE","actual D; metadata and eligible frozen scalar reference"),
    ("SOFT_Z_NATIVE","actual R/G stage statistics; observed/core source-Z"),
    ("NORMALIZE_PRESENTATION_N","actual W over preparation_context"),
    ("MCLAHE_NATIVE_PRESENTATION","actual N; exact kernel/reference/padding support"),
    ("XY512","native W/V outputs and one accepted physical map"),
    ("RENDER_GEOMETRY","actual source/working/display maps; acquired support"),
    ("PUBLISH","complete hash-valid outputs and technical OME readback"),
)
DOMAIN_DEFINITIONS=(
    ("observed_source_domain","Все реальные непрерывные приобретённые source-Z выбранных selectors."),
    ("analysis_core","Принятый общий core P03; не расширяется до preparation_context."),
    ("minimum_halo","Минимальный операционный halo P03; отдельное поле, не весь prep context."),
    ("preparation_context","Полный доступный непрерывный приобретённый Z-контекст подготовки."),
    ("model_normalization_domain","Только явный профиль последующей модели; O06 не решён."),
)
PARAMETER_DEPENDENCIES=(
    ("lambda","R","SPITFIR_NATIVE"),
    ("Gaussian sigma / kernel radii","metadata/reference + D","GAUSSIAN_XY_NATIVE"),
    ("soft-Z gains","R/G","SOFT_Z_NATIVE"),
    ("L / U","W","NORMALIZE_PRESENTATION_N"),
    ("MCLAHE kernels / exact support","metadata/reference + N","MCLAHE_NATIVE_PRESENTATION"),
    ("MCLAHE actual extrema","N/M","MCLAHE_NATIVE_PRESENTATION"),
)
REPRESENTATIONS=(
    ("native raw","Количественная флуоресценция; неизменённый источник."),
    ("W","Рабочий D/G/softZ в цифровых единицах; последующая модельная нормализация отдельно/O06."),
    ("N","Только представление; не cpsam_v2 input и не raw authority."),
    ("M","Только представление; не cpsam_v2 input и не raw authority."),
    ("V","Только представление; не cpsam_v2 input и не raw authority."),
)

@dataclass(frozen=True)
class PendingPreparationDefinition:
    """Built only from the existing source-verified PreparationMethod."""
    method: PreparationMethod

    @classmethod
    def from_method(cls,method):
        try:
            if not isinstance(method,PreparationMethod):raise ValueError("source method required")
            prep=json.loads(method.preparation_document)
            if (prep["revision"]!="3.0" or prep["protocol_id"]!="CZI63X-ENH3D-001"
                or tuple(x[1] for x in method.stages)!=tuple(x[0] for x in STAGE_INPUTS)
                or tuple(x[0] for x in method.stages)!=tuple(range(1,11))
                or tuple(s["id"] for s in prep["pipeline"])!=tuple(x[0] for x in STAGE_INPUTS)
                or prep["future_execution"]["executor_implemented_by_this_request"] is not False
                or prep["permissions_and_exclusions"]["mask_array_read"] is not False
                or prep["permissions_and_exclusions"]["mask_array_write"] is not False
                or prep["permissions_and_exclusions"]["PSF"] is not False
                or prep["adaptive_parameter_contract"]["model_normalization_policy_unchanged"] is not True):
                raise ValueError("unsupported documentary scope")
            if tuple((x[0],x[1]) for x in method.sources)!=(("P04","0.4"),("P05","3.0")):
                raise ValueError("source revisions required")
            return cls(method)
        except (ValueError,TypeError,KeyError,IndexError) as exc:
            raise ClientError("UI_PREPARATION_PLAN_DEFINITION_INVALID",
                "Определение P05 не подтверждено; план и параметры не предоставлены.") from exc

    def stage_rows(self):
        return [(order,stage,title,required,"PENDING_INPUT_STAGE — определение","NOT_PROVIDED [null]")
            for (order,stage,title,_),(_,required) in zip(self.method.stages,STAGE_INPUTS)]

    @staticmethod
    def domain_rows():
        return [(key,description,"NOT_PROVIDED [null]",
                 "BLOCKED_NORMALIZATION_PROFILE / O06" if key=="model_normalization_domain" else "PLAN_NOT_PROVIDED")
            for key,description in DOMAIN_DEFINITIONS]

    @staticmethod
    def parameter_rows():
        return [(name,source,stage,"PENDING_INPUT_STAGE — определение","NOT_PROVIDED [null]")
            for name,source,stage in PARAMETER_DEPENDENCIES]
