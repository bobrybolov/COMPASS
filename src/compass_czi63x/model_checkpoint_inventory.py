"""T13 checkpoint tensor inventory; no model constructor, target load or inference admission.

Requires a registered bounded owned process and independently pinned model input.
Only plain CPU contiguous tensors from a weights-only private-mapped ZIP are observed.
"""
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
import json
import mmap
from pathlib import PurePosixPath
import sys
import zipfile

from .contracts import ContractError,canonical,closed,require
from .model_checkpoint_bytes import CheckpointByteRequest,checkpoint_byte_lease
from .model_tensor_capture import _tensor_layout,_hash_tensor,_control
from .model_tensor_manifest import TensorStateManifest

PROFILE="CPU_WEIGHTS_ONLY_MMAP_PRIVATE_ZIP_LITTLE_V1"
STRIDED_FLOAT32_PROFILE="CPU_WEIGHTS_ONLY_MMAP_PRIVATE_STRIDED_F32_CANONICAL_C_V1"
SERIALIZATION_GLOBAL_NAMES=tuple(['builtins.ArithmeticError', 'builtins.AssertionError', 'builtins.AttributeError', 'builtins.BaseException', 'builtins.BaseExceptionGroup', 'builtins.BlockingIOError', 'builtins.BrokenPipeError', 'builtins.BufferError', 'builtins.BytesWarning', 'builtins.ChildProcessError', 'builtins.ConnectionAbortedError', 'builtins.ConnectionError', 'builtins.ConnectionRefusedError', 'builtins.ConnectionResetError', 'builtins.DeprecationWarning', 'builtins.EOFError', 'builtins.EncodingWarning', 'builtins.Exception', 'builtins.ExceptionGroup', 'builtins.FileExistsError', 'builtins.FileNotFoundError', 'builtins.FloatingPointError', 'builtins.FutureWarning', 'builtins.GeneratorExit', 'builtins.ImportError', 'builtins.ImportWarning', 'builtins.IndentationError', 'builtins.IndexError', 'builtins.InterruptedError', 'builtins.IsADirectoryError', 'builtins.KeyError', 'builtins.KeyboardInterrupt', 'builtins.LookupError', 'builtins.MemoryError', 'builtins.ModuleNotFoundError', 'builtins.NameError', 'builtins.NotADirectoryError', 'builtins.NotImplementedError', 'builtins.OSError', 'builtins.OverflowError', 'builtins.PendingDeprecationWarning', 'builtins.PermissionError', 'builtins.ProcessLookupError', 'builtins.RecursionError', 'builtins.ReferenceError', 'builtins.ResourceWarning', 'builtins.RuntimeError', 'builtins.RuntimeWarning', 'builtins.StopAsyncIteration', 'builtins.StopIteration', 'builtins.SyntaxError', 'builtins.SyntaxWarning', 'builtins.SystemError', 'builtins.SystemExit', 'builtins.TabError', 'builtins.TimeoutError', 'builtins.TypeError', 'builtins.UnboundLocalError', 'builtins.UnicodeDecodeError', 'builtins.UnicodeEncodeError', 'builtins.UnicodeError', 'builtins.UnicodeTranslateError', 'builtins.UnicodeWarning', 'builtins.UserWarning', 'builtins.ValueError', 'builtins.Warning', 'builtins.ZeroDivisionError', 'torch.distributed._mesh_layout._FlatLayout', 'torch.distributed._mesh_layout._MeshLayout', 'torch.nested._internal.nested_tensor.NestedTensor', 'torch.nested._internal.nested_tensor._rebuild_njt', 'traceback.FrameSummary', 'traceback.StackSummary'])

def _serialization_policy(torch):
    # Audited stock Python3.12.15/Torch2.14.0+cpu registrations; no implicit default
    # and no add/clear_safe_globals. Unknown additions or missing identities fail.
    observed=torch.serialization.get_safe_globals()
    expected=[]
    for name in SERIALIZATION_GLOBAL_NAMES:
        module_name,_,attribute=name.rpartition(".")
        module=sys.modules.get(module_name)
        expected.append(None if module is None else vars(module).get(attribute))
    require(str(torch.__version__)=="2.14.0+cpu" and sys.version_info[:3]==(3,12,15)
        and all(value is not None for value in expected)
        and type(observed) is list and len(observed)==len(expected)
        and all(any(value is item for item in observed) for value in expected),
        "Serialization globals differ from the explicit stock runtime profile.",
        code="MODEL_CHECKPOINT_SERIALIZATION_POLICY",status=409)
    return dict(profile="STOCK_PY31215_TORCH214CPU_GLOBALS_1",
        global_names=list(SERIALIZATION_GLOBAL_NAMES),
        names_sha256=sha256(canonical(list(SERIALIZATION_GLOBAL_NAMES)).encode()).hexdigest())


@dataclass(frozen=True)
class CheckpointTensorInventoryRequest:
    data_json: str

    @classmethod
    def from_dict(cls,value):
        closed(value,{"schema_version","checkpoint_request","loader_profile","expected_torch_version",
            "max_manifest_bytes","max_tensor_hashed_bytes","tensor_chunk_bytes",
            "max_container_members","max_output_bytes"})
        require(value["schema_version"]=="checkpoint-tensor-inventory-request/1"
            and value["loader_profile"] in (PROFILE,STRIDED_FLOAT32_PROFILE),
            "An explicit supported checkpoint inventory profile is required.")
        CheckpointByteRequest.from_dict(value["checkpoint_request"])
        version=value["expected_torch_version"]
        require(type(version) is str and 1<=len(version)<=64 and version.isascii()
            and all(c.isalnum() or c in ".+-" for c in version),
            "Exact independently pinned Torch version required; no fallback.")
        for key,low,high in (("max_manifest_bytes",1,4194304),
                ("max_tensor_hashed_bytes",1,2**63-1),("tensor_chunk_bytes",1,8*1024*1024),
                ("max_container_members",1,65536),("max_output_bytes",1,8*1024*1024)):
            require(type(value[key]) is int and low<=value[key]<=high,
                "All complete inventory capacities are explicit exact integers.",
                code="MODEL_CHECKPOINT_INVENTORY_CAPACITY",status=413)
        require(value["loader_profile"]!=STRIDED_FLOAT32_PROFILE or value["tensor_chunk_bytes"]>=4,
            "Explicit float32 buffer must contain one whole element.",
            code="MODEL_CHECKPOINT_INVENTORY_CAPACITY",status=413)
        text=canonical(value)
        require(len(text.encode())<=65536,"Inventory request exceeds its explicit transport bound.",
            code="MODEL_CHECKPOINT_INVENTORY_CAPACITY",status=413)
        return cls(text)

    def to_dict(self):
        require(type(self.data_json) is str and len(self.data_json)<=65536,
            "Complete bounded request required.",code="MODEL_CHECKPOINT_INVENTORY_CAPACITY",status=413)
        try:size=len(self.data_json.encode("utf-8"))
        except UnicodeError as error:
            raise ContractError("MODEL_CHECKPOINT_INVENTORY_INVALID","Request encoding is invalid.") from error
        require(size<=65536,"Complete UTF-8 request exceeds capacity.",
            code="MODEL_CHECKPOINT_INVENTORY_CAPACITY",status=413)
        try:return json.loads(self.data_json)
        except (ValueError,TypeError,RecursionError) as error:
            raise ContractError("MODEL_CHECKPOINT_INVENTORY_INVALID","Inventory request is invalid.") from error

def _container(lease,options):
    # No extraction; all storage must be inside the already byte-verified input.
    value=options["checkpoint_request"]
    try:
        with zipfile.ZipFile(lease.handle) as archive:
            infos=archive.infolist()
            require(1<=len(infos)<=options["max_container_members"],
                "Checkpoint container count exceeds capacity.",
                code="MODEL_CHECKPOINT_INVENTORY_CAPACITY",status=413)
            names=[info.filename for info in infos]
            require(len(set(names))==len(names),"Duplicate container members are unsupported.",
                code="MODEL_CHECKPOINT_CONTAINER_UNSUPPORTED",status=409)
            roots=set()
            for info in infos:
                path=PurePosixPath(info.filename)
                require(not path.is_absolute() and "\\" not in info.filename
                    and all(part not in {"",".",".."} for part in info.filename.split("/"))
                    and len(path.parts)>=2 and not info.is_dir()
                    and info.compress_type==zipfile.ZIP_STORED and not info.flag_bits&1,
                    "Only explicit uncompressed relative checkpoint members are supported.",
                    code="MODEL_CHECKPOINT_CONTAINER_UNSUPPORTED",status=409)
                roots.add(path.parts[0])
            require(len(roots)==1 and sum(info.file_size for info in infos)<=value["max_file_bytes"],
                "Single bounded checkpoint archive root required.",
                code="MODEL_CHECKPOINT_CONTAINER_UNSUPPORTED",status=409)
            prefix=next(iter(roots))+"/"
            require(prefix+"data.pkl" in names and prefix+"byteorder" in names,
                "Explicit tensor archive and byte order required; no format fallback.",
                code="MODEL_CHECKPOINT_CONTAINER_UNSUPPORTED",status=409)
            order=archive.getinfo(prefix+"byteorder")
            require(order.file_size==6 and archive.read(order)==b"little" and sys.byteorder=="little",
                "Explicit little-endian checkpoint required; no encoding fallback.",
                code="MODEL_CHECKPOINT_CONTAINER_UNSUPPORTED",status=409)
            return dict(container_members=len(infos),uncompressed_bytes=sum(x.file_size for x in infos),
                byte_order="LITTLE_ENDIAN",compression="ZIP_STORED")
    except (zipfile.BadZipFile,zipfile.LargeZipFile,OSError) as error:
        raise ContractError("MODEL_CHECKPOINT_CONTAINER_UNSUPPORTED",
            "Checkpoint container cannot be inspected; no fallback.",status=409) from error

def _observe(state,torch,options,cancel):
    _control(cancel)
    require(type(state) in (dict,OrderedDict) and 1<=len(state)<=65536,
        "Only a complete plain tensor state mapping is supported.",
        code="MODEL_CHECKPOINT_STATE_UNSUPPORTED",status=409)
    require(all(type(name) is str for name in state),
        "Exact tensor names required; no prefix rewriting.",
        code="MODEL_CHECKPOINT_STATE_UNSUPPORTED",status=409)
    metadata={};strided_names=set()
    profile=options["loader_profile"]
    for name,value in state.items():
        try:metadata[name]=_tensor_layout(value,torch)
        except ContractError as error:
            if error.code!="MODEL_TENSOR_LAYOUT_UNSUPPORTED" or profile!=STRIDED_FLOAT32_PROFILE:
                raise
            from .model_tensor_hash_strided import strided_float32_layout
            metadata[name]=strided_float32_layout(value,torch)
            strided_names.add(name)
    total=sum(row[2] for row in metadata.values())
    require(2*total<=options["max_tensor_hashed_bytes"],
        "Two full tensor hash passes exceed capacity; no partial inventory.",
        code="MODEL_CHECKPOINT_INVENTORY_CAPACITY",status=413)
    rows=[];layouts=[];max_strided_buffer=0
    for name in sorted(state):
        dtype,shape,count=metadata[name]
        value=state[name]
        if name in strided_names:
            from .model_tensor_hash_strided import hash_strided_float32
            value_sha,buffer_bytes=hash_strided_float32(value,torch,count=count,
                chunk_bytes=options["tensor_chunk_bytes"],cancel=cancel)
            max_strided_buffer=max(max_strided_buffer,buffer_bytes)
        else:
            value_sha=_hash_tensor(value,torch,count=count,
                chunk_bytes=options["tensor_chunk_bytes"],cancel=cancel)
        rows.append(dict(name=name,shape=shape,dtype=dtype,byte_order="LITTLE_ENDIAN",
            layout="DENSE_C_ORDER",byte_count=count,bytes_sha256=value_sha))
        layouts.append(dict(name=name,strides_elements=list(value.stride()),
            storage_offset_elements=value.storage_offset(),contiguous=value.is_contiguous(),
            canonicalization="BOUNDED_READONLY_F32_BIT_BUFFER" if name in strided_names
                else "EXISTING_ZERO_COPY_CONTIGUOUS_BYTE_VIEW"))
    manifest=TensorStateManifest.from_entries(rows,max_manifest_bytes=options["max_manifest_bytes"])
    # state_dict version annotations are retained separately, never interpreted as a loader proof.
    attrs=vars(state) if type(state) is OrderedDict else {}
    require(set(attrs)<= {"_metadata"},"Unexpected checkpoint mapping attributes are unsupported.",
        code="MODEL_CHECKPOINT_STATE_UNSUPPORTED",status=409)
    annotations=attrs.get("_metadata",None)
    if annotations is not None:
        require(type(annotations) in (dict,OrderedDict)
            and all(type(k) is str and type(v) is dict and set(v)=={"version"}
                and type(v["version"]) is int for k,v in annotations.items()),
            "Unqualified checkpoint version annotations are unsupported.",
            code="MODEL_CHECKPOINT_STATE_UNSUPPORTED",status=409)
    encoded=canonical(annotations)
    require(len(encoded.encode())<=options["max_manifest_bytes"],
        "Complete checkpoint annotation capacity exceeded.",
        code="MODEL_CHECKPOINT_INVENTORY_CAPACITY",status=413)
    return manifest,total,encoded,dict(tensors=layouts,
        max_observed_strided_hash_chunk_bytes=max_strided_buffer)

def inspect_checkpoint_tensors(request,*,cancel):
    """Return historical checkpoint declarations, never an actual loaded model handle."""
    request=CheckpointTensorInventoryRequest.from_dict(request.to_dict())
    options=request.to_dict()
    require(callable(cancel),"Explicit current control observer required.")
    _control(cancel)
    state=None
    with checkpoint_byte_lease(CheckpointByteRequest.from_dict(options["checkpoint_request"]),
                               cancel=cancel) as lease:
        container=_container(lease,options)
        _control(cancel)
        try:
            import torch
        except ImportError as error:
            raise ContractError("MODEL_RUNTIME_UNAVAILABLE","Pinned Torch runtime unavailable.",status=409) from error
        require(str(torch.__version__)==options["expected_torch_version"],
            "Actual Torch version differs from independently pinned runtime.",
            code="MODEL_RUNTIME_MISMATCH",status=409)
        serialization_policy=_serialization_policy(torch)
        if options["loader_profile"]==STRIDED_FLOAT32_PROFILE:
            import numpy as np
            require(np.__version__=="2.5.3","Explicit NumPy runtime profile differs.",
                code="MODEL_RUNTIME_MISMATCH",status=409)
        try:
            with torch.serialization.set_default_mmap_options(mmap.MAP_PRIVATE):
                state=torch.load(lease.resolved_path,map_location=torch.device("cpu"),
                    weights_only=True,mmap=True)
            _control(cancel)
            _serialization_policy(torch)
            first,count,annotations,first_layouts=_observe(state,torch,options,cancel)
            second,second_count,second_annotations,second_layouts=_observe(state,torch,options,cancel)
            require(count==second_count and first.data_json==second.data_json
                and annotations==second_annotations and first_layouts==second_layouts,
                "Checkpoint tensor inventory changed across full observations.",
                code="MODEL_TENSOR_STATE_CHANGED",status=409)
            _control(cancel)
        except ContractError:
            raise
        except Exception as error:
            raise ContractError("MODEL_CHECKPOINT_DESERIALIZATION_FAILED",
                "Weights-only CPU inventory failed; no unsafe or format fallback.",status=409) from error
        finally:
            state=None
    _serialization_policy(torch)
    byte_observation=lease.completed_observation()
    result=dict(schema_version="checkpoint-tensor-inventory-observation/1",
        request_sha256=sha256(request.data_json.encode()).hexdigest(),
        loader_profile=options["loader_profile"],torch_version=str(torch.__version__),
        map_location="CPU",weights_only=True,mmap_mode="MAP_PRIVATE",
        container=container,checkpoint_bytes=byte_observation,serialization_policy=serialization_policy,
        tensor_manifest=second.to_dict(),canonical_tensor_digest=second.canonical_tensor_digest,
        tensor_count=len(second.to_dict()["tensors"]),logical_tensor_bytes=count,
        tensor_bytes_hashed=2*count,tensor_hash_passes=2,
        state_dict_version_annotations=json.loads(second_annotations),
        version_annotation_interpretation="NOT_QUALIFIED",
        status="CHECKPOINT_TENSORS_OBSERVED_NOT_MODEL_LOADED",
        architecture_expectation="NOT_ESTABLISHED",actual_model_object="NOT_CONSTRUCTED",
        strict_target_loader="NOT_ESTABLISHED",target_fine_tune="NOT_ESTABLISHED",
        route_profile_grid_lineage="NOT_ESTABLISHED",forward="NOT_RUN",
        inference_admission="NOT_GRANTED",scientific_qualification="NOT_RUN",
        current_file_freshness="HISTORICAL_BEFORE_AFTER_HASHES_NOT_ATOMIC_WITH_FUTURE_USE",
        mapped_storage_release="OWNED_PROCESS_EXIT_REQUIRED")
    if options["loader_profile"]==STRIDED_FLOAT32_PROFILE:
        result.update(schema_version="checkpoint-tensor-inventory-observation/2",
            numpy_version=np.__version__,observed_layouts=second_layouts,
            hash_representation="CANONICAL_LOGICAL_C_ORDER_BITS_WITH_EXPLICIT_BOUNDED_STRIDED_BUFFER",
            tensor_mutation="NOT_PERFORMED",buffer_metric="OBSERVED_HASH_CHUNK_NOT_PROCESS_RSS")
    require(len(canonical(result).encode())<=options["max_output_bytes"],
        "Complete observation exceeds output capacity; no truncation.",
        code="MODEL_CHECKPOINT_INVENTORY_CAPACITY",status=413)
    _control(cancel)
    return result
