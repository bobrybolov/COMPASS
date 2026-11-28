"""Private UI evidence summary for P01 handoff; never a preparation admission."""
from dataclasses import dataclass, field
from .foundation_client import ClientError
from .native_geometry_metadata_presentation import (
    GeometryMetadataPresentation, GeometryMetadataReadResult, failure)
from compass_czi63x.contracts import ContractError, canonical, require

# Exact accepted evidence flags, not a new scientific/readiness contract.
REQUIREMENTS = (
    ("physical_calibration", "Физическая калибровка", "NOT_QUALIFIED",
     "Записанный положительный шаг оси не подтверждает физическую калибровку.",
     "Нужны отдельные проверенные основания калибровки; одного шага из метаданных недостаточно.", "scale_x"),
    ("source_z_coordinates", "Координаты снятых плоскостей Z", "NOT_RESOLVED_BY_FILE_METADATA",
     "Метаданные Z хранят исходные значения; абсолютная позиция фокуса не задаёт относительное начало координат.",
     "Нужны координаты снятых плоскостей Z с единицами и явным выбором исходной сцены, канала и других осей.", "file_z"),
    ("acquisition_support", "Область съёмки", "NOT_RESOLVED_BY_DIMENSION_RANGES",
     "Диапазоны осей не доказывают фактическое покрытие и поддержку каждой плоскости.",
     "Нужны проверенные координаты блоков, сведения о пропусках, повторах и области съёмки.", "native_header"),
    ("channel_target_mapping", "Каналы и цели", "NOT_RESOLVED_BY_THIS_PROJECTION",
     "Этот ответ не устанавливает соответствие исходных каналов C, 488/647/DAPI и биологических целей.",
     "Нужно отдельное проверенное взаимно однозначное соответствие каналов.", "channel_target_mapping"),
    ("acquisition_optical_processing_history", "Оптика и история обработки",
     "NOT_ASSESSED_BY_THIS_PROJECTION",
     "Этот ответ не оценивает историю съёмки, оптики или обработки.",
     "Нужны соответствующие записи с источниками и причинами отсутствия; пустота не доказывает отсутствие обработки.",
     "acquisition_optical_processing_history"),
    ("preparation_dispatch", "Выполнение подготовки", "NOT_GRANTED_BY_METADATA_EVIDENCE",
     "Чтение сохранённых метаданных не запускает подготовку.",
     "Для подготовки пока не хватает необходимых проверенных данных; чтение метаданных их не заменяет.",
     "preparation_dispatch"),
)


@dataclass(frozen=True)
class PitchEvidence:
    axis: str
    field_key: str
    state: str
    native_status: str
    raw_literal: str
    native_literal: str
    native_unit: str
    unit_status: str
    pitch_um_literal: str
    reason_literal: str
    observation_id: str


@dataclass(frozen=True)
class HandoffRequirement:
    key: str
    title: str
    status: str
    reason: str
    next_step: str
    reference: str


@dataclass(frozen=True)
class PreparationHandoffEvidence:
    """Construction revalidates the full independent presentation before display."""
    original: GeometryMetadataPresentation = field(repr=False, compare=False)
    context_key: str = field(init=False)
    snapshot_revision: str = field(init=False)
    environment_kind: str = field(init=False)
    artifact_id: str = field(init=False)
    captured_registry_revision: str = field(init=False)
    pitches: tuple = field(init=False)
    requirements: tuple = field(init=False)
    file_z_json: str = field(init=False)
    native_header_json: str = field(init=False)

    def __post_init__(self):
        try:
            require(isinstance(self.original, GeometryMetadataPresentation),
                    "Independent typed geometry presentation required.",
                    code="UI_HANDOFF_TYPED_PRESENTATION_REQUIRED", status=409)
            checked = GeometryMetadataPresentation.parse(self.original.snapshot, self.original.attempt)
            require(type(self.original.view) is type(checked.view)
                    and self.original.view.data_json == checked.view.data_json,
                    "Presentation view differs from independently validated snapshot.",
                    code="UI_HANDOFF_VIEW_MISMATCH", status=409)
            evidence = checked.view.to_dict()["evidence"]
            require(all(evidence[key] == expected for key, _, expected, *_ in REQUIREMENTS),
                    "Unsupported handoff flag; no preparation admission.",
                    code="UI_HANDOFF_FLAGS_UNSUPPORTED", status=409)
            pitches = tuple(PitchEvidence(
                row["axis"], row["field_key"], row["state"],
                row["native_observation"]["status"],
                canonical(row["native_observation"]["raw_value"]),
                canonical(row["native_observation"]["value"]),
                canonical(row["native_observation"]["unit"]),
                row["native_observation"]["unit_status"],
                canonical(row["pitch_um"]), canonical(row["reason_code"]),
                row["native_observation"]["id"]) for row in evidence["axis_pitch"])
            values = dict(
                original=checked, context_key=checked.attempt.key,
                snapshot_revision=checked.snapshot.revision,
                environment_kind=evidence["environment_kind"],
                artifact_id=evidence["input_artifact_id"],
                captured_registry_revision=evidence["source_registry_revision"],
                pitches=pitches,
                requirements=tuple(HandoffRequirement(key, title, expected, reason, action, reference)
                                   for key, title, expected, reason, action, reference in REQUIREMENTS),
                file_z_json=canonical(evidence["file_z_specification"]),
                native_header_json=canonical(evidence["native_header"]))
            for key, value in values.items():
                object.__setattr__(self, key, value)
        except (ContractError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise failure(error) from error

    @property
    def overall(self):
        return "INCOMPLETE_METADATA_ONLY"

    @property
    def complete(self):
        return False

    @property
    def preparation_dispatch(self):
        return "NOT_GRANTED_BY_METADATA_EVIDENCE"


@dataclass(frozen=True)
class HandoffReadResult:
    """Private worker packet; the public geometry Reader result remains unchanged."""
    result: GeometryMetadataReadResult
    evidence: PreparationHandoffEvidence

    @classmethod
    def capture(cls, result):
        if not isinstance(result, GeometryMetadataReadResult):
            raise ClientError("UI_HANDOFF_READER_RESULT_REQUIRED", "Проверенный результат чтения не предоставлен.", status=409)
        return cls(result, PreparationHandoffEvidence(result.presentation))
