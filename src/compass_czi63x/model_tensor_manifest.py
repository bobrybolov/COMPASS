"""Canonical declared tensor identities for T13; no loader or inference admission.

An independently registered checkpoint expectation and an actual loaded-state
extractor remain mandatory. Equal supplied manifests prove only equal declarations.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from .contracts import ContractError, canonical, closed, require
from .records import sha

SCHEMA = "model-tensor-state-manifest/1"
DIGEST_CONVENTION = "sha256-canonical-name-shape-dtype-little-c-bytes-sha256/1"
MAX_MANIFEST_BYTES = 4194304
MAX_TENSORS = 65536
DTYPE_BYTES = {
    "bool": 1, "uint8": 1, "int8": 1, "int16": 2, "int32": 4, "int64": 8,
    "float16": 2, "bfloat16": 2, "float32": 4, "float64": 8,
    "complex64": 8, "complex128": 16,
}
EMPTY_SHA256 = sha256(b"").hexdigest()


def _capacity(value):
    require(type(value) is int and 1 <= value <= MAX_MANIFEST_BYTES,
        "An explicit positive manifest capacity is required.",
        code="MODEL_TENSOR_MANIFEST_CAPACITY", status=413)
    return value


def _tensor(value):
    closed(value, {"name", "shape", "dtype", "byte_order", "layout", "byte_count", "bytes_sha256"})
    name = value["name"]
    require(type(name) is str and name and "\0" not in name,
        "Exact nonempty tensor name required; prefixes are never rewritten.")
    try:
        name_bytes = name.encode("utf-8")
    except UnicodeError as error:
        raise ContractError("MODEL_TENSOR_MANIFEST_INVALID",
            "Tensor names must have an exact UTF-8 representation.") from error
    require(len(name_bytes) <= 4096, "Tensor name exceeds the explicit UTF-8 byte bound.")
    shape = value["shape"]
    require(type(shape) is list and len(shape) <= 16
        and all(type(n) is int and 0 <= n <= 2147483647 for n in shape),
        "Explicit finite-rank tensor shape required; unknown is not zero.")
    dtype = value["dtype"]
    require(type(dtype) is str and dtype in DTYPE_BYTES
        and value["byte_order"] == "LITTLE_ENDIAN" and value["layout"] == "DENSE_C_ORDER",
        "A supported explicit canonical dtype/order/layout is required; no cast or layout fallback.")
    count = 0 if 0 in shape else DTYPE_BYTES[dtype]
    if count:
        for n in shape:
            count *= n
            require(count <= 9223372036854775807, "Declared tensor byte count exceeds its integer bound.")
    require(type(value["byte_count"]) is int and value["byte_count"] == count
        and sha(value["bytes_sha256"]), "Tensor shape/dtype/byte count or byte digest differs.")
    require(count != 0 or value["bytes_sha256"] == EMPTY_SHA256,
        "A valid empty tensor has the SHA256 of empty bytes; unknown content is not empty.")
    return value


@dataclass(frozen=True)
class TensorStateManifest:
    data_json: str
    max_manifest_bytes: int

    @classmethod
    def from_dict(cls, value, *, max_manifest_bytes):
        capacity = _capacity(max_manifest_bytes)
        closed(value, {"schema_version", "digest_convention", "tensors"})
        require(value["schema_version"] == SCHEMA and value["digest_convention"] == DIGEST_CONVENTION,
            "Explicit supported tensor digest convention required.")
        tensors = value["tensors"]
        require(type(tensors) is list and 1 <= len(tensors) <= MAX_TENSORS,
            "A nonempty complete tensor inventory is required.")
        names = [_tensor(row)["name"] for row in tensors]
        require(names == sorted(names) and len(set(names)) == len(names),
            "Tensor names must be unique and exactly sorted; no dropping or prefix normalization.")
        body = canonical(value)
        require(len(body.encode("utf-8")) <= capacity,
            "Complete tensor manifest exceeds the explicit bound; no truncation or auto-growth.",
            code="MODEL_TENSOR_MANIFEST_CAPACITY", status=413)
        return cls(body, capacity)

    @classmethod
    def from_entries(cls, entries, *, max_manifest_bytes):
        # Explicit inventory construction sorts names only; values and names stay exact.
        require(type(entries) is list, "An explicit complete tensor list is required.")
        for row in entries:
            _tensor(row)
        return cls.from_dict(dict(schema_version=SCHEMA, digest_convention=DIGEST_CONVENTION,
            tensors=sorted(entries, key=lambda row: row["name"])),
            max_manifest_bytes=max_manifest_bytes)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def canonical_tensor_digest(self):
        checked = self.from_dict(self.to_dict(), max_manifest_bytes=self.max_manifest_bytes)
        return sha256(checked.data_json.encode("utf-8")).hexdigest()


def compare_tensor_manifests(*, expected, observed):
    """Compare complete declarations; actual-model binding is deliberately absent."""
    require(type(expected) is TensorStateManifest and type(observed) is TensorStateManifest,
        "Two independently supplied complete tensor manifests are required.")
    expected = TensorStateManifest.from_dict(expected.to_dict(), max_manifest_bytes=expected.max_manifest_bytes)
    observed = TensorStateManifest.from_dict(observed.to_dict(), max_manifest_bytes=observed.max_manifest_bytes)
    left = {row["name"]: row for row in expected.to_dict()["tensors"]}
    right = {row["name"]: row for row in observed.to_dict()["tensors"]}
    common = sorted(left.keys() & right.keys())
    differences = dict(missing_keys=sorted(left.keys() - right.keys()),
        unexpected_keys=sorted(right.keys() - left.keys()),
        shape_mismatches=[name for name in common if left[name]["shape"] != right[name]["shape"]],
        dtype_mismatches=[name for name in common if left[name]["dtype"] != right[name]["dtype"]],
        byte_count_mismatches=[name for name in common if left[name]["byte_count"] != right[name]["byte_count"]],
        content_mismatches=[name for name in common if left[name]["bytes_sha256"] != right[name]["bytes_sha256"]])
    return dict(schema_version="model-tensor-manifest-comparison/1",
        digest_convention=DIGEST_CONVENTION,
        expected_tensor_digest=expected.canonical_tensor_digest,
        observed_tensor_digest=observed.canonical_tensor_digest,
        status="MODEL_LOAD_MISMATCH" if any(differences.values()) else "DECLARED_MANIFESTS_MATCH",
        **differences, actual_model_load_observed=False, inference_admission="NOT_GRANTED",
        scientific_qualification="NOT_RUN")


def require_declared_tensor_match(*, expected, observed):
    comparison = compare_tensor_manifests(expected=expected, observed=observed)
    if comparison["status"] == "MODEL_LOAD_MISMATCH":
        raise ContractError("MODEL_LOAD_MISMATCH",
            "Complete declared tensor names/shapes/dtypes/content differ; model use is blocked.",
            status=409)
    return comparison
