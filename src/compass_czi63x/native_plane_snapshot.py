"""Bit-preserving native plane snapshot bytes; no source IO or worker admission.

The raw payload is the array's logical C-order bytes with its exact endian dtype
and every returned native axis. This serialization changes neither logical axes
nor values. It does not qualify physical geometry, channels or scientific use.
"""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import ContractError, canonical, closed, require
from .native_plane_operation import NativePlaneObservationPlan
from .native_plane_contract import validate_plane_metadata
from .sources import parse_json, SourceError

SCHEMA = "native-plane-snapshot/1"
PAYLOAD_FILENAME = "native-plane.u16"
HEADER_FILENAME = "native-plane.json"
HEADER_ALLOWANCE = 32768 + 4096
ERROR = "NATIVE_PLANE_SNAPSHOT_INVALID"
FLAGS = dict(
    raw_mutation="NOT_PERFORMED", preparation="NOT_RUN", xy512="NOT_APPLIED",
    mask_array_io="NOT_RUN", scientific_execution="NOT_RUN",
    physical_geometry="NOT_QUALIFIED", channel_role_mapping="NOT_RESOLVED",
    source_byte_verification="NOT_ESTABLISHED_BY_SNAPSHOT",
    application_worker_admission="NOT_GRANTED", artifact_acceptance="NOT_PERFORMED")


def _check(condition, message):
    require(condition, message, code=ERROR)


def _bound_header(header):
    closed(header, {"schema_version", "plan", "plan_sha256", "plane_metadata",
                    "storage"} | set(FLAGS))
    _check(header["schema_version"] == SCHEMA
           and all(type(header[k]) is type(v) and header[k] == v for k, v in FLAGS.items()),
           "Snapshot cannot confer source, physical, worker or scientific qualification.")
    plan = NativePlaneObservationPlan.from_dict(header["plan"])
    _check(header["plan_sha256"] == plan.plan_sha256, "Snapshot plan hash differs.")
    metadata = validate_plane_metadata(plan, header["plane_metadata"])
    _check(len(canonical(header).encode()) <= plan.to_dict()["max_metadata_bytes"] + HEADER_ALLOWANCE,
           "Snapshot header exceeds its immutable plan capacity.")
    return plan, metadata


def validate_snapshot_digest(header, *, size_bytes, payload_sha256):
    """Validate independently streamed bytes; supplied digest alone grants no trust."""
    from .records import sha

    plan, metadata = _bound_header(header)
    _check(type(size_bytes) is int and size_bytes == metadata["array_nbytes"]
           <= plan.to_dict()["plane_limits"]["max_array_bytes"] and sha(payload_sha256),
           "Snapshot payload differs from its explicit native plane capacity.")
    expected = dict(
        filename=PAYLOAD_FILENAME, dtype=metadata["dtype"],
        axes=metadata["returned_axes"], shape=[n for _, n in metadata["returned_shape"]],
        order="C", representation="NUMPY_ARRAY_C_ORDER_BYTES_NO_CAST",
        size_bytes=size_bytes, sha256=payload_sha256)
    # Exact types matter: JSON true must never stand in for singleton shape 1.
    _check(canonical(header["storage"]) == canonical(expected),
           "Snapshot byte count, digest, endian dtype or named shape differs.")
    return header


def validate_snapshot(header, payload):
    """Historical content validation only; never opens CZI or infers freshness."""
    plan, metadata = _bound_header(header)
    _check(type(payload) is bytes, "Immutable explicit snapshot bytes required.")
    _check(len(payload) == metadata["array_nbytes"]
           <= plan.to_dict()["plane_limits"]["max_array_bytes"],
           "Snapshot payload differs from its explicit native plane capacity.")
    return validate_snapshot_digest(header, size_bytes=len(payload),
                                    payload_sha256=sha256(payload).hexdigest())


@dataclass(frozen=True)
class NativePlaneSnapshot:
    header_json: str
    payload: bytes

    @classmethod
    def from_parts(cls, header_bytes, payload):
        _check(type(header_bytes) is bytes and len(header_bytes) <= 2097152 + HEADER_ALLOWANCE,
               "Bounded explicit snapshot header bytes required.")
        try:
            header = parse_json(header_bytes, "native plane snapshot")
        except SourceError as error:
            raise ContractError(ERROR, "Invalid snapshot JSON.") from error
        validate_snapshot(header, payload)
        _check(canonical(header).encode() == header_bytes, "Canonical snapshot header required.")
        return cls(header_bytes.decode("utf-8"), payload)

    def header(self):
        return json.loads(self.header_json)


def snapshot_native_plane(plan, plane):
    """Serialize one already decoded readonly native array; no decode or source IO."""
    import numpy as np

    plan = NativePlaneObservationPlan.from_dict(plan.to_dict())
    metadata = validate_plane_metadata(plan, plane.metadata())
    array = plane.array
    _check(type(array) is np.ndarray and array.dtype.str == metadata["dtype"]
           and array.dtype.kind == "u" and array.dtype.itemsize == 2
           and array.flags.writeable is False
           and list(array.shape) == [n for _, n in metadata["returned_shape"]]
           and array.nbytes == metadata["array_nbytes"],
           "Readonly native array differs from its exact metadata.")
    # Preserve returned axis order, singleton axes and endian bytes, even when
    # decoder strides are noncontiguous. No transpose, squeeze, cast or reshape.
    payload = array.tobytes(order="C")
    header = dict(schema_version=SCHEMA, plan=plan.to_dict(),
                  plan_sha256=plan.plan_sha256, plane_metadata=metadata,
                  storage=dict(filename=PAYLOAD_FILENAME, dtype=array.dtype.str,
                      axes=metadata["returned_axes"], shape=list(array.shape),
                      order="C", representation="NUMPY_ARRAY_C_ORDER_BYTES_NO_CAST",
                      size_bytes=len(payload), sha256=sha256(payload).hexdigest()), **FLAGS)
    return NativePlaneSnapshot.from_parts(canonical(header).encode(), payload)
