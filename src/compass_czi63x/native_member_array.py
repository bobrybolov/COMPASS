"""Exact immutable uint16 native view of ONE independently hash-verified persisted member."""
from dataclasses import dataclass
from hashlib import sha256
import json,math
from .contracts import ContractError,canonical,require
from .native_plane_collection_view import NativeCollectionHeaderRequest,NativeCollectionHeaderView

MAX_MEMBER_BYTES=16*1024*1024
FLAGS=dict(client_member_integrity="FULL_MEMBER_SHA256_VERIFIED",
    raw_representation="EXACT_NATIVE_UINT16_ENDIAN_AXES_C_ORDER_UNCHANGED",
    array_writeable=False,physical_geometry="NOT_QUALIFIED",channel_role_mapping="NOT_RESOLVED",
    current_source_freshness="NOT_REVALIDATED",generic_binary_artifact_grant=False,
    working_image="NOT_CREATED",display_image="NOT_CREATED",preparation="NOT_RUN",
    mask_array_io="NOT_RUN",PSF="NOT_RUN",XY512="NOT_APPLIED",
    scientific_execution="NOT_RUN",scientific_qualification="NOT_RUN")

def check(condition,message,code="NATIVE_MEMBER_ARRAY_MISMATCH",status=409):
    require(condition,message,code=code,status=status)

@dataclass(frozen=True)
class NativeMemberArrayView:
    request_json:str
    header_json:str
    member_index:int
    payload:bytes
    max_member_bytes:int

    @classmethod
    def from_bytes(cls,*,header_request,header,member_index,payload,max_member_bytes):
        check(type(header_request) is NativeCollectionHeaderRequest
            and type(header) is NativeCollectionHeaderView,
            "Independent typed full collection request/header required.")
        request=NativeCollectionHeaderRequest.from_dict(header_request.to_dict())
        view=NativeCollectionHeaderView.from_dict(header.to_dict()).require_request(request)
        check(type(max_member_bytes) is int and 1<=max_member_bytes<=MAX_MEMBER_BYTES,
            "Explicit full immutable member byte capacity required.",
            code="NATIVE_MEMBER_ARRAY_CAPACITY_INVALID",status=400)
        members=view.to_dict()["report"]["members"]
        check(type(member_index) is int and 0<=member_index<len(members),
            "Explicit original member ordinal required.",status=400)
        member=members[member_index];storage=member["storage"]
        check(type(payload) is bytes,"Full immutable bytes required, never a mutable or partial buffer.")
        check(storage["size_bytes"]<=max_member_bytes and len(payload)<=max_member_bytes,
            "Full member exceeds explicit memory capacity.",code="NATIVE_MEMBER_ARRAY_CAPACITY_EXCEEDED",status=413)
        check(storage["dtype"] in {"<u2",">u2"} and storage["order"]=="C"
            and storage["representation"]=="NUMPY_ARRAY_C_ORDER_BYTES_NO_CAST"
            and type(storage["shape"]) is list and bool(storage["shape"])
            and all(type(n) is int and n>0 for n in storage["shape"])
            and len(storage["axes"])==len(storage["shape"])==len(set(storage["axes"])),
            "Original native uint16 endian/axes/shape/order required.")
        expected=math.prod(storage["shape"])*2
        check(expected==storage["size_bytes"]==len(payload)
            and sha256(payload).hexdigest()==storage["sha256"],
            "Full original member byte extent and independent SHA must match; no partial view.")
        return cls(request.data_json,view.data_json,member_index,payload,max_member_bytes)

    def validated(self):
        return type(self).from_bytes(
            header_request=NativeCollectionHeaderRequest.from_dict(json.loads(self.request_json)),
            header=NativeCollectionHeaderView.from_dict(json.loads(self.header_json)),
            member_index=self.member_index,payload=self.payload,max_member_bytes=self.max_member_bytes)

    def metadata(self):
        checked=self.validated();h=json.loads(checked.header_json);member=h["report"]["members"][checked.member_index]
        return dict(schema_version="native-member-array-view/1",
            namespace_id=h["namespace_id"],source_fingerprint=h["source_fingerprint"],
            environment_kind=h["environment_kind"],workspace_revision=h["workspace_revision"],
            artifact_id=h["artifact_id"],manifest_sha256=h["manifest_sha256"],content_sha256=h["content_sha256"],
            collection_plan_sha256=h["collection_plan_sha256"],task_spec_sha256=h["task_spec_sha256"],
            independent_header_sha256=sha256(checked.header_json.encode()).hexdigest(),
            independent_request_sha256=sha256(checked.request_json.encode()).hexdigest(),
            member_index=checked.member_index,storage=member["storage"],
            native_selector=member["plane_metadata"]["selector"],max_member_bytes=checked.max_member_bytes,**FLAGS)

    def array(self):
        checked=self.validated()
        storage=json.loads(checked.header_json)["report"]["members"][checked.member_index]["storage"]
        return _native_array(checked.payload,storage)

def _native_array(payload,storage):
    import numpy as np
    # Byte reinterpretation only: dtype/endian/order and all axes come from independent native storage.
    value=np.frombuffer(payload,dtype=np.dtype(storage["dtype"]),
        count=math.prod(storage["shape"]),offset=0).reshape(tuple(storage["shape"]),order=storage["order"])
    check(not value.flags.writeable and value.dtype.str==storage["dtype"]
        and value.tobytes(order="C")==payload,
        "Native read-only view changed byte representation.")
    return value
