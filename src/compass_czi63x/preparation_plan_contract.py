"""Immutable P05.3 preparation intent. No arrays, numerical kernels, or admission.

The document records declared upstream bindings and unresolved future stages.
It never verifies a source file, grants execution, or accepts scientific output.
"""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, closed, identifier, integer, number, require, text
from .records import sha

SCHEMA = "preparation-plan-request/1"
VIEW_SCHEMA = "preparation-plan-view/1"
SCHEMA_V2 = "preparation-plan-request/2"
VIEW_SCHEMA_V2 = "preparation-plan-view/2"
TARGETS = ("488_soma", "647_soma", "DAPI_nucleus")
STAGES = (
    ("INPUT", None),
    ("CALIBRATED_NATIVE", "raw"),
    ("SPITFIR_NATIVE", "R"),
    ("GAUSSIAN_XY_NATIVE", "D"),
    ("SOFT_Z_NATIVE", "G"),
    ("NORMALIZE_PRESENTATION_N", "W"),
    ("MCLAHE_NATIVE_PRESENTATION", "N"),
    ("XY512", "W,V"),
    ("RENDER_GEOMETRY", "W512,V512"),
    ("PUBLISH", None),
)
P05_SHA256 = "ad2b1f4b7ea26c4e45045727c77ea53ec5094d38aa6e547e9992bb89c989bd76"
FUNCTION_SHA256 = "1628546cf93014a1ca8bb094b28dfd44fbf175aa5ecf311e4eff149d978ce337"
VALUE_KEYS = ("D10_minor", "D90_equivalent", "H75", "wall_P10", "gap_P10")


def _hashes(value, names):
    return all(sha(value[k]) for k in names)


def _indices(values, *, nonempty=True):
    return (isinstance(values, list) and (not nonempty or bool(values))
            and all(type(x) is int and x >= 0 for x in values)
            and all(b == a + 1 for a, b in zip(values, values[1:])))


def _positive_triple(value):
    return (isinstance(value, list) and len(value) == 3
            and all(number(x) and x > 0 for x in value))


def _profile(value):
    expected = {
        "schema_version": "PreparationFunctionProfile/1.0",
        "protocol_id": "CZI63X-ENH3D-001", "protocol_revision": "3.0",
        "function_revision": "czi63x-adaptive-preparation-parameters/1.0",
        "function_sha256": FUNCTION_SHA256, "profile_id": "P05_ADAPTIVE_STRONG_1",
        "semantics": "STRONG_RESEARCH_QUALIFICATION_PENDING",
        "presentation_range": "PRESERVE_OBSERVED_EXTREMA_V1",
        "object_reference_policy": "FROZEN_TRAIN_CALIBRATION_DEVELOPMENT_EXPLORATORY_ONLY",
        "soft_Z_comparability_assumption_accepted": True,
        "mask_array_access": False, "PSF": False, "background_suppression": False,
        "CHECK_fitting": False, "human_approval_gate": False,
    }
    closed(value, expected)
    require(canonical(value) == canonical(expected),
            "Exact P05.3 function/profile and explicit exclusions required.")
    return expected


def preparation_function_profile():
    """Return a fresh definition, never actual resolved per-image parameters."""
    return _profile({
        "schema_version": "PreparationFunctionProfile/1.0",
        "protocol_id": "CZI63X-ENH3D-001", "protocol_revision": "3.0",
        "function_revision": "czi63x-adaptive-preparation-parameters/1.0",
        "function_sha256": FUNCTION_SHA256, "profile_id": "P05_ADAPTIVE_STRONG_1",
        "semantics": "STRONG_RESEARCH_QUALIFICATION_PENDING",
        "presentation_range": "PRESERVE_OBSERVED_EXTREMA_V1",
        "object_reference_policy": "FROZEN_TRAIN_CALIBRATION_DEVELOPMENT_EXPLORATORY_ONLY",
        "soft_Z_comparability_assumption_accepted": True,
        "mask_array_access": False, "PSF": False, "background_suppression": False,
        "CHECK_fitting": False, "human_approval_gate": False,
    })


def _geometry(value):
    closed(value, {"axes", "shape", "spacing_zyx_um", "source_z_indices",
                   "core_context_indices", "minimum_halo_source_z_indices",
                   "context_policy", "geometry_revision", "geometry_sha256",
                   "model_normalization_domain", "model_normalization_reason"})
    shape, zs, core = value["shape"], value["source_z_indices"], value["core_context_indices"]
    require(value["axes"] == "ZYX" and isinstance(shape, list) and len(shape) == 3
            and all(type(x) is int and x > 0 for x in shape)
            and _positive_triple(value["spacing_zyx_um"]),
            "Positive declared native ZYX shape and micrometre pitches required.")
    require(_indices(zs) and len(zs) == shape[0] <= 100000,
            "Full contiguous observed source-Z must match native Z length.",
            code="BLOCKED_NONUNIFORM_Z")
    require(_indices(core) and core[-1] < shape[0],
            "Nonempty contiguous core uses context indices, not source-Z labels.")
    halo = value["minimum_halo_source_z_indices"]
    require(_indices(halo) and set(halo) <= set(zs)
            and {zs[i] for i in core} <= set(halo),
            "Explicit upstream minimum core+halo must lie within observed source-Z.")
    require(value["context_policy"] == "FULL_CONTIGUOUS_OBSERVED_SOURCE"
            and identifier(value["geometry_revision"]) and sha(value["geometry_sha256"]),
            "Upstream geometry revision/hash and full-context policy required.")
    require(value["model_normalization_domain"] is None
            and value["model_normalization_reason"] == "BLOCKED_NORMALIZATION_PROFILE",
            "O06 cannot be resolved or inferred by a preparation plan.",
            code="BLOCKED_NORMALIZATION_PROFILE")
    return value


def _source(value):
    closed(value, {"source_id", "source_revision", "source_manifest_sha256", "source_sha256",
                   "metadata_revision", "metadata_sha256", "native_axes", "selectors"})
    require(all(identifier(value[k]) for k in ("source_id", "source_revision", "metadata_revision"))
            and _hashes(value, ("source_manifest_sha256", "source_sha256", "metadata_sha256")),
            "Declared original source/metadata identities and full digests required.")
    axes, sels = value["native_axes"], value["selectors"]
    require(isinstance(axes, str) and 4 <= len(axes) <= 26
            and len(set(axes)) == len(axes) and set("CZYX") <= set(axes)
            and all("A" <= a <= "Z" for a in axes), "Explicit unique native axes required.")
    require(isinstance(sels, dict) and len(sels) <= 22
            and set(sels) == set(axes) - set("CZYX")
            and all(isinstance(k, str) and len(k) == 1 and "A" <= k <= "Z"
                    and k not in "CZYX" and type(v) is int and v >= 0
                    for k, v in sels.items()),
            "Explicit non-spatial, non-channel native selectors required; no default scene.")
    return value


def _channels(value):
    require(isinstance(value, list) and 1 <= len(value) <= 3,
            "One to three explicitly mapped semantic targets required.")
    for row in value:
        closed(row, {"semantic_target", "source_channel", "mapping_revision", "mapping_sha256",
                     "acquisition_stratum_sha256"})
        require(row["semantic_target"] in TARGETS
                and type(row["source_channel"]) is int and row["source_channel"] >= 0
                and identifier(row["mapping_revision"])
                and _hashes(row, ("mapping_sha256", "acquisition_stratum_sha256")),
                "Declared target/channel/stratum and mapping lineage required.")
    require(len({r["semantic_target"] for r in value}) == len(value)
            and len({r["source_channel"] for r in value}) == len(value),
            "Duplicate target or native channel mapping is ambiguous.")
    return value


def _reference(value):
    closed(value, {"schema_version", "channel", "acquisition_stratum", "compatibility_verified",
                   "source_role", "source_sha256", "reference_sha256", "frozen_before_application",
                   "scientifically_qualified", "values_um", "missing_reasons", "lineage_uri"})
    require(value["schema_version"] == "ObjectScaleReference/1.0"
            and value["channel"] in TARGETS
            and sha(value["acquisition_stratum"])
            and isinstance(value["source_role"], str)
            and value["source_role"] in {"TRAIN", "CALIBRATION", "DEVELOPMENT", "CHECK",
                                         "CURRENT_PREDICTION"}
            and _hashes(value, ("source_sha256", "reference_sha256"))
            and all(type(value[k]) is bool for k in ("compatibility_verified",
                    "frozen_before_application", "scientifically_qualified"))
            and text(value["lineage_uri"]), "Invalid scalar reference declaration.")
    closed(value["values_um"], VALUE_KEYS)
    missing = value["missing_reasons"]
    require(isinstance(missing, dict)
            and set(missing) == {k for k in VALUE_KEYS if value["values_um"][k] is None}
            and all(text(v) for v in missing.values()),
            "Every missing scalar needs its own reason; no invented zero.")
    require(all(v is None or (number(v) and v > 0) for v in value["values_um"].values()),
            "Reference scalars must be finite positive micrometres or explicit null.")
    return value


@dataclass(frozen=True)
class PreparationPlanRequest:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        required = {"schema_version", "namespace_id", "source_fingerprint", "environment_kind",
                    "expected_source_profile_sha256", "function_profile", "source_identity",
                    "geometry", "channel_bindings", "scalar_references", "exploratory_development"}
        require(isinstance(value, dict), "Preparation intent must be an object.")
        v2 = value.get("schema_version") == SCHEMA_V2
        if v2:
            required.add("biological_project_id")
        closed(value, required)
        require(value["schema_version"] in (SCHEMA, SCHEMA_V2) and identifier(value["namespace_id"])
                and isinstance(value["environment_kind"], str)
                and value["environment_kind"] in {"REAL", "SYNTHETIC"}
                and _hashes(value, ("source_fingerprint", "expected_source_profile_sha256"))
                and type(value["exploratory_development"]) is bool,
                "Preparation intent namespace, source profile and environment required.")
        if v2:
            require(identifier(value["biological_project_id"]),
                    "Original biological project ID is required; no source-name inference.")
        _profile(value["function_profile"])
        _source(value["source_identity"])
        _geometry(value["geometry"])
        channels = _channels(value["channel_bindings"])
        refs = value["scalar_references"]
        require(isinstance(refs, list) and len(refs) <= len(channels),
                "At most one reference per declared semantic target.")
        for ref in refs:
            _reference(ref)
        require(len({r["channel"] for r in refs}) == len(refs)
                and {r["channel"] for r in refs} <= {r["semantic_target"] for r in channels},
                "Duplicate or foreign reference channel.")
        body = canonical(value)
        require(len(body.encode()) <= 65536, "Preparation intent exceeds declared capacity.",
                code="COMMAND_TOO_LARGE", status=413)
        return cls(body)

    def to_dict(self):
        return json.loads(self.data_json)


def _reference_rows(request):
    refs = {r["channel"]: r for r in request["scalar_references"]}
    rows = []
    for ch in request["channel_bindings"]:
        target = ch["semantic_target"]
        ref = refs.get(target)
        reasons = []
        if ref is None:
            reasons.append("REFERENCE_NOT_PROVIDED")
        else:
            if ref["source_role"] in {"CHECK", "CURRENT_PREDICTION"}:
                reasons.append("REFERENCE_ROLE_FORBIDDEN")
            if ref["source_role"] == "DEVELOPMENT" and not request["exploratory_development"]:
                reasons.append("DEVELOPMENT_REQUIRES_EXPLORATORY_PROFILE")
            if not ref["frozen_before_application"]:
                reasons.append("REFERENCE_NOT_FROZEN")
            if not ref["compatibility_verified"]:
                reasons.append("COMPATIBILITY_NOT_VERIFIED")
            if ref["acquisition_stratum"] != ch["acquisition_stratum_sha256"]:
                reasons.append("ACQUISITION_STRATUM_MISMATCH")
        rows.append({
            "semantic_target": target,
            "reference_sha256": None if ref is None else ref["reference_sha256"],
            "state": ("MISSING" if ref is None else "REJECTED" if reasons
                      else "ELIGIBLE_BY_DECLARATION_ONLY"),
            "reasons": reasons,
            "verification": "UPSTREAM_REFERENCE_NOT_REVALIDATED",
            "scientific_qualification": "NOT_RUN",
            "absent_values": list(VALUE_KEYS) if ref is None else
                             [k for k in VALUE_KEYS if ref["values_um"][k] is None],
        })
    return rows


def _body(request, profile):
    req = PreparationPlanRequest.from_dict(request.to_dict()).to_dict()
    require(req["namespace_id"] == profile.project_id
            and req["source_fingerprint"] == profile.source_fingerprint
            and req["expected_source_profile_sha256"] == profile.profile_sha256,
            "Preparation request belongs to a different original source profile.",
            code="PREPARATION_PLAN_CONTEXT_MISMATCH", status=409)
    protocol = profile.resolve("P05", revision="3.0")
    doc = json.loads(protocol.document_json)
    require(protocol.sha256 == P05_SHA256
            and sha256(canonical(doc).encode()).hexdigest() ==
                "71b6164128fcb06e85032df607f0083962ccfe91e31d844d372001a260d8352c"
            and protocol.protocol_id == "CZI63X-ENH3D-001" and doc["revision"] == "3.0"
            and doc["linear_order"] == [s for s, _ in STAGES]
            and doc["adaptive_parameter_contract"]["reference_sha256"] == FUNCTION_SHA256,
            "Unsupported preparation definition or adaptation function.",
            code="PREPARATION_DEFINITION_MISMATCH", status=409)
    digest = sha256(canonical(req).encode()).hexdigest()
    records = [
        {"semantic_target": ch["semantic_target"], "stage": stage,
         "state": "PENDING_INPUT_STAGE", "input_representation": representation,
         "input_sha256": None, "output_sha256": None, "parameters": None,
         "reason": "PREPARATION_EXECUTOR_NOT_IMPLEMENTED"}
        for ch in req["channel_bindings"] for stage, representation in STAGES
    ]
    result = {
        "schema_version": VIEW_SCHEMA if req["schema_version"] == SCHEMA else VIEW_SCHEMA_V2,
        "namespace_id": req["namespace_id"],
        "source_fingerprint": req["source_fingerprint"],
        "environment_kind": req["environment_kind"],
        "source_profile_sha256": profile.profile_sha256, "plan_sha256": digest,
        "definition": {"source_id": "P05", "protocol_id": protocol.protocol_id,
                       "revision": "3.0", "sha256": protocol.sha256,
                       "function_sha256": FUNCTION_SHA256},
        "request": req, "state": "CONTRACT_ONLY_NOT_ADMITTED",
        "upstream_verification": "DECLARED_IDENTITIES_NOT_REVALIDATED",
        "run_available": False, "reason": "PREPARATION_EXECUTOR_NOT_IMPLEMENTED",
        "reference_evaluations": _reference_rows(req), "stage_records": records,
        "representations": [
            {"id": name, "role": role, "units": units, "state": "NOT_COMPUTED",
             "sha256": None, "reason": "NO_STAGE_COMMIT"}
            for name, role, units in (
                ("raw", "RAW_FLUORESCENCE_AUTHORITY", "NATIVE_DIGITAL_UNITS"),
                ("W", "WORKING_MODEL_INPUT_BEFORE_MODEL_NORMALIZATION", "DECLARED_DIGITAL_UNITS"),
                ("N", "PRESENTATION_ONLY", "NORMALIZED"),
                ("M", "PRESENTATION_ONLY", "NORMALIZED"),
                ("V", "PRESENTATION_ONLY", "NORMALIZED"),
                ("W512", "WORKING_MODEL_INPUT_BEFORE_MODEL_NORMALIZATION", "DECLARED_DIGITAL_UNITS"),
                ("V512", "PRESENTATION_ONLY", "NORMALIZED"),
            )
        ],
        "required_execution_gates": [
            "T09_T10_T11_VERIFIED_NATIVE_INPUT_GEOMETRY",
            "T17_IMPLEMENTATION_ACCEPTED", "T18_IMPLEMENTATION_ACCEPTED",
            "ACTUAL_BACKEND_RESOURCE_AND_RUNTIME_QUALIFICATION",
            "REGISTERED_EXECUTOR_ADMISSION_AND_CONTROLLER_ACCEPTANCE",
        ],
        "model_normalization": "BLOCKED_NORMALIZATION_PROFILE",
        "scientific_execution": "NOT_RUN", "scientific_qualification": "NOT_RUN",
        "biological_accuracy": "UNKNOWN_NO_GT",
        "mask_array_access": False, "PSF": False, "xy512_executed": False,
    }
    if req["schema_version"] == SCHEMA_V2:
        result["biological_project_id"] = req["biological_project_id"]
        result["project_association"] = "DECLARED_NOT_VERIFIED"
    return result


@dataclass(frozen=True)
class PreparationPlanView:
    data_json: str

    @classmethod
    def from_dict(cls, value, *, request, profile):
        expected = _body(request, profile)
        require(canonical(value) == canonical(expected),
                "Preparation view differs from exact original request/source or fabricates stage output.",
                code="PREPARATION_PLAN_VIEW_MISMATCH", status=409)
        return cls(canonical(expected))

    def to_dict(self):
        return json.loads(self.data_json)


def build_preparation_plan(request, *, profile):
    """Pure contract projection. The profile must come from explicit load_profile."""
    body = _body(request, profile)
    return PreparationPlanView.from_dict(body, request=request, profile=profile)
