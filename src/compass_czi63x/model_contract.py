"""Model receipt metadata guards for T04, not an actual model loader.

T13 must still verify real bytes, loaded tensors, runtime and frozen request in
the current worker. Parsing this record never qualifies a model or method.
"""
from dataclasses import dataclass
import json
from .contracts import canonical, closed, require, text
from .records import environment, sha, strings

FIELDS = {"id", "model_artifact_id", "target", "model_type", "expected_file_sha256",
          "actual_file_sha256", "expected_tensor_digest", "actual_tensor_digest",
          "resolved_artifact_id", "runtime_lock_sha256", "dtype", "device_profile_id",
          "missing_keys", "unexpected_keys", "shape_mismatches", "status", "environment_kind"}
REQUEST_FIELDS = {"model_artifact_id", "target", "model_type", "expected_file_sha256",
                  "expected_tensor_digest", "runtime_lock_sha256", "dtype", "device_profile_id"}


@dataclass(frozen=True)
class ModelLoadRecord:
    data_json: str

    @classmethod
    def from_dict(cls, value):
        closed(value, FIELDS)
        require(all(text(value[k]) for k in ["id", "model_artifact_id", "model_type", "dtype", "device_profile_id"]),
                "Model identity/runtime metadata обязательны.")
        require(isinstance(value["target"], str) and value["target"] in {"AF488", "AF647", "DAPI", "ANNOTATION"},
                "Неизвестный model target.")
        require(sha(value["runtime_lock_sha256"]) and environment(value["environment_kind"]),
                "Нужны явные runtime lock hash и environment.")
        hashes = ("expected_file_sha256", "actual_file_sha256", "expected_tensor_digest", "actual_tensor_digest")
        require(all(value[k] is None or sha(value[k]) for k in hashes), "Некорректный observed/expected hash.")
        require(value["resolved_artifact_id"] is None or text(value["resolved_artifact_id"]), "Некорректный resolved model ref.")
        require(all(strings(value[k]) for k in ["missing_keys", "unexpected_keys", "shape_mismatches"]), "Некорректные mismatch lists.")
        require(isinstance(value["status"], str) and value["status"] in {"VERIFIED", "MISMATCH", "UNAVAILABLE"},
                "Неподдерживаемый model load status.")
        if value["status"] == "VERIFIED":
            require(all(sha(value[k]) for k in hashes) and text(value["resolved_artifact_id"]), "VERIFIED требует полные actual identities.")
            require(value["expected_file_sha256"] == value["actual_file_sha256"] and
                    value["expected_tensor_digest"] == value["actual_tensor_digest"],
                    "Expected/actual model identities не совпадают.", code="MODEL_LOAD_MISMATCH")
            require(not any(value[k] for k in ["missing_keys", "unexpected_keys", "shape_mismatches"]),
                    "VERIFIED не допускает loader mismatches.", code="MODEL_LOAD_MISMATCH")
        if value["status"] == "UNAVAILABLE":
            require(value["actual_tensor_digest"] is None and value["resolved_artifact_id"] is None,
                    "UNAVAILABLE не может объявлять загруженные tensors/artifact.")
        return cls(canonical(value))

    def to_dict(self):
        return json.loads(self.data_json)

    def validate_frozen_request(self, request):
        """Compare supplied metadata only; does not prove actual worker loading."""
        closed(request, REQUEST_FIELDS)
        value = self.to_dict()
        require(value["status"] == "VERIFIED", "Нет verified model receipt.", code="MODEL_UNAVAILABLE")
        require(all(value[k] == request[k] for k in REQUEST_FIELDS),
                "Receipt не соответствует frozen model/runtime request.", code="MODEL_LOAD_MISMATCH")
        return True
