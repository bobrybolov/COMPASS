"""Pinned native metadata/index capture, without image or mask arrays.

The caller must use verified_native_source in a separately admitted process with
explicit memory/CPU/time limits. These are output limits, not native allocation
limits. This module grants no application worker or scientific qualification.
"""
from dataclasses import dataclass
from hashlib import sha256
import importlib.metadata
import inspect
import io
from pathlib import Path

from .contracts import canonical, closed, require
from .native_failure import native_reader_boundary

READER_VERSION = "3.3.1"
READER_CODE_SHA256 = "25a577c11db818d7f82f9a1b024d162e7ed5d2a0cface031f60967170638f6d8"
SELECTOR_AXES = frozenset("ZCTRSIHVBM")


@dataclass(frozen=True)
class NativeMetadataLimits:
    max_global_xml_bytes: int
    max_subblocks: int
    max_subblock_xml_bytes: int
    max_output_bytes: int
    max_dimension_sets: int

    @classmethod
    def from_dict(cls, value):
        closed(value, {"max_global_xml_bytes", "max_subblocks", "max_subblock_xml_bytes",
                       "max_output_bytes", "max_dimension_sets"})
        bounds = dict(max_global_xml_bytes=16 * 1024 * 1024, max_subblocks=100000,
                      max_subblock_xml_bytes=1024 * 1024, max_output_bytes=64 * 1024 * 1024,
                      max_dimension_sets=100000)
        require(all(type(value[k]) is int and 1 <= value[k] <= maximum
                    for k, maximum in bounds.items()), "Explicit native metadata output limits required.")
        return cls(**value)

    def to_dict(self):
        from dataclasses import asdict
        return asdict(self)


def _reader_binding():
    # P01 pins aicspylibczi3.3.1. Exact installed source was inspected before use:
    # https://github.com/bioio-devs/aicspylibczi ; CziFile.py SHA above.
    require(importlib.metadata.version("aicspylibczi") == READER_VERSION,
            "Pinned aicspylibczi3.3.1 required.", code="NATIVE_READER_PIN_MISMATCH", status=409)
    from aicspylibczi import CziFile
    import _aicspylibczi
    source = Path(inspect.getfile(CziFile))
    code_sha = sha256(source.read_bytes()).hexdigest()
    require(code_sha == READER_CODE_SHA256, "Native reader wrapper source changed.",
            code="NATIVE_READER_PIN_MISMATCH", status=409)
    extension = Path(_aicspylibczi.__file__)
    identity = dict(package="aicspylibczi", version=READER_VERSION,
        wrapper_sha256=code_sha, native_extension_sha256=sha256(extension.read_bytes()).hexdigest(),
        identity_evidence="OBSERVED_INSTALLED_FILE_DIGESTS", scientific_qualification="NOT_QUALIFIED")
    return CziFile, identity


def _axis(value):
    return isinstance(value, str) and len(value) == 1 and "A" <= value <= "Z"


def _xml(value, limit):
    require(isinstance(value, str), "Pinned reader must return original XML text.",
            code="UNSUPPORTED_NATIVE_XML_REPRESENTATION")
    payload = value.encode("utf-8")
    require(len(payload) <= limit, "Native XML exceeds explicit output limit.",
            code="NATIVE_METADATA_OUTPUT_LIMIT", status=413)
    return dict(text=value, utf8_bytes=len(payload), utf8_sha256=sha256(payload).hexdigest(),
                representation="LIBRARY_RETURNED_XML_TEXT_UTF8_NOT_ORIGINAL_SEGMENT_BYTES")



def _native_header(reader, *, max_dimension_sets, selector):
    require(type(max_dimension_sets) is int and 1 <= max_dimension_sets <= 100000,
            "Explicit native dimension-set limit required.")
    require(isinstance(selector, dict) and all(k in SELECTOR_AXES and type(v) is int
            for k,v in selector.items()), "Explicit native integer selector required.")
    dims = reader.dims
    sizes = list(reader.size)
    require(isinstance(dims, str) and bool(dims) and len(set(dims)) == len(dims)
            and all(_axis(k) for k in dims) and len(sizes) == len(dims)
            and all(type(v) is int and (v > 0 or v == -1) for v in sizes),
            "Unsupported native dimension representation.")
    shape = reader.get_dims_shape()
    require(isinstance(shape, list) and 1 <= len(shape) <= max_dimension_sets,
            "Native dimension set limit exceeded.", code="NATIVE_METADATA_OUTPUT_LIMIT", status=413)
    ranges = []
    for item in shape:
        require(isinstance(item, dict) and bool(item) and all(_axis(k) for k in item),
                "Unsupported native dimension range keys.")
        normalized = {}
        for axis, pair in item.items():
            require(isinstance(pair, (tuple, list)) and len(pair) == 2
                    and all(type(v) is int for v in pair) and pair[1] > pair[0],
                    "Native dimension range must be a half-open [start,end).")
            normalized[axis] = list(pair)
        ranges.append(normalized)
    mosaic = reader.is_mosaic()
    consistent = reader.shape_is_consistent
    require(type(mosaic) is bool and type(consistent) is bool, "Native shape flags must be explicit.")
    require("M" not in selector or (mosaic and selector["M"] >= 0),
            "M selector requires a mosaic source and nonnegative index.",
            code="NATIVE_SELECTOR_UNSUPPORTED")
    coordinates = {k:v for k,v in selector.items() if k != "M"}
    require(any(all(k in row and row[k][0] <= v < row[k][1]
                    for k,v in coordinates.items()) for row in ranges),
            "Selector is outside actual native dimension ranges.",
            code="NATIVE_SELECTOR_OUT_OF_RANGE")
    pixel_type = reader.pixel_type
    require(isinstance(pixel_type, str) and bool(pixel_type), "Native pixel type must be preserved.")
    return dict(axes=dims, native_sizes=sizes, dimension_ranges=ranges,
                range_semantics="HALF_OPEN_START_END", mosaic=mosaic,
                shape_is_consistent=consistent, pixel_type=pixel_type)


def capture_native_metadata(handle, *, limits, selector, environment_kind):
    """Capture exact returned ranges/coordinates/XML, never synthesize S=0.

    Native Reader constructor and read_subblock_metadata can allocate before the
    Python output checks. The external process bound is therefore mandatory for
    application use; successful capture alone cannot qualify decompression.
    """
    limits = NativeMetadataLimits.from_dict(limits.to_dict())
    require(environment_kind in ("REAL", "SYNTHETIC"), "Explicit source environment required.")
    require(isinstance(handle, io.IOBase) and handle.readable() and handle.seekable()
            and not handle.writable() and not handle.closed, "Verified readonly native handle required.")
    require(isinstance(selector, dict) and all(k in SELECTOR_AXES and type(v) is int
            for k, v in selector.items()), "Explicit native integer selector required.")
    reader_type, identity = _reader_binding()
    with native_reader_boundary("NATIVE_OPEN"):
        reader = reader_type(handle)
    with native_reader_boundary("NATIVE_HEADER"):
        header = _native_header(reader, max_dimension_sets=limits.max_dimension_sets, selector=selector)
    # The pinned meta property parses XML. Read the same underlying string first
    # to retain its returned text and line endings before any XML normalization.
    with native_reader_boundary("NATIVE_GLOBAL_METADATA"):
        global_xml = _xml(reader.reader.read_meta(), limits.max_global_xml_bytes)
    # unified_xml=True in3.3.1 inserts S=0 when absent. Preserve coordinate
    # dictionaries from unified_xml=False verbatim instead (P01 native identity).
    with native_reader_boundary("NATIVE_SUBBLOCK_METADATA"):
        subblocks = reader.read_subblock_metadata(unified_xml=False, **selector)
    require(isinstance(subblocks, list) and len(subblocks) <= limits.max_subblocks,
            "Native subblock count limit exceeded.", code="NATIVE_METADATA_OUTPUT_LIMIT", status=413)
    rows = []
    used = global_xml["utf8_bytes"]
    for index, pair in enumerate(subblocks):
        require(isinstance(pair, (tuple, list)) and len(pair) == 2 and isinstance(pair[0], dict)
                and all(_axis(k) and type(v) is int for k,v in pair[0].items()),
                "Unsupported native subblock coordinate representation.")
        xml = _xml(pair[1], limits.max_subblock_xml_bytes)
        used += len(canonical(dict(coordinates=pair[0], xml=xml)).encode())
        require(used <= limits.max_output_bytes, "Native metadata total output limit exceeded.",
                code="NATIVE_METADATA_OUTPUT_LIMIT", status=413)
        rows.append(dict(reader_record_index=index, coordinates=dict(pair[0]), xml=xml))
    result = dict(schema_version="native-metadata-capture/1", environment_kind=environment_kind,
        scope="NATIVE_METADATA_INDEX_ONLY", reader_identity=identity, selector=dict(selector),
        output_limits=limits.to_dict(), **header, global_xml=global_xml,
        subblocks=rows, subblock_count=len(rows), record_order="PINNED_READER_RETURN_ORDER",
        coordinate_policy="PRESERVED_NO_ABSENT_AXIS_INVENTION",
        geometry_qualification="NOT_VALIDATED", metadata_dictionary_extraction="NOT_RUN",
        pixel_read="NOT_RUN", minimum_native_unit_memory_qualification="NOT_RUN",
        scientific_execution="NOT_RUN", application_worker_admission="NOT_IMPLEMENTED",
        native_allocation_bound="EXTERNAL_ADMITTED_PROCESS_REQUIRED")
    require(len(canonical(result).encode()) <= limits.max_output_bytes,
            "Serialized native metadata exceeds output limit.",
            code="NATIVE_METADATA_OUTPUT_LIMIT", status=413)
    return result
