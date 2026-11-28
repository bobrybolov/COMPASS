"""Observe actual CPU torch state_dict bytes without model load or inference."""
from hashlib import sha256
from collections import OrderedDict
import os
import sys

from .contracts import ContractError, require
from .model_tensor_manifest import TensorStateManifest, DTYPE_BYTES, compare_tensor_manifests

MAX_HASHED_BYTES = 2**63-1


def _limits(max_manifest_bytes, max_hashed_bytes, chunk_bytes):
    require(type(max_manifest_bytes) is int and 1 <= max_manifest_bytes <= 4194304
        and type(max_hashed_bytes) is int and 1 <= max_hashed_bytes <= MAX_HASHED_BYTES
        and type(chunk_bytes) is int and 1 <= chunk_bytes <= 8*1024*1024,
        "Explicit full manifest, two-pass byte budget and hash buffer are required.",
        code="MODEL_TENSOR_CAPTURE_CAPACITY", status=413)


def _control(cancel):
    try:
        value = cancel()
    except Exception as error:
        raise ContractError("MODEL_TENSOR_CONTROL_UNAVAILABLE",
            "Tensor observation control is unavailable.", status=503) from error
    require(type(value) is bool, "Tensor observation control must return bool.",
        code="MODEL_TENSOR_CONTROL_UNAVAILABLE", status=503)
    require(not value, "Tensor observation cancelled; no model admission.",
        code="MODEL_TENSOR_CAPTURE_CANCELLED", status=409)


def _state(module, torch, *, cancel):
    base = torch.nn.Module
    require(isinstance(module, base), "An actual torch module is required.",
        code="MODEL_TENSOR_OBJECT_UNSUPPORTED", status=409)
    # Inspect actual registrations directly; modules()/named_modules() are overridable.
    stack, seen = [(module, frozenset())], set()
    while stack:
        _control(cancel)
        child, ancestors = stack.pop()
        require(isinstance(child, base) and id(child) not in ancestors,
            "Cyclic or unsupported module registrations require qualification.",
            code="MODEL_TENSOR_EXPORT_UNSUPPORTED", status=409)
        if id(child) in seen:
            continue
        seen.add(id(child))
        require(len(seen) <= 65536, "Module registration traversal exceeds the structural bound.",
            code="MODEL_TENSOR_CAPTURE_CAPACITY", status=413)
        attrs = object.__getattribute__(child, "__dict__")
        exporters = ("state_dict", "_save_to_state_dict", "get_extra_state")
        require(all(name not in attrs and getattr(type(child), name, None) is getattr(base, name)
                    for name in exporters)
            and type(child).__getattribute__ is base.__getattribute__
            and type(child).__getattr__ is base.__getattr__,
            "Custom or instance-shadowed exports/attribute access require separate qualification.",
            code="MODEL_TENSOR_EXPORT_UNSUPPORTED", status=409)
        require(all(type(attrs.get(name)) in (dict, OrderedDict) and len(attrs[name]) == 0
                    for name in ("_state_dict_hooks", "_state_dict_pre_hooks"))
            and all(type(attrs.get(name)) is dict for name in ("_modules", "_parameters", "_buffers"))
            and type(attrs.get("_non_persistent_buffers_set")) is set,
            "Only stock unhooked module registrations are supported.",
            code="MODEL_TENSOR_EXPORT_UNSUPPORTED", status=409)
        next_ancestors = ancestors | {id(child)}
        stack.extend((value, next_ancestors) for value in attrs["_modules"].values() if value is not None)
    state = base.state_dict(module, prefix="", keep_vars=False)
    require(isinstance(state, dict) and 1 <= len(state) <= 65536,
        "Complete nonempty state_dict required.", code="MODEL_TENSOR_STATE_UNSUPPORTED", status=409)
    require(all(type(name) is str for name in state),
        "Exact string tensor keys required.", code="MODEL_TENSOR_STATE_UNSUPPORTED", status=409)
    return state

def _tensor_layout(value, torch):
    require(type(value) is torch.Tensor and value.device.type == "cpu",
        "Only actual plain CPU state tensors are supported; no device transfer.",
        code="MODEL_TENSOR_DEVICE_UNSUPPORTED", status=409)
    require(value.layout == torch.strided and not value.is_quantized
        and value.is_contiguous() and not value.is_conj() and not value.is_neg(),
        "Canonical dense contiguous tensor required; no implicit copy/cast.",
        code="MODEL_TENSOR_LAYOUT_UNSUPPORTED", status=409)
    dtype = str(value.dtype).removeprefix("torch.")
    require(dtype in DTYPE_BYTES, "Tensor dtype is unsupported; no casting.",
        code="MODEL_TENSOR_DTYPE_UNSUPPORTED", status=409)
    shape = list(value.shape)
    require(all(type(n) is int for n in shape), "Symbolic tensor shapes are unsupported.",
        code="MODEL_TENSOR_STATE_UNSUPPORTED", status=409)
    count = value.numel()*value.element_size()
    require(type(count) is int and count >= 0 and value.element_size() == DTYPE_BYTES[dtype],
        "Actual tensor byte representation differs.", code="MODEL_TENSOR_STATE_UNSUPPORTED", status=409)
    return dtype, shape, count


def _hash_tensor(value, torch, *, count, chunk_bytes, cancel):
    _control(cancel)
    digest = sha256()
    if count:
        # These view operations share storage. No .cpu/.to/.contiguous or float cast.
        # Flatten first because dtype-view requires dim>0, including scalar tensors.
        array = value.detach().view(-1).view(torch.uint8).numpy(force=False)
        buffer = memoryview(array).cast("B")
        require(len(buffer) == count, "Actual tensor byte length differs.",
            code="MODEL_TENSOR_STATE_UNSUPPORTED", status=409)
        for offset in range(0, count, chunk_bytes):
            _control(cancel)
            digest.update(buffer[offset:offset+chunk_bytes])
    _control(cancel)
    return digest.hexdigest()


def _observe_once(module, torch, *, max_manifest_bytes, max_hashed_bytes, chunk_bytes, cancel):
    _control(cancel)
    state = _state(module, torch, cancel=cancel)
    metadata = {name: _tensor_layout(value, torch) for name,value in state.items()}
    total = sum(row[2] for row in metadata.values())
    require(2*total <= max_hashed_bytes,
        "Two full tensor hash passes exceed the explicit budget; no partial manifest.",
        code="MODEL_TENSOR_CAPTURE_CAPACITY", status=413)
    entries = []
    for name in sorted(state):
        dtype, shape, count = metadata[name]
        entries.append(dict(name=name, shape=shape, dtype=dtype,
            byte_order="LITTLE_ENDIAN", layout="DENSE_C_ORDER", byte_count=count,
            bytes_sha256=_hash_tensor(state[name],torch,count=count,chunk_bytes=chunk_bytes,cancel=cancel)))
    return TensorStateManifest.from_entries(entries,max_manifest_bytes=max_manifest_bytes), total


class TorchStateCapture:
    """In-process observed-object binding; deliberately neither serializable nor a load receipt."""
    def __init__(self, module, manifest, logical_bytes, torch_version, limits):
        self._model = module
        self._pid = os.getpid()
        self._manifest = manifest
        self._logical_tensor_bytes = logical_bytes
        self._torch_version = torch_version
        self._limits = limits

    @property
    def manifest(self):
        return self._manifest

    @property
    def logical_tensor_bytes(self):
        return self._logical_tensor_bytes

    @property
    def torch_version(self):
        return self._torch_version

    def __reduce_ex__(self, protocol):
        raise TypeError("TorchStateCapture requires a fresh actual-object capture in each process.")

    def close(self):
        self._model = None

    def require_current_model(self, module, *, cancel):
        require(self._model is not None and self._pid == os.getpid() and module is self._model,
            "Actual observed module/process changed or capture is closed.",
            code="MODEL_OBJECT_CHANGED", status=409)
        current = capture_torch_cpu_state(module, cancel=cancel, **self._limits)
        result = compare_tensor_manifests(expected=self.manifest, observed=current.manifest)
        current.close()
        require(result["status"] == "DECLARED_MANIFESTS_MATCH",
            "Actual bound module tensors changed since capture.",
            code="MODEL_LOAD_MISMATCH", status=409)
        return result

    def observation(self):
        return dict(schema_version="torch-cpu-state-observation/1",
            tensor_digest=self.manifest.canonical_tensor_digest,
            digest_convention=self.manifest.to_dict()["digest_convention"],
            tensor_count=len(self.manifest.to_dict()["tensors"]),
            logical_tensor_bytes=self.logical_tensor_bytes,
            bytes_hashed=2*self.logical_tensor_bytes, hash_passes=2,
            torch_version=self.torch_version, device="cpu",
            scope="PARAMETERS_AND_PERSISTENT_BUFFERS_OF_STATE_DICT",
            consistency="TWO_EQUAL_OBSERVATIONS_NOT_ATOMIC_SNAPSHOT",
            freshness="HISTORICAL_CAPTURE_REQUIRES_RECHECK_BEFORE_USE",
            object_binding="IN_PROCESS_STRONG_REFERENCE_ONLY",
            binding_state=("CLOSED" if self._model is None else
                "OTHER_PROCESS" if self._pid != os.getpid() else "OBSERVED_OBJECT_REFERENCE"),
            checkpoint_load="NOT_ESTABLISHED", forward="NOT_RUN_BY_THIS_HELPER",
            runtime_lock_qualification="NOT_ESTABLISHED", inference_admission="NOT_GRANTED",
            scientific_qualification="NOT_RUN")


def capture_torch_cpu_state(module, *, max_manifest_bytes, max_hashed_bytes, chunk_bytes, cancel):
    _limits(max_manifest_bytes,max_hashed_bytes,chunk_bytes)
    require(callable(cancel), "Explicit tensor observation control required.")
    _control(cancel)
    require(sys.byteorder == "little", "Canonical tensor byte encoding is unsupported on this host.",
        code="MODEL_TENSOR_ENCODING_UNSUPPORTED", status=409)
    try:
        import torch
    except ImportError as error:
        raise ContractError("MODEL_RUNTIME_UNAVAILABLE",
            "Qualified torch runtime is unavailable; no installation or fallback.", status=409) from error
    limits = dict(max_manifest_bytes=max_manifest_bytes,max_hashed_bytes=max_hashed_bytes,chunk_bytes=chunk_bytes)
    first, count = _observe_once(module,torch,cancel=cancel,**limits)
    second, second_count = _observe_once(module,torch,cancel=cancel,**limits)
    require(count == second_count and first.canonical_tensor_digest == second.canonical_tensor_digest,
        "Module state changed across complete observations; no stable capture.",
        code="MODEL_TENSOR_STATE_CHANGED", status=409)
    _control(cancel)
    return TorchStateCapture(module,second,count,torch.__version__,limits)
