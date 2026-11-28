"""One explicitly bounded complete persisted RAW_NATIVE member; no generic binary grant."""
from dataclasses import dataclass
from hashlib import sha256
import base64
import binascii
import json

from .contracts import ContractError, canonical, closed
from .native_plane_collection_view import NativeCollectionHeaderRequest, NativeCollectionHeaderView
from .native_member_array import NativeMemberArrayView, FLAGS as ARRAY_FLAGS

MAX_MEMBER_BYTES=2*1024*1024
MAX_VIEW_BYTES=4*1024*1024
FLAGS=ARRAY_FLAGS | dict(
    read_scope="ONE_COMPLETE_COMMITTED_RAW_NATIVE_MEMBER",
    array_delivery="EXPLICIT_UNTRANSFORMED_RAW_MEMBER_BYTES",
    raw_czi_io="NOT_RUN",native_decoder="NOT_RUN",app_scene_selector_binding="NOT_ESTABLISHED",
    server_member_integrity="FULL_MEMBER_HASH_VERIFIED_BEFORE_REPLY",
    client_full_member_integrity="FULL_MEMBER_SHA256_VERIFIED",
    transport_validation="EXTERNAL_AUTHENTICATED_CONTEXT_BOUND_READER_REQUIRED",
    metadata_dictionary_additions="NONE_FULL_RAW_MEMBER_DATA_ONLY")

def check(condition,message,code="NATIVE_COLLECTION_MEMBER_MISMATCH",status=409):
    from .contracts import require
    require(condition,message,code=code,status=status)

def bounded_json(text,limit):
    check(type(text) is str and len(text)<=limit,
        "Complete member JSON exceeds capacity.",code="NATIVE_COLLECTION_MEMBER_OUTPUT_LIMIT",status=413)
    try:
        check(len(text.encode("utf-8"))<=limit,"Complete UTF-8 member JSON exceeds capacity.",
            code="NATIVE_COLLECTION_MEMBER_OUTPUT_LIMIT",status=413)
        return json.loads(text)
    except ContractError:
        raise
    except (ValueError,TypeError,UnicodeError,RecursionError) as error:
        raise ContractError("NATIVE_COLLECTION_MEMBER_INVALID_JSON","Invalid complete member JSON.") from error

@dataclass(frozen=True)
class NativeCollectionMemberRequest:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        closed(value,{"schema_version","header_request","member_index","max_member_bytes","max_output_bytes"})
        check(value["schema_version"]=="native-collection-member-request/1",
            "Explicit complete native-member request required.",status=400)
        NativeCollectionHeaderRequest.from_dict(value["header_request"])
        for key,low,high in (("member_index",0,2**63-1),("max_member_bytes",1,MAX_MEMBER_BYTES),
                             ("max_output_bytes",1,MAX_VIEW_BYTES)):
            check(type(value[key]) is int and low<=value[key]<=high,
                "Exact explicit member/capacity required; no defaults or aliases.",
                code="NATIVE_COLLECTION_MEMBER_OPTIONS_INVALID",status=400)
        text=canonical(value)
        check(len(text.encode())<=65536,"Complete member request exceeds transport bound.",
            code="COMMAND_TOO_LARGE",status=413)
        return cls(text)

    def to_dict(self):
        return bounded_json(self.data_json,65536)

    @property
    def header(self):
        return NativeCollectionHeaderRequest.from_dict(self.to_dict()["header_request"])

def context(request,header):
    check(type(request) is NativeCollectionMemberRequest and type(header) is NativeCollectionHeaderView,
        "Independent typed original request and complete header required.")
    request=NativeCollectionMemberRequest.from_dict(request.to_dict())
    header=NativeCollectionHeaderView.from_dict(header.to_dict()).require_request(request.header)
    options=request.to_dict();h=header.to_dict();members=h["report"]["members"]
    check(options["member_index"]<len(members),"Member outside independent collection.",
        code="NATIVE_COLLECTION_MEMBER_NOT_FOUND",status=416)
    member=members[options["member_index"]]
    check(member["storage"]["size_bytes"]<=options["max_member_bytes"],
        "Complete member exceeds explicit full-response capacity; no partial success.",
        code="NATIVE_COLLECTION_MEMBER_LIMIT",status=413)
    return request,header,member

def metadata(request,header,member):
    o=request.to_dict();h=header.to_dict()
    return dict(schema_version="native-collection-member-view/1",
        namespace_id=h["namespace_id"],source_fingerprint=h["source_fingerprint"],
        environment_kind=h["environment_kind"],workspace_revision=h["workspace_revision"],
        artifact_id=h["artifact_id"],manifest_sha256=h["manifest_sha256"],
        content_sha256=h["content_sha256"],collection_plan_sha256=h["collection_plan_sha256"],
        task_spec_sha256=h["task_spec_sha256"],
        independent_header_sha256=sha256(header.data_json.encode()).hexdigest(),
        independent_request_sha256=sha256(request.header.data_json.encode()).hexdigest(),
        request_sha256=sha256(request.data_json.encode()).hexdigest(),
        member_index=o["member_index"],storage=member["storage"],
        native_selector=member["plane_metadata"]["selector"],
        byte_count=member["storage"]["size_bytes"],payload_sha256=member["storage"]["sha256"],
        max_member_bytes=o["max_member_bytes"],max_output_bytes=o["max_output_bytes"],**FLAGS)

def require_capacity(request,header,member):
    o=request.to_dict()
    # Exact minimum view size before reading bytes; base64 is ASCII and needs no JSON escaping.
    empty=metadata(request,header,member)|dict(bytes_base64="")
    count=len(canonical(empty).encode())+4*((member["storage"]["size_bytes"]+2)//3)
    check(count<=o["max_output_bytes"],"Complete member view exceeds explicit capacity.",
        code="NATIVE_COLLECTION_MEMBER_OUTPUT_LIMIT",status=413)

@dataclass(frozen=True)
class NativeCollectionMemberView:
    data_json: str

    def to_dict(self):
        return bounded_json(self.data_json,MAX_VIEW_BYTES)

    @classmethod
    def from_bytes(cls,*,request,header,payload):
        request,header,member=context(request,header)
        require_capacity(request,header,member)
        proof=NativeMemberArrayView.from_bytes(header_request=request.header,header=header,
            member_index=request.to_dict()["member_index"],payload=payload,
            max_member_bytes=request.to_dict()["max_member_bytes"])
        value=metadata(request,header,member)|dict(bytes_base64=base64.b64encode(proof.payload).decode("ascii"))
        text=canonical(value)
        check(len(text.encode())<=request.to_dict()["max_output_bytes"],
            "Complete member view exceeds explicit capacity.",
            code="NATIVE_COLLECTION_MEMBER_OUTPUT_LIMIT",status=413)
        return cls(text)

    @classmethod
    def from_dict(cls,value,*,request,header):
        request,header,member=context(request,header)
        require_capacity(request,header,member)
        check(type(value) is dict,"Closed complete-member reply required.")
        expected=metadata(request,header,member)
        closed(value,set(expected)|{"bytes_base64"})
        check(canonical({k:value[k] for k in expected})==canonical(expected),
            "Complete reply differs from independent request/header; no reply-derived anchors.")
        encoded=value["bytes_base64"]
        size=member["storage"]["size_bytes"];encoded_size=4*((size+2)//3)
        check(type(encoded) is str and len(encoded)==encoded_size,
            "Complete canonical base64 extent required.")
        try:payload=base64.b64decode(encoded.encode("ascii"),validate=True)
        except (ValueError,UnicodeError,binascii.Error) as error:
            raise ContractError("NATIVE_COLLECTION_MEMBER_BASE64_INVALID",
                "Canonical complete-member bytes required.") from error
        check(len(payload)==size and base64.b64encode(payload).decode("ascii")==encoded,
            "Full member length/base64 differs; no padding, clamping or repair.")
        checked=cls.from_bytes(request=request,header=header,payload=payload)
        check(canonical(value)==checked.data_json,"Complete view representation differs.")
        return checked

    def member_array(self,*,request,header):
        checked=type(self).from_dict(self.to_dict(),request=request,header=header)
        payload=base64.b64decode(checked.to_dict()["bytes_base64"].encode("ascii"),validate=True)
        return NativeMemberArrayView.from_bytes(header_request=request.header,header=header,
            member_index=request.to_dict()["member_index"],payload=payload,
            max_member_bytes=request.to_dict()["max_member_bytes"])

def read_native_collection_member(*,profile,registry,artifacts,artifact_id,request,workspace_revision):
    # Storage/SQL remain server-only dependencies; the client DTO closure stays pure.
    from .native_plane_collection_read import read_native_collection_header
    from .native_collection_byte_chunk import _read_member_range
    request=NativeCollectionMemberRequest.from_dict(request.to_dict())
    header=NativeCollectionHeaderView.from_dict(read_native_collection_header(
        profile=profile,registry=registry,artifacts=artifacts,artifact_id=artifact_id,
        request=request.header,workspace_revision=workspace_revision)).require_request(request.header)
    request,header,member=context(request,header)
    require_capacity(request,header,member)
    raw=_read_member_range(artifacts.root/"objects",header.to_dict()["manifest_sha256"],
        member["storage"],0,member["storage"]["size_bytes"],request.to_dict()["max_member_bytes"])
    return NativeCollectionMemberView.from_bytes(request=request,header=header,payload=raw).to_dict()
