"""T04 self-contained artifact metadata and bounded-read contract.

No payload is opened. T05 must verify real bytes, grant and DB acceptance
before publishing this descriptor; parsing it does not perform that work.
"""
from dataclasses import dataclass
import json
from .contracts import canonical, closed, integer, require, text
from .physical import Grid, Transform, Domain, validate_links
from .records import ArtifactRecord

IMAGE_ROLES = frozenset({"RAW_NATIVE", "WORKING", "PRESENTATION", "LABELS", "FUSED_FIELDS",
                         "UNFUSED_YX", "VALID_SUPPORT", "GT", "VIEW_CACHE"})


@dataclass(frozen=True)
class ArtifactDescriptor:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "artifact", "grid", "related_grids", "transforms",
                       "domains", "binary_readable", "byte_limit", "reason_code"})
        require(value["schema_version"] == "artifact-descriptor/1", "Неизвестная artifact descriptor schema.")
        artifact = ArtifactRecord.from_dict(value["artifact"])
        record = artifact.to_dict()
        require(all(isinstance(value[k], list) for k in ("related_grids", "transforms", "domains")),
                "Descriptor geometry должна быть явными lists.")
        primary = None if value["grid"] is None else Grid.from_dict(value["grid"])
        grids = ([primary] if primary is not None else []) + [Grid.from_dict(x) for x in value["related_grids"]]
        transforms = [Transform.from_dict(x) for x in value["transforms"]]
        domains = [Domain.from_dict(x) for x in value["domains"]]
        require(record["grid_id"] == (primary.id if primary is not None else None),
                "Descriptor primary grid не совпадает с artifact grid.")
        require(set(record["transform_ids"]) == {x.id for x in transforms} and
                set(record["domain_ids"]) == {x.id for x in domains},
                "Descriptor должен содержать все и только объявленные transforms/domains.")
        validate_links(grids, transforms, domains)
        artifact.validate_references(grid_ids={x.id for x in grids}, domain_ids={x.id for x in domains},
                                     transform_ids={x.id for x in transforms})
        used = ({primary.id} if primary is not None else set())
        used |= {x.source_grid_id for x in transforms} | {x.target_grid_id for x in transforms}
        used |= {x.grid_id for x in domains}
        require(used == {x.id for x in grids}, "Необъявленная лишняя grid в descriptor.")
        require(type(value["binary_readable"]) is bool and integer(value["byte_limit"]),
                "Нужны явные binary permission и bounded byte limit.")
        if value["binary_readable"]:
            require(record["commit_state"] == "COMMITTED" and value["byte_limit"] > 0 and value["reason_code"] is None,
                    "Binary read требует COMMITTED metadata, positive limit и отсутствие blocker.",
                    code="ARTIFACT_NOT_READABLE")
            if record["role"] in IMAGE_ROLES:
                require(primary is not None and list(primary.axes) == record["axes"],
                        "Image binary descriptor требует полную named-axis grid.")
        else:
            require(value["byte_limit"] == 0 and text(value["reason_code"]),
                    "Недоступное binary чтение требует zero grant и причину.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    def require_binary(self, *, allowed_roles, byte_count):
        """Metadata guard only; the future reader must verify grant and bytes."""
        value = self.to_dict()
        require(value["binary_readable"], "Binary artifact недоступен.", code="ARTIFACT_NOT_READABLE")
        ArtifactRecord.from_dict(value["artifact"]).require_readable(allowed_roles=allowed_roles)
        require(integer(byte_count) and byte_count <= value["byte_limit"],
                "Запрос превышает bounded reader grant.", code="ARTIFACT_BYTE_LIMIT")
        return value
