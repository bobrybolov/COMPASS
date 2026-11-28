"""Explicit bit-preserving C-order hash for strided CPU float32; no tensor mutation."""
from hashlib import sha256
import sys
from .contracts import require
from .model_tensor_capture import _control

def strided_float32_layout(value,torch):
    require(type(value) is torch.Tensor and value.device.type=="cpu"
        and value.layout==torch.strided and value.dtype==torch.float32
        and not value.is_quantized and not value.is_conj() and not value.is_neg()
        and sys.byteorder=="little",
        "Only explicit plain little-endian CPU float32 strides are qualified by this hash profile.",
        code="MODEL_TENSOR_LAYOUT_UNSUPPORTED",status=409)
    shape=list(value.shape);strides=list(value.stride())
    require(len(shape)<=16 and all(type(n) is int and 0<=n<=2147483647 for n in shape)
        and len(strides)==len(shape) and all(type(n) is int and n>=0 for n in strides),
        "Concrete bounded shape and nonnegative strides required.",
        code="MODEL_TENSOR_LAYOUT_UNSUPPORTED",status=409)
    return "float32",shape,value.numel()*4

def hash_strided_float32(value,torch,*,count,chunk_bytes,cancel):
    """Canonical logical bits only. Caller owns explicit total-byte/time/process limits."""
    _control(cancel)
    require(type(chunk_bytes) is int and 4<=chunk_bytes<=8*1024*1024,
        "Explicit float32 hash buffer must contain at least one complete element.",
        code="MODEL_TENSOR_CAPTURE_CAPACITY",status=413)
    _,shape,actual=strided_float32_layout(value,torch)
    require(type(count) is int and count==actual,"Actual logical extent differs.",
        code="MODEL_TENSOR_STATE_UNSUPPORTED",status=409)
    import numpy as np
    require(np.__version__=="2.5.3","Explicit NumPy runtime profile differs.",
        code="MODEL_RUNTIME_MISMATCH",status=409)
    digest=sha256();completed=maximum=0
    if count:
        array=value.detach().numpy(force=False)
        require(list(array.shape)==shape and array.dtype.str=="<f4"
            and tuple(array.strides)==tuple(4*n for n in value.stride())
            and array.__array_interface__["data"][0]==value.data_ptr(),
            "Exact zero-copy CPU view required; no copy/cast fallback.",
            code="MODEL_TENSOR_LAYOUT_UNSUPPORTED",status=409)
        # Same-width unsigned reinterpretation preserves NaN payloads and signed zero.
        bits=array.view(np.dtype("<u4"))
        require(bits.shape==array.shape and bits.strides==array.strides
            and bits.__array_interface__["data"][0]==array.__array_interface__["data"][0],
            "Bit view changed storage, shape or strides.",
            code="MODEL_TENSOR_LAYOUT_UNSUPPORTED",status=409)
        bits.flags.writeable=False
        # Buffering is explicit, bounded, readonly and C-order; never grow_inner/cast.
        with np.nditer(bits,flags=["external_loop","buffered","zerosize_ok"],
                op_flags=[["readonly","contig"]],order="C",casting="no",
                buffersize=chunk_bytes//4) as iterator:
            for block in iterator:
                _control(cancel)
                require(block.dtype==np.dtype("<u4") and block.flags.c_contiguous
                    and 0<block.nbytes<=chunk_bytes and completed+block.nbytes<=count,
                    "Logical hash buffer exceeds explicit bounds.",
                    code="MODEL_TENSOR_CAPTURE_CAPACITY",status=413)
                digest.update(memoryview(block).cast("B").toreadonly())
                completed+=block.nbytes;maximum=max(maximum,block.nbytes)
    require(completed==count,"Complete logical tensor bytes required.",
        code="MODEL_TENSOR_STATE_UNSUPPORTED",status=409)
    _control(cancel)
    return digest.hexdigest(),maximum
