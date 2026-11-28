"""Pure closed native metadata artifact DTO; no reader imports or source IO."""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed, require
from .records import sha
from .native_metadata import NativeMetadataLimits, READER_VERSION, READER_CODE_SHA256, SELECTOR_AXES

FLAGS = {
    "range_semantics": "HALF_OPEN_START_END",
    "record_order": "PINNED_READER_RETURN_ORDER",
    "coordinate_policy": "PRESERVED_NO_ABSENT_AXIS_INVENTION",
    "geometry_qualification": "NOT_VALIDATED",
    "metadata_dictionary_extraction": "NOT_RUN",
    "pixel_read": "NOT_RUN",
    "minimum_native_unit_memory_qualification": "NOT_RUN",
    "scientific_execution": "NOT_RUN",
    "application_worker_admission": "NOT_IMPLEMENTED",
    "native_allocation_bound": "EXTERNAL_ADMITTED_PROCESS_REQUIRED",
}


def validate_reader_identity(value):
    closed(value, {"package", "version", "wrapper_sha256", "native_extension_sha256",
                   "identity_evidence", "scientific_qualification"})
    require(value["package"] == "aicspylibczi" and value["version"] == READER_VERSION
            and value["wrapper_sha256"] == READER_CODE_SHA256
            and sha(value["native_extension_sha256"])
            and value["identity_evidence"] == "OBSERVED_INSTALLED_FILE_DIGESTS"
            and value["scientific_qualification"] == "NOT_QUALIFIED",
            "Exact explicit native reader identity required; no scientific grant.",
            code="NATIVE_METADATA_READER_IDENTITY_REQUIRED")
    return json.loads(canonical(value))


def _axis(key):
    return isinstance(key, str) and len(key) == 1 and "A" <= key <= "Z"


def _xml(value, limit):
    closed(value, {"text", "utf8_bytes", "utf8_sha256", "representation"})
    require(isinstance(value["text"], str) and type(value["utf8_bytes"]) is int
            and sha(value["utf8_sha256"])
            and value["representation"] == "LIBRARY_RETURNED_XML_TEXT_UTF8_NOT_ORIGINAL_SEGMENT_BYTES",
            "Exact returned XML text representation required.", code="NATIVE_CAPTURE_XML_INVALID")
    try:
        raw = value["text"].encode("utf-8")
    except UnicodeError as exc:
        require(False, "XML text is not lossless UTF8.", code="NATIVE_CAPTURE_XML_INVALID")
    require(len(raw) == value["utf8_bytes"] <= limit
            and sha256(raw).hexdigest() == value["utf8_sha256"],
            "Native XML length/hash/output bound mismatch.", code="NATIVE_CAPTURE_XML_INVALID")


@dataclass(frozen=True)
class NativeMetadataCapture:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, {"schema_version", "environment_kind", "scope", "reader_identity",
                       "selector", "output_limits", "axes", "native_sizes", "dimension_ranges",
                       "mosaic", "shape_is_consistent", "pixel_type", "global_xml",
                       "subblocks", "subblock_count"} | set(FLAGS))
        require(value["schema_version"] == "native-metadata-capture/1"
                and isinstance(value["environment_kind"],str) and value["environment_kind"] in {"REAL", "SYNTHETIC"}
                and value["scope"] == "NATIVE_METADATA_INDEX_ONLY"
                and all(value[k] == expected for k, expected in FLAGS.items()),
                "Capture cannot confer image/scientific/worker qualification.",
                code="NATIVE_CAPTURE_SCOPE_INVALID")
        validate_reader_identity(value["reader_identity"])
        limits = NativeMetadataLimits.from_dict(value["output_limits"])
        selector = value["selector"]
        require(isinstance(selector, dict) and all(k in SELECTOR_AXES and type(v) is int
                for k,v in selector.items()), "Explicit metadata selector required.")
        axes, sizes = value["axes"], value["native_sizes"]
        require(isinstance(axes, str) and axes and all(_axis(k) for k in axes)
                and len(set(axes)) == len(axes) and isinstance(sizes, list) and len(sizes) == len(axes)
                and all(type(n) is int and (n > 0 or n == -1) for n in sizes)
                and type(value["mosaic"]) is bool and type(value["shape_is_consistent"]) is bool
                and isinstance(value["pixel_type"], str) and value["pixel_type"],
                "Native axes/sizes/flags/pixel type must be preserved.", code="NATIVE_CAPTURE_HEADER_INVALID")
        ranges = value["dimension_ranges"]
        require(isinstance(ranges, list) and 1 <= len(ranges) <= limits.max_dimension_sets,
                "Explicit native dimension-set bound required.", code="NATIVE_CAPTURE_HEADER_INVALID")
        for row in ranges:
            require(isinstance(row, dict) and row and all(_axis(k) for k in row),
                    "Native range axes required.", code="NATIVE_CAPTURE_HEADER_INVALID")
            for pair in row.values():
                require(isinstance(pair, list) and len(pair) == 2
                        and all(type(n) is int for n in pair) and pair[0] < pair[1],
                        "Native ranges must be half-open.", code="NATIVE_CAPTURE_HEADER_INVALID")
        require("M" not in selector or (value["mosaic"] and selector["M"] >= 0),
                "M selector requires mosaic source.", code="NATIVE_CAPTURE_HEADER_INVALID")
        coordinates = {k:v for k,v in selector.items() if k != "M"}
        require(any(all(k in row and row[k][0] <= n < row[k][1] for k,n in coordinates.items())
                    for row in ranges), "Selector outside original ranges.", code="NATIVE_CAPTURE_HEADER_INVALID")
        _xml(value["global_xml"], limits.max_global_xml_bytes)
        rows = value["subblocks"]
        require(isinstance(rows, list) and len(rows) <= limits.max_subblocks
                and type(value["subblock_count"]) is int and value["subblock_count"] == len(rows),
                "Exact native subblock count/output bound required.", code="NATIVE_CAPTURE_SUBBLOCK_INVALID")
        for i, row in enumerate(rows):
            closed(row, {"reader_record_index", "coordinates", "xml"})
            require(type(row["reader_record_index"]) is int and row["reader_record_index"] == i
                    and isinstance(row["coordinates"], dict)
                    and all(_axis(k) and type(n) is int for k,n in row["coordinates"].items()),
                    "Preserve returned order and coordinates, including absent axes.",
                    code="NATIVE_CAPTURE_SUBBLOCK_INVALID")
            _xml(row["xml"], limits.max_subblock_xml_bytes)
        body = canonical(value)
        require(len(body.encode()) <= limits.max_output_bytes,
                "Native capture exceeds its output budget.", code="NATIVE_METADATA_OUTPUT_LIMIT", status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)

    @property
    def capture_sha256(self):
        return sha256(self.data_json.encode()).hexdigest()

    def require_binding(self, *, reader_identity, selector, output_limits, environment_kind):
        value = self.to_dict()
        require(value["reader_identity"] == reader_identity and value["selector"] == selector
                and value["output_limits"] == output_limits and value["environment_kind"] == environment_kind,
                "Native capture differs from its original explicit plan.",
                code="NATIVE_CAPTURE_BINDING_MISMATCH")
        return self
