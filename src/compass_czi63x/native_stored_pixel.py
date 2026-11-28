"""Literal uint16 samples in a stored array's local index space; no physical inference or IO."""
from dataclasses import dataclass
from hashlib import sha256
import base64
import json
import math

from .contracts import canonical, closed, require
from .native_collection_byte_chunk import (
    MAX_MEMBER_BYTES, MAX_VIEW_BYTES, NativeCollectionByteChunkRequest,
    NativeCollectionByteChunkView,
)
from .native_plane_collection_view import NativeCollectionHeaderRequest, NativeCollectionHeaderView

FLAGS = dict(
    coordinate_system="STORED_ARRAY_ZERO_BASED_INDEX_NOT_FILE_OR_PHYSICAL",
    sample_unit="NATIVE_DIGITAL_COUNT_CALIBRATION_UNRESOLVED",
    transport_validation="EXTERNAL_AUTHENTICATED_CONTEXT_BOUND_READER_REQUIRED",
    client_full_member_integrity="NOT_VERIFIED_BY_PARTIAL_RANGE",
    other_members_integrity="NOT_VERIFIED",
    current_source_freshness="NOT_REVALIDATED",
    physical_geometry="NOT_QUALIFIED",
    channel_role_mapping="NOT_RESOLVED",
    generic_binary_artifact_grant=False,
    working_image="NOT_CREATED", display_image="NOT_CREATED",
    preparation="NOT_RUN", mask_array_io="NOT_RUN", PSF="NOT_RUN", XY512="NOT_APPLIED",
    scientific_measurement="NOT_QUALIFIED", scientific_execution="NOT_RUN",
    scientific_qualification="NOT_RUN",
    metadata_dictionary_additions="NONE_IMAGE_DATA_SAMPLE_ONLY",
)

def check(condition, message, code="NATIVE_STORED_PIXEL_MISMATCH", status=409):
    require(condition, message, code=code, status=status)

def _pixel_position(storage, stored_x, stored_y):
    axes, shape = storage["axes"], storage["shape"]
    check(type(axes) is str and type(shape) is list and len(axes) == len(shape)
        and len(set(axes)) == len(axes) and "X" in axes and "Y" in axes
        and all(type(n) is int and n > 0 for n in shape),
        "Нужны точные оси и положительная форма сохранённого массива.",
        code="NATIVE_STORED_PIXEL_UNSUPPORTED_LAYOUT", status=415)
    check(storage["dtype"] in {"<u2", ">u2"} and storage["order"] == "C"
        and storage["representation"] == "NUMPY_ARRAY_C_ORDER_BYTES_NO_CAST"
        and type(storage["size_bytes"]) is int
        and storage["size_bytes"] == 2 * math.prod(shape),
        "Поддерживается исходный uint16 с явным endian и C-порядком.",
        code="NATIVE_STORED_PIXEL_UNSUPPORTED_LAYOUT", status=415)
    check(all(n == 1 for axis, n in zip(axes, shape) if axis not in "XY"),
        "Нужна одна явно выбранная плоскость; остальные индексы не выбираются автоматически.",
        code="NATIVE_STORED_PIXEL_NONPLANAR", status=415)
    check(type(stored_x) is int and type(stored_y) is int
        and 0 <= stored_x < shape[axes.index("X")]
        and 0 <= stored_y < shape[axes.index("Y")],
        "Позиция вне сохранённой плоскости; округления и ограничения по краю нет.",
        code="NATIVE_STORED_PIXEL_RANGE_INVALID", status=416)
    # Zero in a returned singleton dimension is a storage index. The original
    # explicit native selector remains separate and may be negative/nonzero.
    indices = {axis: stored_x if axis == "X" else stored_y if axis == "Y" else 0
        for axis in axes}
    flat = 0
    for axis, length in zip(axes, shape):
        flat = flat * length + indices[axis]
    return flat * 2, indices

@dataclass(frozen=True)
class NativeStoredPixelRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "header_request", "member_index", "stored_x", "stored_y",
            "max_member_bytes", "max_output_bytes"})
        check(value["schema_version"] == "native-stored-pixel-request/1",
            "Нужен явный запрос значения в сохранённой плоскости.", status=400)
        NativeCollectionHeaderRequest.from_dict(value["header_request"])
        for key, high in (("member_index", 2**63 - 1), ("stored_x", 2**63 - 1),
                          ("stored_y", 2**63 - 1)):
            check(type(value[key]) is int and 0 <= value[key] <= high,
                "Позиция и участник задаются точными неотрицательными целыми.",
                code="NATIVE_STORED_PIXEL_OPTIONS_INVALID", status=400)
        for key, high in (("max_member_bytes", MAX_MEMBER_BYTES), ("max_output_bytes", MAX_VIEW_BYTES)):
            check(type(value[key]) is int and 1 <= value[key] <= high,
                "Нужны явные положительные инженерные пределы.",
                code="NATIVE_STORED_PIXEL_OPTIONS_INVALID", status=400)
        text = canonical(value)
        check(len(text.encode()) <= 65536, "Полный запрос превышает предел.",
            code="COMMAND_TOO_LARGE", status=413)
        return cls(text)

    def to_dict(self):
        return json.loads(self.data_json)

    def _bound(self, header):
        request = type(self).from_dict(self.to_dict())
        check(type(header) is NativeCollectionHeaderView, "Нужен независимый полный header.")
        options = request.to_dict()
        anchor = NativeCollectionHeaderRequest.from_dict(options["header_request"])
        h = NativeCollectionHeaderView.from_dict(header.to_dict()).require_request(anchor).to_dict()
        members = h["report"]["members"]
        check(options["member_index"] < len(members), "Участник вне исходной коллекции.",
            code="NATIVE_STORED_PIXEL_MEMBER_NOT_FOUND", status=416)
        member = members[options["member_index"]]
        check(member["storage"]["size_bytes"] <= options["max_member_bytes"],
            "Полный участник не помещается в явный предел проверки.",
            code="NATIVE_STORED_PIXEL_MEMBER_LIMIT", status=413)
        offset, indices = _pixel_position(member["storage"], options["stored_x"], options["stored_y"])
        return request, h, member, offset, indices

    def chunk_request(self, *, header):
        request, _, _, offset, _ = self._bound(header)
        options = request.to_dict()
        return NativeCollectionByteChunkRequest.from_dict(dict(
            schema_version="native-collection-byte-chunk-request/1",
            header_request=options["header_request"], member_index=options["member_index"],
            byte_offset=offset, byte_count=2, max_member_bytes=options["max_member_bytes"],
            max_output_bytes=options["max_output_bytes"]))

@dataclass(frozen=True)
class NativeStoredPixelSample:
    data_json: str

    def to_dict(self):
        return json.loads(self.data_json)

    @classmethod
    def from_chunk(cls, *, request, header, chunk_view):
        check(type(request) is NativeStoredPixelRequest and type(chunk_view) is NativeCollectionByteChunkView,
            "Нужны независимый запрос и проверяемый typed byte reply.")
        request, h, member, offset, indices = request._bound(header)
        chunk_request = request.chunk_request(header=header)
        chunk = NativeCollectionByteChunkView.from_dict(chunk_view.to_dict(),
            request=chunk_request, header=header).to_dict()
        raw = base64.b64decode(chunk["bytes_base64"], validate=True)
        check(len(raw) == 2, "Нужно ровно два исходных байта uint16.")
        value = int.from_bytes(raw, byteorder="little" if member["storage"]["dtype"] == "<u2" else "big",
            signed=False)
        metadata = dict(
            schema_version="native-stored-pixel-sample/1",
            namespace_id=h["namespace_id"], source_fingerprint=h["source_fingerprint"],
            environment_kind=h["environment_kind"], workspace_revision=h["workspace_revision"],
            artifact_id=h["artifact_id"], manifest_sha256=h["manifest_sha256"],
            content_sha256=h["content_sha256"], collection_plan_sha256=h["collection_plan_sha256"],
            task_spec_sha256=h["task_spec_sha256"], independent_header_sha256=chunk["header_sha256"],
            pixel_request_sha256=sha256(request.data_json.encode()).hexdigest(),
            chunk_request_sha256=chunk["request_sha256"], chunk_sha256=chunk["chunk_sha256"],
            member_sha256=member["storage"]["sha256"], member_index=request.to_dict()["member_index"],
            stored_array_indices=indices, native_plane_selector=member["plane_metadata"]["selector"],
            storage_axes=member["storage"]["axes"], storage_shape=member["storage"]["shape"],
            storage_dtype=member["storage"]["dtype"], stored_byte_offset=offset, stored_byte_count=2,
            bytes_base64=chunk["bytes_base64"], value_native_digital_count=value,
            encoded_value_state="DECODED_UINT16_ZERO" if value == 0 else "DECODED_UINT16_NONZERO",
            physical_value=None, physical_value_reason="NATIVE_CALIBRATION_NOT_QUALIFIED",
            physical_coordinates=None, physical_coordinates_reason="STORED_INDEX_IS_NOT_A_PHYSICAL_TRANSFORM",
            **FLAGS)
        return cls(canonical(metadata))

    @classmethod
    def from_dict(cls, value, *, request, header, chunk_view):
        check(type(value) is dict, "Нужен закрытый ответ сохранённого значения.")
        expected = cls.from_chunk(request=request, header=header, chunk_view=chunk_view)
        closed(value, set(expected.to_dict()))
        check(canonical(value) == expected.data_json,
            "Значение или происхождение отличается от независимого запроса и байтов.")
        return expected
