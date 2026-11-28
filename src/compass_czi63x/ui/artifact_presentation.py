"""T05 read-only ArtifactDescriptor consumer; no payload/geometry computation."""
from dataclasses import dataclass

from compass_czi63x.artifact_descriptor import ArtifactDescriptor
from compass_czi63x.contracts import canonical
from .foundation_client import ClientError

COMMIT_RU = {"STAGING": "Незавершённое сохранение", "COMMITTED": "Принят контроллером",
             "QUARANTINED": "Помещён в карантин"}


def sequence_text(values):
    """Bound the table preview; the exact complete metadata remains in details."""
    suffix = f" … (всего {len(values)}; полный список в контракте)" if len(values) > 16 else ""
    return canonical(values[:16]) + suffix


def qualified(value):
    return "Да — флаг в metadata" if value else "Нет — не квалифицировано"


@dataclass(frozen=True)
class ArtifactPresentation:
    descriptor: ArtifactDescriptor
    summary: tuple[tuple[str, str], ...]
    grids: tuple[tuple[str, ...], ...]
    domains: tuple[tuple[str, ...], ...]
    transforms: tuple[tuple[str, ...], ...]

    @classmethod
    def from_payload(cls, payload, *, expected_artifact_id, expected_environment):
        try:
            descriptor = ArtifactDescriptor.from_dict(payload)
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise ClientError("UI_UNSUPPORTED_ARTIFACT_DESCRIPTOR",
                              "Дескриптор повреждён или использует неподдерживаемый контракт.") from exc
        data = descriptor.to_dict()
        artifact = data["artifact"]
        if artifact["id"] != expected_artifact_id or artifact["environment_kind"] != expected_environment:
            raise ClientError("UI_ARTIFACT_CONTEXT_MISMATCH",
                              "Ответ относится к другому artifact ID или namespace среды.")
        summary = [
            ("Artifact ID", artifact["id"]),
            ("Состояние сохранения", COMMIT_RU[artifact["commit_state"]] + " [" + artifact["commit_state"] + "]"),
            ("Среда", artifact["environment_kind"]),
            ("Роль", artifact["role"]), ("Формат / dtype", artifact["format"] + " / " + artifact["dtype"]),
            ("Единицы значений", artifact["unit"]),
            ("Named axes", ", ".join(artifact["axes"]) or "Не объявлены"),
            ("Content SHA256", artifact["content_sha256"]),
            ("Manifest SHA256", artifact["manifest_sha256"]),
            ("Primary grid", artifact["grid_id"] if artifact["grid_id"] is not None else "Не предоставлена"),
            ("Зависимости", sequence_text(artifact["dependency_ids"])),
            ("Domain refs", sequence_text(artifact["domain_ids"])),
            ("Transform refs", sequence_text(artifact["transform_ids"])),
            ("Binary permission в metadata", "Объявлено; payload этим UI не проверен"
             if data["binary_readable"] else "Недоступно"),
            ("Лимит binary, bytes", str(data["byte_limit"])),
            ("Причина недоступности", data["reason_code"] if data["reason_code"] is not None else "Не предоставлена"),
        ]
        grids = []
        for grid in ([data["grid"]] if data["grid"] is not None else []) + data["related_grids"]:
            spacing = grid["spacing_um_zyx"]
            pitch = "Z=" + ("не задан" if spacing[0] is None else str(spacing[0]))
            pitch += "; Y=" + str(spacing[1]) + "; X=" + str(spacing[2])
            grids.append((
                grid["id"], "Primary" if grid["id"] == artifact["grid_id"] else "Related",
                grid["world_frame_id"],
                "; ".join(f"{axis}={size}" for axis, size in zip(grid["axes"], grid["shape"])),
                grid["sampling_kind"], canonical(grid["center_origin_um"]), pitch,
                sequence_text(grid["source_z_indices"]), sequence_text(grid["source_z_centers_um"]),
                qualified(grid["geometry_qualified"]),
            ))
        domains = tuple((
            domain["id"], domain["grid_id"], domain["kind"],
            canonical(domain["index_bounds_zyx_half_open"]),
            canonical(domain["physical_bounds_um_zyx_edges"]),
            sequence_text(domain["source_z_indices"]),
            "Да" if domain["observed_only"] else "Нет",
            domain["valid_support_artifact_id"] if domain["valid_support_artifact_id"] is not None else "Не предоставлен",
            sequence_text(domain["reference_revision_ids"]), qualified(domain["qualified"]),
        ) for domain in data["domains"])
        transforms = tuple((
            transform["id"], transform["source_grid_id"], transform["target_grid_id"],
            transform["kind"], transform["implementation_revision"], transform["parameter_sha256"],
            "Не объявлен" if transform["vector_component_basis"] is None
            else ", ".join(transform["vector_component_basis"]), transform["coordinate_convention"],
        ) for transform in data["transforms"])
        return cls(descriptor, tuple(summary), tuple(grids), domains, transforms)
