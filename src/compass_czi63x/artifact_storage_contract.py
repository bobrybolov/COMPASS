"""T05 immutable storage contracts; no payload or scientific execution."""
from dataclasses import dataclass
import json
from .contracts import canonical, closed, identifier, integer, require, text
from .records import ArtifactRecord, ROLES, environment, sha, strings
from .artifact_descriptor import ArtifactDescriptor
from .physical import Grid, Transform, Domain, validate_links

METADATA_FIELDS = {"id", "role", "format", "dtype", "axes", "unit", "grid_id",
                   "domain_ids", "transform_ids", "dependency_ids", "environment_kind"}
STORAGE_STATES = frozenset({"STAGING", "FINALIZED_UNACCEPTED", "COMMITTED", "QUARANTINED",
                            "MISSING", "CORRUPT", "SUPERSEDED", "UNSUPPORTED"})


@dataclass(frozen=True)
class ArtifactSpec:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "logical_key", "task_spec_sha256", "expected_unit_key",
                       "metadata", "geometry", "validator_id", "byte_limit"})
        require(value["schema_version"] == "artifact-spec/1", "Неизвестная artifact spec.")
        require(all(identifier(value[k]) and len(value[k]) <= 256 for k in ("logical_key", "expected_unit_key", "validator_id")),
                "Нужны bounded logical/expected-unit/validator IDs.")
        require(sha(value["task_spec_sha256"]) and integer(value["byte_limit"]) and value["byte_limit"] > 0,
                "Нужны task hash и positive byte limit.")
        m = value["metadata"]
        closed(m, METADATA_FIELDS)
        require(identifier(m["id"]) and isinstance(m["role"], str) and m["role"] in ROLES and environment(m["environment_kind"]),
                "Нужны artifact ID/role/environment.")
        require(all(text(m[k]) for k in ("format", "dtype", "unit")), "Нужны format/dtype/unit.")
        require(m["grid_id"] is None or text(m["grid_id"]), "Некорректный grid ref.")
        require(all(strings(m[k]) for k in ("axes", "domain_ids", "transform_ids", "dependency_ids")),
                "Artifact refs должны быть unique strings.")
        geometry = value["geometry"]
        closed(geometry, {"grid", "related_grids", "transforms", "domains"})
        require(all(isinstance(geometry[k], list) for k in ("related_grids", "transforms", "domains")),
                "Нужны explicit geometry lists.")
        primary = None if geometry["grid"] is None else Grid.from_dict(geometry["grid"])
        grids = ([primary] if primary else []) + [Grid.from_dict(x) for x in geometry["related_grids"]]
        ts = [Transform.from_dict(x) for x in geometry["transforms"]]
        ds = [Domain.from_dict(x) for x in geometry["domains"]]
        validate_links(grids, ts, ds)
        require(m["grid_id"] == (primary.id if primary else None), "Primary grid ref mismatch.")
        require(set(m["transform_ids"]) == {t.id for t in ts} and set(m["domain_ids"]) == {d.id for d in ds},
                "Geometry должна содержать exact declared refs.")
        used = ({primary.id} if primary else set()) | {t.source_grid_id for t in ts} | {t.target_grid_id for t in ts} | {d.grid_id for d in ds}
        require(used == {g.id for g in grids}, "Лишняя/отсутствующая grid.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def sha256(self):
        from hashlib import sha256
        return sha256(self.data_json.encode()).hexdigest()

    def descriptor(self, *, content_sha256, manifest_sha256):
        s = self.to_dict()
        record = ArtifactRecord.from_dict(s["metadata"] | {"content_sha256": content_sha256,
            "manifest_sha256": manifest_sha256, "commit_state": "COMMITTED"}).to_dict()
        return ArtifactDescriptor.from_dict({"schema_version": "artifact-descriptor/1",
            "artifact": record, **s["geometry"], "binary_readable": False, "byte_limit": 0,
            "reason_code": "BINARY_TRANSPORT_NOT_IMPLEMENTED"}).to_dict()


@dataclass(frozen=True)
class ArtifactStorageStatus:
    """A COMMITTED descriptor is published only after payload re-verification."""
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "spec", "attempt_id", "job_id", "fencing_token",
                       "state", "manifest_sha256", "descriptor", "reason_code"})
        require(value["schema_version"] == "artifact-storage/1", "Неизвестная artifact storage schema.")
        spec = ArtifactSpec.from_dict(value["spec"]).to_dict()
        require(identifier(value["attempt_id"]) and (value["job_id"] is None or identifier(value["job_id"])),
                "Нужны exact attempt/job refs.")
        require(integer(value["fencing_token"]) and value["fencing_token"] > 0, "Нужен positive fencing token.")
        require(isinstance(value["state"], str) and value["state"] in STORAGE_STATES, "Неизвестный storage state.")
        require(value["manifest_sha256"] is None or sha(value["manifest_sha256"]), "Некорректный manifest hash.")
        if value["state"] == "COMMITTED":
            require(value["reason_code"] is None and value["manifest_sha256"] is not None,
                    "COMMITTED требует manifest и отсутствие blocker.")
            descriptor = ArtifactDescriptor.from_dict(value["descriptor"]).to_dict()
            record = descriptor["artifact"]
            require({k: record[k] for k in METADATA_FIELDS} == spec["metadata"] and
                    record["manifest_sha256"] == value["manifest_sha256"], "Descriptor/spec mismatch.")
            require(all(descriptor[k] == spec["geometry"][k] for k in spec["geometry"]), "Geometry/spec mismatch.")
            require(record["commit_state"] == "COMMITTED", "Нужен DB-accepted descriptor.")
        else:
            require(value["descriptor"] is None and text(value["reason_code"]), "Partial/corrupt artifact не имеет ready descriptor.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)
