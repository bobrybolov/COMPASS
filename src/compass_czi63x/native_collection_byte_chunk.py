"""Bounded persisted RAW_NATIVE byte ranges; no CZI, decoder, transforms or physical grant."""
from dataclasses import dataclass
from hashlib import sha256
import base64,binascii,json,os,stat
from .contracts import ContractError,canonical,closed,require
from .native_plane_collection_view import NativeCollectionHeaderRequest,NativeCollectionHeaderView

MAX_CHUNK_BYTES=65536
MAX_MEMBER_BYTES=16*1024*1024
MAX_VIEW_BYTES=1024*1024
FLAGS=dict(read_scope="COMMITTED_RAW_NATIVE_MEMBER_BYTE_RANGE",
    array_delivery="EXPLICIT_UNTRANSFORMED_RAW_MEMBER_BYTES",
    server_member_integrity="FULL_MEMBER_HASH_VERIFIED_BEFORE_REPLY",
    client_full_member_integrity="NOT_VERIFIED_BY_PARTIAL_RANGE",
    generic_binary_artifact_grant=False,physical_geometry="NOT_QUALIFIED",
    app_scene_selector_binding="NOT_ESTABLISHED",channel_role_mapping="NOT_RESOLVED",
    raw_czi_io="NOT_RUN",native_decoder="NOT_RUN",mask_array_io="NOT_RUN",
    preparation="NOT_RUN",scientific_execution="NOT_RUN",scientific_qualification="NOT_RUN",
    current_source_freshness="NOT_REVALIDATED",metadata_dictionary_additions="NONE_IMAGE_DESCRIPTOR_ONLY")

def check(condition,message,code="NATIVE_COLLECTION_CHUNK_MISMATCH",status=409):
    require(condition,message,code=code,status=status)

@dataclass(frozen=True)
class NativeCollectionByteChunkRequest:
    data_json:str
    @classmethod
    def from_dict(cls,value):
        closed(value,{"schema_version","header_request","member_index","byte_offset","byte_count",
                      "max_member_bytes","max_output_bytes"})
        check(value["schema_version"]=="native-collection-byte-chunk-request/1",
              "Explicit native collection byte request required.",status=400)
        NativeCollectionHeaderRequest.from_dict(value["header_request"])
        for key,low,high in [("member_index",0,2**63-1),("byte_offset",0,2**63-1),
            ("byte_count",1,MAX_CHUNK_BYTES),("max_member_bytes",1,MAX_MEMBER_BYTES),
            ("max_output_bytes",1,MAX_VIEW_BYTES)]:
            check(type(value[key]) is int and low<=value[key]<=high,
                  "Explicit bounded byte range and capacities required.",
                  code="NATIVE_COLLECTION_CHUNK_OPTIONS_INVALID",status=400)
        text=canonical(value)
        check(len(text.encode())<=65536,"Complete byte request exceeds transport capacity.",
              code="COMMAND_TOO_LARGE",status=413)
        return cls(text)
    def to_dict(self):return json.loads(self.data_json)
    @property
    def header(self):return NativeCollectionHeaderRequest.from_dict(self.to_dict()["header_request"])

def _context(request,header):
    request=NativeCollectionByteChunkRequest.from_dict(request.to_dict())
    header=NativeCollectionHeaderView.from_dict(header.to_dict()).require_request(request.header)
    options=request.to_dict();h=header.to_dict()
    members=h["report"]["members"]
    check(options["member_index"]<len(members),"Explicit member ordinal is outside the original collection.",
          code="NATIVE_COLLECTION_CHUNK_MEMBER_NOT_FOUND",status=416)
    member=members[options["member_index"]];storage=member["storage"]
    check(storage["size_bytes"]<=options["max_member_bytes"],
          "Full member exceeds explicit read budget; no partial integrity claim.",
          code="NATIVE_COLLECTION_CHUNK_MEMBER_LIMIT",status=413)
    check(options["byte_offset"]+options["byte_count"]<=storage["size_bytes"],
          "Byte range exceeds full member; no truncation or clamping.",
          code="NATIVE_COLLECTION_CHUNK_RANGE_INVALID",status=416)
    return options,h,member

def _metadata(options,h,member):
    return dict(schema_version="native-collection-byte-chunk-view/1",
        namespace_id=h["namespace_id"],source_fingerprint=h["source_fingerprint"],
        environment_kind=h["environment_kind"],workspace_revision=h["workspace_revision"],
        artifact_id=h["artifact_id"],manifest_sha256=h["manifest_sha256"],
        content_sha256=h["content_sha256"],collection_plan_sha256=h["collection_plan_sha256"],
        task_spec_sha256=h["task_spec_sha256"],header_sha256=sha256(canonical(h).encode()).hexdigest(),
        request_sha256=sha256(canonical(options).encode()).hexdigest(),
        member_index=options["member_index"],native_selector=member["plane_metadata"]["selector"],
        storage=member["storage"],byte_offset=options["byte_offset"],byte_count=options["byte_count"],
        max_member_bytes=options["max_member_bytes"],max_output_bytes=options["max_output_bytes"],**FLAGS)

@dataclass(frozen=True)
class NativeCollectionByteChunkView:
    data_json:str
    def to_dict(self):return json.loads(self.data_json)
    @classmethod
    def from_dict(cls,value,*,request,header):
        options,h,member=_context(request,header)
        check(type(value) is dict,"Closed byte reply required.")
        try:text=canonical(value)
        except (TypeError,ValueError) as error:
            raise ContractError("NATIVE_COLLECTION_CHUNK_INVALID_REPLY","Finite JSON reply required.") from error
        check(len(text.encode())<=options["max_output_bytes"],"Complete byte reply exceeds capacity.",
              code="NATIVE_COLLECTION_CHUNK_OUTPUT_LIMIT",status=413)
        expected=_metadata(options,h,member)
        closed(value,set(expected)|{"bytes_base64","chunk_sha256"})
        check(canonical({k:value[k] for k in expected})==canonical(expected),
              "Byte reply differs from independent request/header; no reply-derived anchors.")
        encoded=value["bytes_base64"]
        check(type(encoded) is str,"Canonical base64 payload required.")
        try:raw=base64.b64decode(encoded.encode("ascii"),validate=True)
        except (ValueError,UnicodeError,binascii.Error) as error:
            raise ContractError("NATIVE_COLLECTION_CHUNK_BASE64_INVALID","Canonical base64 payload required.") from error
        check(base64.b64encode(raw).decode("ascii")==encoded and len(raw)==options["byte_count"]
              and sha256(raw).hexdigest()==value["chunk_sha256"],
              "Byte count/base64/chunk digest differs.")
        return cls(text)

def _read_member_range(objects,manifest,storage,offset,count,max_member_bytes):
    handles=[];payload=bytearray()
    try:
        directory_flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
        objects_fd=os.open(objects,directory_flags);handles.append(objects_fd)
        directory_fd=os.open(manifest,directory_flags,dir_fd=objects_fd);handles.append(directory_fd)
        fd=os.open(storage["filename"],os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK,
                   dir_fd=directory_fd);handles.append(fd)
        before=os.fstat(fd)
        check(stat.S_ISREG(before.st_mode) and before.st_uid==os.getuid()
              and before.st_nlink==1 and not before.st_mode&0o077,
              "Private regular single-link raw payload required.",
              code="NATIVE_COLLECTION_CHUNK_PAYLOAD_UNAVAILABLE")
        check(before.st_size==storage["size_bytes"] and before.st_size<=max_member_bytes,
              "Full raw member size differs.",code="NATIVE_COLLECTION_CHUNK_INTEGRITY_MISMATCH")
        digest=sha256();position=0
        while True:
            block=os.read(fd,min(1024*1024,max_member_bytes-position+1))
            if not block:break
            end=position+len(block)
            check(end<=before.st_size,"Raw member grew during read.",
                  code="NATIVE_COLLECTION_CHUNK_INTEGRITY_MISMATCH")
            digest.update(block)
            start_in=max(offset-position,0);end_in=min(offset+count-position,len(block))
            if end_in>start_in:payload.extend(block[start_in:end_in])
            position=end
        after=os.fstat(fd)
        fields=("st_dev","st_ino","st_mode","st_uid","st_nlink","st_size","st_mtime_ns","st_ctime_ns")
        check(all(getattr(before,k)==getattr(after,k) for k in fields)
              and position==before.st_size and len(payload)==count
              and digest.hexdigest()==storage["sha256"],
              "Raw member bytes or identity differ from committed inventory.",
              code="NATIVE_COLLECTION_CHUNK_INTEGRITY_MISMATCH")
        return bytes(payload)
    except OSError as error:
        raise ContractError("NATIVE_COLLECTION_CHUNK_PAYLOAD_UNAVAILABLE",
                            "Private recorded raw payload unavailable; no decoder fallback.",status=409) from error
    finally:
        for fd in reversed(handles):os.close(fd)

def read_native_collection_byte_chunk(*,profile,registry,artifacts,artifact_id,request,workspace_revision):
    # Server storage reader is not a dependency of the client DTO validators.
    from .native_plane_collection_read import read_native_collection_header
    request=NativeCollectionByteChunkRequest.from_dict(request.to_dict())
    header=NativeCollectionHeaderView.from_dict(read_native_collection_header(
        profile=profile,registry=registry,artifacts=artifacts,artifact_id=artifact_id,
        request=request.header,workspace_revision=workspace_revision)).require_request(request.header)
    options,h,member=_context(request,header)
    preview=_metadata(options,h,member)|dict(bytes_base64="A"*(4*((options["byte_count"]+2)//3)),chunk_sha256="0"*64)
    check(len(canonical(preview).encode())<=options["max_output_bytes"],"Complete byte reply exceeds capacity.",
          code="NATIVE_COLLECTION_CHUNK_OUTPUT_LIMIT",status=413)
    raw=_read_member_range(artifacts.root/"objects",h["manifest_sha256"],member["storage"],
        options["byte_offset"],options["byte_count"],options["max_member_bytes"])
    value=_metadata(options,h,member)|dict(bytes_base64=base64.b64encode(raw).decode("ascii"),
                                         chunk_sha256=sha256(raw).hexdigest())
    return NativeCollectionByteChunkView.from_dict(value,request=request,header=header).to_dict()
