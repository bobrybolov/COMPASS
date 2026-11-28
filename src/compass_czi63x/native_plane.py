"""Exact non-mosaic gray16 native plane, with all nonspatial axes explicit.

No reshape, squeeze, transpose, cast, normalization, resampling or mask operation.
Native allocation still requires a separately admitted bounded process.
"""
from dataclasses import dataclass
import json
from .contracts import canonical, closed, require
from .native_metadata import _reader_binding, _native_header
from .native_failure import native_reader_boundary


@dataclass(frozen=True)
class NativePlaneLimits:
    max_array_bytes: int
    max_dimension_sets: int
    decoder_cores: int

    @classmethod
    def from_dict(cls, value):
        closed(value, {"max_array_bytes", "max_dimension_sets", "decoder_cores"})
        require(type(value["max_array_bytes"]) is int and 1 <= value["max_array_bytes"] <= 67108864
                and type(value["max_dimension_sets"]) is int and 1 <= value["max_dimension_sets"] <= 100000
                and type(value["decoder_cores"]) is int and 1 <= value["decoder_cores"] <= 256,
                "Explicit native plane output/index/core limits required.")
        return cls(**value)

    def to_dict(self):
        from dataclasses import asdict
        return asdict(self)


@dataclass(frozen=True)
class NativePlane:
    array: object
    metadata_json: str

    def metadata(self):
        return json.loads(self.metadata_json)


def read_native_plane(handle, *, limits, selector, environment_kind):
    """Read one full native XY plane; unsupported routes fail before pixel read."""
    import io
    limits = NativePlaneLimits.from_dict(limits.to_dict())
    require(environment_kind in ("REAL", "SYNTHETIC"), "Explicit source environment required.")
    require(isinstance(handle, io.IOBase) and handle.readable() and handle.seekable()
            and not handle.writable() and not handle.closed, "Verified readonly native handle required.")
    reader_type, identity = _reader_binding()
    with native_reader_boundary("NATIVE_OPEN"):
        reader = reader_type(handle)
    with native_reader_boundary("NATIVE_HEADER"):
        header = _native_header(reader, max_dimension_sets=limits.max_dimension_sets, selector=selector)
    require(not header["mosaic"], "Mosaic planes require a separate qualified tile/support contract.",
            code="NATIVE_MOSAIC_PLANE_UNSUPPORTED", status=501)
    require(header["pixel_type"] == "gray16" and "A" not in header["axes"],
            "This explicit native plane route supports gray16 only; no dtype conversion.",
            code="NATIVE_PIXEL_TYPE_UNSUPPORTED", status=501)
    needed = set(header["axes"]) - {"X", "Y"}
    require(set(selector) == needed,
            "Every present nonspatial native axis, including singleton axes, must be explicit.",
            code="NATIVE_FULL_SELECTOR_REQUIRED")
    matches = [row for row in header["dimension_ranges"]
               if all(k in row and row[k][0] <= v < row[k][1] for k,v in selector.items())]
    require(len(matches) == 1 and {"X", "Y"} <= matches[0].keys(),
            "One unambiguous native plane dimension set required.",
            code="NATIVE_PLANE_RANGE_AMBIGUOUS")
    row = matches[0]
    width = row["X"][1] - row["X"][0]
    height = row["Y"][1] - row["Y"][0]
    predicted = width * height * 2  # Exact gray16 storage, not a scientific scale choice.
    require(predicted <= limits.max_array_bytes, "Native plane exceeds explicit output budget.",
            code="NATIVE_PLANE_BYTE_LIMIT", status=413)
    # Installed3.3.1 defaults to cpu_count()-1. Always pass the explicitly
    # admitted core count: https://github.com/bioio-devs/aicspylibczi .
    with native_reader_boundary("NATIVE_PLANE_DECODE"):
        array, shape = reader.read_image(**selector, cores=limits.decoder_cores)
    import numpy as np
    require(type(array) is np.ndarray and array.dtype.kind == "u" and array.dtype.itemsize == 2,
            "Native gray16 returned another dtype; conversion is forbidden.",
            code="NATIVE_PLANE_OUTPUT_MISMATCH")
    require(isinstance(shape, list) and all(isinstance(p, (tuple, list)) and len(p) == 2
            and isinstance(p[0], str) and len(p[0]) == 1 and type(p[1]) is int and p[1] > 0
            for p in shape), "Native returned dimension labels required.",
            code="NATIVE_PLANE_OUTPUT_MISMATCH")
    axes = [p[0] for p in shape]
    expected_sizes = {k:1 for k in needed} | {"Y":height, "X":width}
    require(len(axes) == len(set(axes)) and set(axes) == set(header["axes"])
            and all(size == expected_sizes[axis] for axis,size in shape)
            and list(array.shape) == [size for axis,size in shape]
            and array.nbytes == predicted <= limits.max_array_bytes,
            "Native decoder returned unexpected axes/shape/bytes; no implicit first-plane selection.",
            code="NATIVE_PLANE_OUTPUT_MISMATCH")
    array.setflags(write=False)
    metadata = dict(schema_version="native-plane/1", environment_kind=environment_kind,
        scope="NATIVE_NONMOSAIC_GRAY16_SINGLE_PLANE", reader_identity=identity,
        source_header=header, selector=dict(selector), limits=limits.to_dict(),
        returned_axes="".join(axes), returned_shape=[list(p) for p in shape],
        dtype=array.dtype.str, array_nbytes=array.nbytes, predicted_native_plane_bytes=predicted,
        array_writeable=False, processing="NOT_PERFORMED", xy512="NOT_APPLIED",
        physical_transform="NONE_ADDED", scientific_execution="NOT_RUN",
        compression_codec_qualification="NOT_ESTABLISHED_BY_HELPER",
        application_worker_admission="NOT_IMPLEMENTED",
        native_allocation_bound="EXTERNAL_ADMITTED_PROCESS_REQUIRED")
    return NativePlane(array, canonical(metadata))
