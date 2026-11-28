"""Actual CPU object versus supplied tensor expectation; never a checkpoint/load admission."""
from copy import deepcopy
from .contracts import ContractError, require
from .model_tensor_manifest import TensorStateManifest, compare_tensor_manifests
from .model_tensor_capture import capture_torch_cpu_state, TorchStateCapture

def _checked_expectation(value):
    require(type(value) is TensorStateManifest,
        "A separately supplied typed complete tensor expectation is required.")
    cap=value.max_manifest_bytes
    require(type(cap) is int and 1<=cap<=4194304 and type(value.data_json) is str
        and len(value.data_json)<=cap,
        "Complete supplied expectation exceeds its explicit bound.",
        code="MODEL_TENSOR_EXPECTATION_CAPACITY",status=413)
    try:
        encoded_bytes=len(value.data_json.encode("utf-8"))
    except UnicodeError as error:
        raise ContractError("MODEL_TENSOR_EXPECTATION_INVALID",
            "Supplied complete tensor expectation is invalid.",status=400) from error
    require(encoded_bytes<=cap,
        "Complete UTF-8 expectation exceeds its explicit bound.",
        code="MODEL_TENSOR_EXPECTATION_CAPACITY",status=413)
    try:
        return TensorStateManifest.from_dict(value.to_dict(),max_manifest_bytes=cap)
    except (ValueError,TypeError,KeyError,RecursionError,UnicodeError) as error:
        raise ContractError("MODEL_TENSOR_EXPECTATION_INVALID",
            "Supplied complete tensor expectation is invalid.",status=400) from error

class ExpectedTorchStateCapture:
    """Own one observed object binding and a frozen supplied expectation, in this process."""
    def __new__(cls,*args,**kwargs):
        raise TypeError("Use capture_expected_torch_cpu_state; public construction cannot bind an object.")

    @classmethod
    def _from_verified_capture(cls,capture,expected):
        require(type(capture) is TorchStateCapture,
            "An owned actual Torch capture is required.",code="MODEL_OBJECT_CHANGED",status=409)
        expected=_checked_expectation(expected)
        comparison=compare_tensor_manifests(expected=expected,observed=capture.manifest)
        require(capture.observation()["binding_state"]=="OBSERVED_OBJECT_REFERENCE"
            and comparison["status"]=="DECLARED_MANIFESTS_MATCH",
            "Actual capture/expectation differs or belongs to another process.",
            code="MODEL_LOAD_MISMATCH",status=409)
        self=object.__new__(cls)
        self._capture=capture
        self._expected=expected
        self._comparison=deepcopy(comparison)
        self._closed=False
        return self

    @property
    def expected(self):
        return self._expected

    def __reduce_ex__(self,protocol):
        raise TypeError("ExpectedTorchStateCapture requires a fresh actual object check in every process.")

    def close(self):
        self._capture.close()
        self._closed=True

    def require_current_model(self,module,*,cancel):
        require(not self._closed,"Expected-state object binding is closed.",
            code="MODEL_OBJECT_CHANGED",status=409)
        try:
            expected=_checked_expectation(self._expected)
            require(expected.canonical_tensor_digest==self._comparison["expected_tensor_digest"],
                "Frozen supplied tensor expectation changed.",code="MODEL_LOAD_MISMATCH",status=409)
            # This re-observes the SAME actual module/process with the original explicit budgets.
            current=self._capture.require_current_model(module,cancel=cancel)
            require(current["status"]=="DECLARED_MANIFESTS_MATCH"
                and current["observed_tensor_digest"]==expected.canonical_tensor_digest,
                "Actual module no longer matches the supplied expectation.",
                code="MODEL_LOAD_MISMATCH",status=409)
            return dict(status="ACTUAL_CPU_OBJECT_MATCHES_SUPPLIED_TENSOR_EXPECTATION",
                observed_tensor_digest=current["observed_tensor_digest"],
                expected_tensor_digest=expected.canonical_tensor_digest,
                freshness="RECHECK_COMPLETED_NOT_ATOMIC_WITH_FUTURE_USE",
                inference_admission="NOT_GRANTED",scientific_qualification="NOT_RUN")
        except BaseException:
            # A failed/cancelled recheck never leaves a reusable positive object handle.
            self.close()
            raise

    def observation(self):
        # A historical report remains historical even if the object later changes.
        return self._capture.observation() | dict(
            schema_version="expected-torch-cpu-state-observation/1",
            status="ACTUAL_CPU_OBJECT_MATCHED_SUPPLIED_TENSOR_EXPECTATION_AT_CAPTURE",
            expected_tensor_digest=self._expected.canonical_tensor_digest,
            comparison=deepcopy(self._comparison),
            expectation_registration="NOT_ESTABLISHED_BY_THIS_HELPER",
            checkpoint_deserialization="NOT_ESTABLISHED",
            strict_loader="NOT_ESTABLISHED",model_target_lineage="NOT_ESTABLISHED",
            route_profile_grid_lineage="NOT_ESTABLISHED",
            inference_admission="NOT_GRANTED",scientific_qualification="NOT_RUN")


def capture_expected_torch_cpu_state(module,*,expected,max_manifest_bytes,max_hashed_bytes,
                                     chunk_bytes,cancel):
    """Compare actual observed bytes to a separately SUPPLIED, not self-certified, expectation.

    Registration/provenance of that expectation and actual checkpoint loading are
    external prerequisites. This function loads no checkpoint and invokes no forward.
    """
    expected=_checked_expectation(expected)
    capture=capture_torch_cpu_state(module,max_manifest_bytes=max_manifest_bytes,
        max_hashed_bytes=max_hashed_bytes,chunk_bytes=chunk_bytes,cancel=cancel)
    try:
        return ExpectedTorchStateCapture._from_verified_capture(capture,expected)
    except BaseException:
        capture.close()
        raise
