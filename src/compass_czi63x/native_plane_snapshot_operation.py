"""Bounded-caller native capture operation, without worker or DB admission.

The existing byte-fenced decode is shared with the unchanged public hash-only
route. Only this separate operation serializes bytes after both source hashes.
A supervising owned process is still required around blocking native calls.
"""
from dataclasses import dataclass
from hashlib import sha256
import json

from .contracts import canonical, require
from .native_plane_operation import _observe_declared_native_plane_with_array
from .native_plane_contract import validate_native_plane_success
from .native_plane_snapshot import NativePlaneSnapshot, snapshot_native_plane
from .native_plane_snapshot_profile import NativePlaneSnapshotPlan
from .source_scan import _cancelled


@dataclass(frozen=True)
class NativePlaneCapture:
    status: str
    reason: object
    observation_json: str
    snapshot: object

    def observation(self):
        return json.loads(self.observation_json)


def capture_declared_native_plane(plan, *, cancel=None, progress=None):
    """Prepare immutable bytes only; no staging, acceptance or numerical route."""
    plan = NativePlaneSnapshotPlan.from_dict(plan.to_dict())
    observation_plan = plan.observation_plan
    result, plane = _observe_declared_native_plane_with_array(
        observation_plan, cancel=cancel, progress=progress)
    observation_json = canonical(result)
    if result["status"] != "OBSERVED_NATIVE_PLANE":
        return NativePlaneCapture(result["status"], result["reason"], observation_json, None)
    validate_native_plane_success(observation_plan, result)
    metadata = result["plane_metadata"]
    expected = plan.to_dict()
    require(metadata["returned_axes"] == expected["expected_returned_axes"]
            and metadata["dtype"] == expected["expected_dtype"],
            "Captured native axes/dtype differ from explicit snapshot plan; no conversion.",
            code="NATIVE_PLANE_SNAPSHOT_EXPECTATION_MISMATCH", status=409)
    if _cancelled(cancel):
        return NativePlaneCapture("CANCELLED", "CANCEL_REQUESTED", observation_json, None)
    snapshot = snapshot_native_plane(observation_plan, plane)
    require(type(snapshot) is NativePlaneSnapshot
            and snapshot.header()["plane_metadata"] == metadata
            and sha256(snapshot.payload).hexdigest() == result["array_sha256"],
            "Captured bytes differ from preceding native-plane observation.",
            code="NATIVE_PLANE_SNAPSHOT_CAPTURE_MISMATCH")
    if _cancelled(cancel):
        return NativePlaneCapture("CANCELLED", "CANCEL_REQUESTED", observation_json, None)
    return NativePlaneCapture("OBSERVED_NATIVE_PLANE_SNAPSHOT", None, observation_json, snapshot)
