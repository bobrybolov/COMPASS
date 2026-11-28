"""Bounded loopback HTTP v1 administrative adapter, single SQLite writer.

No scientific job, model inference or arbitrary filesystem endpoint exists here.
"""
from __future__ import annotations
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import platform
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs, unquote, urlsplit
from .contracts import ContractError, canonical, closed, require, snapshot
from .registry import RegistryStore
from .source_registry import inventory_view
from .error_contract import ErrorRecord
from .metadata_contract import MetadataDictionary
from .sources import SourceError, load_profile, parse_json
from .artifact_store import ArtifactStore, digest
from .artifact_profile import profile_validators
from .job_store import JobStore
from .runtime_contract import runtime_catalog, resource_observation
from .resource_store import ResourceStore
from .import_selection_store import ImportSelectionStore

API_SCHEMA = "compass.api/1"
BODY_LIMIT = 65536


class AppHTTPServer(HTTPServer):
    allow_reuse_address = False

    def __init__(self, *, root, workspace, expected_fingerprint, environment_kind, token, port=0,
                 byte_dispatch_configuration=None, native_metadata_dispatch_configuration=None,
                 native_plane_dispatch_configuration=None, input_copy_dispatch_configuration=None,
                 native_collection_dispatch_configuration=None, selected_input_observation_configuration=None):
        require(type(port) is int and 0 <= port <= 65535, "Нужен допустимый loopback port.")
        require(isinstance(token, str) and token.isascii() and 32 <= len(token) <= 4096 and not any(c.isspace() for c in token),
                "Некорректный API token.")
        self.token = token
        self.source_root = Path(root).resolve()
        self.profile = load_profile(self.source_root, expected_fingerprint=expected_fingerprint)
        self.metadata_dictionary = MetadataDictionary.from_profile(self.profile, revision="1.1")
        self.runtime_catalog = runtime_catalog(root, expected_fingerprint)
        self.registry = RegistryStore(workspace, environment_kind=environment_kind)
        self.artifacts = None
        self.jobs = None
        self.resources = None
        self.import_selections = None
        self.byte_queue_closing = False
        self.byte_queue = None
        self.byte_queue_error = None
        self.native_metadata_queue_closing = False
        self.native_metadata_queue = None
        self.native_metadata_queue_error = None
        self.native_plane_queue_closing = False
        self.native_plane_queue = None
        self.native_plane_queue_error = None
        self.native_collection_queue_closing = False
        self.native_collection_queue = None
        self.native_collection_queue_error = None
        self.input_copy_queue_closing = False
        self.input_copy_queue = None
        self.input_copy_queue_error = None
        self.selected_input_observation_configuration = None
        self.selected_input_observation_error = None
        try:
            from .workspace_identity import WorkspaceIdentityStore
            self.workspace_identity = WorkspaceIdentityStore(self.registry,
                namespace_id=self.profile.project_id, source_fingerprint=self.profile.source_fingerprint)
            super().__init__(("127.0.0.1", port), Handler)
            if selected_input_observation_configuration is not None:
                try:
                    from .selected_input_observation import SelectedInputObservationConfiguration
                    from .artifact_staging import read_regular
                    value = (selected_input_observation_configuration
                        if isinstance(selected_input_observation_configuration, dict)
                        else parse_json(read_regular(Path(selected_input_observation_configuration), limit=65536),
                                        "selected input observation configuration"))
                    config = SelectedInputObservationConfiguration.from_dict(value)
                    body = config.to_dict()
                    require(body["namespace_id"] == self.profile.project_id
                            and body["source_fingerprint"] == self.profile.source_fingerprint
                            and body["environment_kind"] == self.registry.environment_kind,
                            "Observation configuration belongs to another source/namespace.",
                            code="SELECTED_INPUT_OBSERVATION_CONTEXT_MISMATCH", status=409)
                    self.selected_input_observation_configuration = config
                except (ContractError, SourceError, OSError) as error:
                    self.selected_input_observation_error = getattr(error, "code",
                        "SELECTED_INPUT_OBSERVATION_CONFIGURATION_UNAVAILABLE")
            if byte_dispatch_configuration is not None:
                try:
                    from .byte_io_controller import ByteQueueController
                    self.byte_queue = ByteQueueController(self, byte_dispatch_configuration)
                except (ContractError, SourceError, OSError) as error:
                    self.byte_queue_error = getattr(error, "code", "BYTE_QUEUE_CONFIGURATION_UNAVAILABLE")
            if native_metadata_dispatch_configuration is not None:
                try:
                    from .native_metadata_controller import NativeMetadataQueueController
                    self.native_metadata_queue = NativeMetadataQueueController(self, native_metadata_dispatch_configuration)
                except (ContractError, SourceError, OSError) as error:
                    self.native_metadata_queue_error = getattr(error, "code", "NATIVE_METADATA_QUEUE_CONFIGURATION_UNAVAILABLE")
            if native_plane_dispatch_configuration is not None:
                try:
                    from .native_plane_controller import NativePlaneQueueController
                    self.native_plane_queue = NativePlaneQueueController(self, native_plane_dispatch_configuration)
                except (ContractError, SourceError, OSError) as error:
                    self.native_plane_queue_error = getattr(error, "code", "NATIVE_PLANE_QUEUE_CONFIGURATION_UNAVAILABLE")
            if native_collection_dispatch_configuration is not None:
                try:
                    from .native_plane_collection_controller import NativeCollectionQueueController
                    self.native_collection_queue = NativeCollectionQueueController(self, native_collection_dispatch_configuration)
                except (ContractError, SourceError, OSError) as error:
                    self.native_collection_queue_error = getattr(error, "code", "NATIVE_COLLECTION_QUEUE_CONFIGURATION_UNAVAILABLE")
            if input_copy_dispatch_configuration is not None:
                try:
                    from .input_copy_controller import InputCopyQueueController
                    self.input_copy_queue = InputCopyQueueController(self, input_copy_dispatch_configuration)
                except (ContractError, SourceError, OSError) as error:
                    self.input_copy_queue_error = getattr(error, "code", "INPUT_COPY_QUEUE_CONFIGURATION_UNAVAILABLE")
        except Exception:
            self.registry.close()
            raise

    def artifact_store(self):
        if self.artifacts is None:
            from .byte_io_profile import byte_report_validators
            from .native_metadata_profile import native_metadata_report_validators
            from .native_plane_profile import native_plane_report_validators
            from .native_plane_snapshot_profile import snapshot_validators
            from .native_plane_collection_profile import collection_validators
            from .input_copy_profile import input_copy_report_validators
            self.artifacts = ArtifactStore(self.registry, validators=profile_validators(self.profile) |
                                           byte_report_validators(self.registry, self.profile) |
                                           native_metadata_report_validators(self.registry,self.profile) |
                                           native_plane_report_validators(self.registry,self.profile) |
                                           snapshot_validators(self.registry,self.profile) |
                                           collection_validators(self.registry,self.profile) |
                                           input_copy_report_validators(self.registry,self.profile))
        return self.artifacts

    def job_store(self):
        if self.jobs is None:
            self.jobs = JobStore(self.registry, self.artifact_store(), profile=self.profile, resources=self.resource_store())
            self.jobs.leases.reconcile()
        return self.jobs

    def recorded_job_spec(self, job_id):
        """GET original spec without initializing queue, resources or reconciliation."""
        from .contracts import identifier
        from .queue_contract import JobSpec
        require(identifier(job_id) and len(job_id) <= 256,
                "Job не найден.", code="JOB_NOT_FOUND", status=404)
        if self.jobs is not None:
            # Existing immutable SELECT accessor; do not call job_store() here.
            return self.jobs.spec(job_id)
        exists = self.registry.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='application_jobs'").fetchone()
        require(exists is not None, "Job не найден.", code="JOB_NOT_FOUND", status=404)
        row = self.registry.db.execute(
            "SELECT spec FROM application_jobs WHERE id=?", (job_id,)).fetchone()
        require(row is not None, "Job не найден.", code="JOB_NOT_FOUND", status=404)
        require(type(row[0]) is str, "Original job spec must be strict SQLite TEXT.",
                code="JOB_SPEC_INVALID", status=409)
        return JobSpec.from_dict(parse_json(row[0].encode("utf-8"), "recorded JobSpec")).to_dict()

    def resource_store(self):
        if self.resources is None:
            self.resources = ResourceStore(self.registry, source_fingerprint=self.profile.source_fingerprint)
        return self.resources

    def import_selection_store(self):
        if self.import_selections is None:
            self.import_selections = ImportSelectionStore(self.registry, namespace_id=self.profile.project_id,
                                                         source_fingerprint=self.profile.source_fingerprint)
        return self.import_selections

    def byte_queue_status(self):
        if self.byte_queue is not None:
            return self.byte_queue.status()
        return dict(schema_version="byte-queue-status/1",
            configuration_state="BLOCKED" if self.byte_queue_error else "NOT_CONFIGURED",
            configuration_revision=None, source_fingerprint=self.profile.source_fingerprint,
            namespace_id=self.profile.project_id, environment_kind=self.registry.environment_kind,
            operation="verify-declared-source-bytes/1", scope="SOURCE_BYTE_IO",
            dispatch_state="BLOCKED" if self.byte_queue_error else "ADMISSION_CLOSED",
            reason_code=self.byte_queue_error or "BYTE_QUEUE_CONFIGURATION_REQUIRED",
            last_job_id=None, started_attempts=0, terminal_attempts=0, max_attempts=None,
            bound_policy_revision=None, scientific_dispatch="NOT_QUALIFIED", native_czi_decoder="NOT_RUN")

    def native_metadata_queue_status(self):
        if self.native_metadata_queue is not None:
            return self.native_metadata_queue.status()
        from .native_metadata_queue_status import NativeMetadataQueueStatus
        return NativeMetadataQueueStatus.from_dict(dict(schema_version="native-metadata-queue-status/1",
            configuration_state="BLOCKED" if self.native_metadata_queue_error else "NOT_CONFIGURED",
            configuration_revision=None, source_fingerprint=self.profile.source_fingerprint,
            namespace_id=self.profile.project_id, environment_kind=self.registry.environment_kind,
            operation="capture-declared-source-native-metadata/1", scope="NATIVE_METADATA_IO",
            dispatch_state="BLOCKED" if self.native_metadata_queue_error else "ADMISSION_CLOSED",
            reason_code=self.native_metadata_queue_error or "NATIVE_METADATA_QUEUE_CONFIGURATION_REQUIRED",
            last_job_id=None, started_attempts=0, terminal_attempts=0, max_attempts=None,
            bound_policy_revision=None, scientific_dispatch="NOT_QUALIFIED",
            native_metadata_scope="DECLARED_METADATA_ONLY", pixel_dispatch="NOT_GRANTED",
            runtime_qualification="NOT_ESTABLISHED_BY_CONFIGURATION")).to_dict()

    def native_plane_queue_status(self):
        if self.native_plane_queue is not None:
            return self.native_plane_queue.status()
        from .native_plane_queue_status import NativePlaneQueueStatus
        return NativePlaneQueueStatus.from_dict(dict(schema_version="native-plane-queue-status/1",
            configuration_state="BLOCKED" if self.native_plane_queue_error else "NOT_CONFIGURED",
            configuration_revision=None, source_fingerprint=self.profile.source_fingerprint,
            namespace_id=self.profile.project_id, environment_kind=self.registry.environment_kind,
            operation="observe-declared-source-native-plane/1", scope="NATIVE_PLANE_IO",
            dispatch_state="BLOCKED" if self.native_plane_queue_error else "ADMISSION_CLOSED",
            reason_code=self.native_plane_queue_error or "NATIVE_PLANE_QUEUE_CONFIGURATION_REQUIRED",
            last_job_id=None, started_attempts=0, terminal_attempts=0, max_attempts=None,
            bound_policy_revision=None, scientific_dispatch="NOT_QUALIFIED",
            native_plane_scope="NATIVE_NONMOSAIC_GRAY16_ONE_PLANE_ONLY", pixel_dispatch="RESOURCE_ADMISSION_REQUIRED", array_delivery="NOT_INCLUDED",
            runtime_qualification="NOT_ESTABLISHED_BY_CONFIGURATION")).to_dict()

    def native_collection_queue_status(self):
        controller = getattr(self, "native_collection_queue", None)
        if controller is not None:
            return controller.status()
        from .native_plane_collection_queue_status import NativeCollectionQueueStatus
        error = getattr(self, "native_collection_queue_error", None)
        supported = self.registry.environment_kind in {"REAL", "SYNTHETIC"}
        return NativeCollectionQueueStatus.from_dict(dict(
            schema_version="native-plane-collection-queue-status/1",
            configuration_state="BLOCKED" if error else "NOT_CONFIGURED",
            configuration_revision=None, source_fingerprint=self.profile.source_fingerprint,
            namespace_id=self.profile.project_id, environment_kind=self.registry.environment_kind,
            workspace_revision=self.workspace_identity.read()["revision"],
            operation="capture-declared-source-native-plane-collection/1", scope="NATIVE_PLANE_COLLECTION_IO",
            dispatch_state="BLOCKED" if error else "ADMISSION_CLOSED",
            reason_code=error or "NATIVE_COLLECTION_QUEUE_CONFIGURATION_REQUIRED",
            last_job_id=None, started_attempts=0, terminal_attempts=0, max_attempts=None,
            bound_policy_revision=None, scientific_dispatch="NOT_QUALIFIED",
            native_collection_scope="NATIVE_NONMOSAIC_GRAY16_EXPLICIT_ORDERED_COLLECTION_ONLY",
            pixel_dispatch="RESOURCE_ADMISSION_REQUIRED", array_delivery="NOT_INCLUDED",
            runtime_qualification="NOT_ESTABLISHED_BY_CONFIGURATION",
            enqueue_method="POST", enqueue_path="/v1/jobs",
            enqueue_capability="SOURCE_FENCED_CREATE_COMMAND_SUPPORTED" if supported else "UNSUPPORTED_NAMESPACE",
            enqueue_reason_code=None if supported else "NATIVE_COLLECTION_REQUIRES_REAL_OR_SYNTHETIC_NAMESPACE")).to_dict()

    def input_copy_queue_status(self):
        if self.input_copy_queue is not None:
            return self.input_copy_queue.status()
        from .input_copy_queue_status import InputCopyQueueStatus
        return InputCopyQueueStatus.from_dict(dict(schema_version="input-copy-queue-status/1",
            configuration_state="BLOCKED" if self.input_copy_queue_error else "NOT_CONFIGURED",
            configuration_revision=None, source_fingerprint=self.profile.source_fingerprint,
            namespace_id=self.profile.project_id, environment_kind=self.registry.environment_kind,
            operation="copy-declared-source-to-input-cache/1", scope="INPUT_CACHE_COPY_IO",
            dispatch_state="BLOCKED" if self.input_copy_queue_error else "ADMISSION_CLOSED",
            reason_code=self.input_copy_queue_error or "INPUT_COPY_QUEUE_CONFIGURATION_REQUIRED",
            last_job_id=None, started_attempts=0, terminal_attempts=0, max_attempts=None,
            bound_policy_revision=None, scientific_dispatch="NOT_QUALIFIED",
            copy_scope="DECLARED_SOURCE_BYTES_TO_PRIVATE_LOCAL_CACHE_ONLY",
            copy_dispatch="RESOURCE_ADMISSION_REQUIRED", source_registration="NOT_PERFORMED",
            native_decoder="NOT_GRANTED", array_delivery="NOT_INCLUDED",
            runtime_qualification="NOT_ESTABLISHED_BY_CONFIGURATION")).to_dict()

    def service_actions(self):
        if self.byte_queue is not None:
            try:
                self.byte_queue.tick()
            except Exception as error:
                self.byte_queue.state = "BLOCKED"
                self.byte_queue.reason = getattr(error, "code", "BYTE_QUEUE_CONTROLLER_FAILURE")
                self.byte_queue.enabled = False

        if self.native_metadata_queue is not None:
            try:
                self.native_metadata_queue.tick()
            except Exception as error:
                self.native_metadata_queue.state = "BLOCKED"
                self.native_metadata_queue.reason = getattr(error, "code", "NATIVE_METADATA_QUEUE_CONTROLLER_FAILURE")
                self.native_metadata_queue.enabled = False

        if self.native_plane_queue is not None:
            try:
                self.native_plane_queue.tick()
            except Exception as error:
                self.native_plane_queue.state = "BLOCKED"
                self.native_plane_queue.reason = getattr(error, "code", "NATIVE_PLANE_QUEUE_CONTROLLER_FAILURE")
                self.native_plane_queue.enabled = False

        if self.native_collection_queue is not None:
            try:
                self.native_collection_queue.tick()
            except Exception as error:
                self.native_collection_queue.state = "BLOCKED"
                self.native_collection_queue.reason = getattr(error, "code", "NATIVE_COLLECTION_QUEUE_CONTROLLER_FAILURE")
                self.native_collection_queue.enabled = False

        if self.input_copy_queue is not None:
            try:
                self.input_copy_queue.tick()
            except Exception as error:
                self.input_copy_queue.state = "BLOCKED"
                self.input_copy_queue.reason = getattr(error, "code", "INPUT_COPY_QUEUE_CONTROLLER_FAILURE")
                self.input_copy_queue.enabled = False

    def shutdown(self):
        self.byte_queue_closing = True
        self.native_metadata_queue_closing = True
        self.native_plane_queue_closing = True
        self.native_collection_queue_closing = True
        self.input_copy_queue_closing = True
        return super().shutdown()

    def server_close(self):
        self.byte_queue_closing = True
        self.native_metadata_queue_closing = True
        self.native_plane_queue_closing = True
        self.native_collection_queue_closing = True
        self.input_copy_queue_closing = True
        super().server_close()
        self.registry.close()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "COMPASS"
    sys_version = ""

    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, *args):
        pass  # Never log tokens, command bodies or source paths.

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def _send(self, status, value=None, *, revision=None):
        data = b"" if value is None else canonical(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Compass-Schema", API_SCHEMA)
        if revision is not None:
            self.send_header("ETag", '"' + revision + '"')
        self.end_headers()
        if data:
            self.wfile.write(data)

    def _report_bytes(self, data, receipt):
        revision = receipt.sha256
        unchanged = self.headers.get("If-None-Match") == '"' + revision + '"'
        self.send_response(304 if unchanged else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", "0" if unchanged else str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Compass-Schema", "report-file-bytes/1")
        self.send_header("ETag", '"' + revision + '"')
        self.send_header("X-Compass-Chunk-Receipt", receipt.data_json)
        self.end_headers()
        if not unchanged:
            self.wfile.write(data)

    def _snapshot(self, value):
        if self.headers.get("If-None-Match") == '"' + value["revision"] + '"':
            self._send(304, revision=value["revision"])
        else:
            self._send(200, value, revision=value["revision"])

    def _body(self):
        require(self.headers.get("Content-Type", "").split(";", 1)[0].strip() == "application/json",
                "Нужен application/json.", status=415)
        require(self.headers.get("Transfer-Encoding") is None, "Chunked commands не поддерживаются.")
        lengths = self.headers.get_all("Content-Length") or []
        require(len(lengths) == 1 and lengths[0].isdigit(), "Нужен однозначный Content-Length.")
        length = int(lengths[0])
        require(0 < length <= BODY_LIMIT, "Command превышает byte limit.", code="COMMAND_TOO_LARGE", status=413)
        raw = self.rfile.read(length)
        require(len(raw) == length, "Неполная команда.")
        return parse_json(raw, "command")

    def _error(self, exc):
        value = {"schema_version": "error-envelope/1", "error": ErrorRecord.from_dict(exc.to_dict()).to_dict()}
        if exc.status == 409:
            reader = getattr(self, "conflict_snapshot", None)
            try:
                value["current_snapshot"] = self.server.registry.read() if reader is None else reader()
            except Exception as snapshot_error:
                # A secondary read failure must not replace the primary diagnosis
                # with a broken connection or an unrelated aggregate snapshot.
                record = value["error"]
                details = dict(record.get("details", {}))
                code = getattr(snapshot_error, "code", None)
                details["conflict_snapshot"] = dict(state="UNAVAILABLE",
                    error_type=type(snapshot_error).__name__,
                    error_code=code if isinstance(code, str) and len(code) <= 256 else None)
                record["details"] = details
                value["error"] = ErrorRecord.from_dict(record).to_dict()
        self._send(exc.status, value)

    def _dispatch(self, method):
        # Also cover disconnects while an error envelope is being sent.
        # A closed transport cannot receive a second storage-error response.
        try:
            self._dispatch_request(method)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True

    def _dispatch_request(self, method):
        self.conflict_snapshot = None
        try:
            supplied = self.headers.get("Authorization", "")
            require(supplied.isascii() and hmac.compare_digest(supplied, "Bearer " + self.server.token),
                    "Доступ требует local API token.", code="UNAUTHORIZED", status=401)
            url = urlsplit(self.path)
            parts = [unquote(x) for x in url.path.split("/") if x]
            require(all(x not in {".", ".."} and "/" not in x for x in parts), "Недопустимый route.", status=404)
            if method == "GET":
                self._get(parts, parse_qs(url.query, keep_blank_values=True))
            else:
                require(not url.query, "Command query overrides запрещены.")
                self._check_workspace_recipient()
                self._mutate(method, parts, self._body())
        except ContractError as exc:
            self._error(exc)
        except SourceError:
            self._error(ContractError("INVALID_JSON", "Проверьте JSON и source revision."))
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            raise
        except OSError:
            self._error(ContractError("ARTIFACT_IO_UNAVAILABLE", "Не удалось проверить artifact storage.",
                                      category="RESOURCE", retryable=False, stage="artifact-storage", status=503))
        except (KeyError, TypeError, ValueError):
            self._error(ContractError("INVALID_CONTRACT", "Неверный тип или поле команды."))

    def _check_workspace_recipient(self):
        from .workspace_identity import HEADER
        from .records import sha
        values = self.headers.get_all(HEADER) or []
        require(len(values) <= 1 and (not values or sha(values[0])),
                "Нужен один точный workspace recipient revision.")
        if values:
            current = self.server.workspace_identity.read()
            self.conflict_snapshot = lambda: current
            require(values[0] == current["revision"],
                    "Получатель изменился; исходный запрос сохранён без переназначения.",
                    code="WORKSPACE_RECIPIENT_MISMATCH", status=409, stage="workspace-identity")

    def _require_bound_workspace_revision(self, expected):
        from .workspace_identity import HEADER
        workspace = self.server.workspace_identity.read()
        self.conflict_snapshot = lambda: workspace
        values = self.headers.get_all(HEADER) or []
        require(len(values) == 1 and values[0] == expected == workspace["revision"],
            "This source-proof request requires one exact workspace recipient header and body binding.",
            code="WORKSPACE_RECIPIENT_MISMATCH", status=409, stage="workspace-identity")
        return workspace

    def _get(self, parts, query):
        registry = self.server.registry
        attempt_route=len(parts)==4 and parts[:2]==["v1","jobs"] and parts[3]=="attempts"
        require(not query or parts == ["v1", "events"] or attempt_route, "Неизвестные query parameters.")
        if attempt_route:
            from .job_attempt_view import read_recorded_attempt_page
            require(set(query)=={"after_fence","limit"} and all(len(v)==1 for v in query.values()),
                    "Explicit after_fence and limit are required.",code="JOB_ATTEMPT_CURSOR_INVALID")
            require(all(v[0].isascii() and v[0].isdecimal() and len(v[0])<=19 for v in query.values()),
                    "Attempt cursors must be bounded nonnegative integers.",code="JOB_ATTEMPT_CURSOR_INVALID")
            self._snapshot(read_recorded_attempt_page(self.server.job_store(),parts[2],
                after_fence=int(query["after_fence"][0]),limit=int(query["limit"][0])))
            return
        if parts == ["v1", "profiles", "source"]:
            p = self.server.profile
            self._snapshot(snapshot("source-profile", p.profile_sha256, "DOCUMENT_ONLY", p.to_dict()))
            return
        if parts == ["v1", "profiles", "metadata-dictionary"]:
            data = self.server.metadata_dictionary.to_dict()
            self._snapshot(snapshot("metadata-dictionary", data["dictionary_sha256"], "DOCUMENT_ONLY", data))
            return
        if parts == ["v1", "jobs"]:
            self._snapshot(self.server.job_store().read())
            return
        if len(parts) == 3 and parts[:2] == ["v1", "jobs"]:
            self._snapshot(self.server.job_store().read(parts[2]))
            return
        if len(parts) == 4 and parts[:2] == ["v1", "jobs"] and parts[3] == "control":
            self._snapshot(self.server.job_store().control_read(parts[2]))
            return
        if len(parts) == 4 and parts[:2] == ["v1", "jobs"] and parts[3] == "spec":
            data = self.server.recorded_job_spec(parts[2])
            self._snapshot(snapshot("job-spec/" + parts[2], digest(data), registry.environment_kind, data))
            return
        if parts == ["v1", "artifacts"]:
            rows = self.server.artifact_store().list()
            data = {"artifacts": rows, "scientific_qualification": "NOT_RUN",
                    "binary_transport": "NOT_IMPLEMENTED"}
            self._snapshot(snapshot("artifacts", digest(data), registry.environment_kind, data))
            return
        if len(parts) == 3 and parts[:2] == ["v1", "artifacts"]:
            data = self.server.artifact_store().get(parts[2])
            self._snapshot(snapshot("artifact/" + parts[2], digest(data), registry.environment_kind, data))
            return
        if len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "report":
            self._check_workspace_recipient()
            from .artifact_report import read_artifact_report
            store = self.server.artifact_store()
            def current_artifact():
                current = store.get(parts[2])
                return snapshot("artifact/" + parts[2], digest(current), registry.environment_kind, current)
            self.conflict_snapshot = current_artifact
            data = read_artifact_report(store, parts[2])
            self._snapshot(snapshot("artifact-report/" + parts[2], digest(data), registry.environment_kind, data))
            return
        if parts == ["v1", "registry"]:
            self._snapshot(registry.read())
            return
        if len(parts) == 4 and parts[:3] == ["v1", "registry", "revisions"]:
            self._snapshot(registry.read(parts[3]))
            return
        if len(parts) == 4 and parts[:2] == ["v1", "experiments"] and parts[3] == "membership":
            state = registry.read()
            require(parts[2] in state["data"]["experiments"], "Experiment не найден.", code="NOT_FOUND", status=404)
            experiment = state["data"]["experiments"][parts[2]]
            units = {state["data"]["projects"][slot["project_id"]]["biological_unit_id"]
                     for slot in experiment["slots"] if slot["project_id"] is not None}
            self._snapshot(snapshot("membership/" + parts[2], state["revision"], registry.environment_kind,
                {"experiment_id": parts[2], "slots": experiment["slots"], "biological_n": len(units),
                 "expected_project_count": 8, "common_release_id": experiment["common_release_id"]}))
            return
        if len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] == "sources":
            state = registry.read()
            self._snapshot(snapshot("sources/" + parts[2], state["revision"], registry.environment_kind,
                                    inventory_view(state["data"], parts[2])))
            return
        if len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] == "import-selections":
            require(not query, "Import selection query не поддерживается.")
            self._snapshot(self.server.import_selection_store().read(parts[2]))
            return
        if parts == ["v1", "events"]:
            require(set(query) <= {"from_seq"} and all(len(v) == 1 for v in query.values()), "Некорректный event cursor.")
            raw = query.get("from_seq", ["0"])[0]
            require(raw.isdigit(), "Event cursor должен быть неотрицательным целым.")
            cursor = int(raw)
            require(cursor <= 2**63 - 1, "Event cursor превышает supported range.")
            latest = registry.latest_event_seq()
            if cursor > latest:
                self._send(200, {"schema_version": "event-batch/1", "events": [],
                                 "last_seq": latest, "snapshot_required": True})
                return
            events = registry.events(cursor, limit=1000)
            self._send(200, {"schema_version": "event-batch/1", "events": events,
                             "last_seq": events[-1]["seq"] if events else cursor, "snapshot_required": False})
            return
        state = registry.read()
        if len(parts) in {2, 3} and parts[:1] == ["v1"] and parts[1] in {"projects", "experiments"}:
            values = state["data"][parts[1]]
            if len(parts) == 3:
                require(parts[2] in values, "Запись не найдена.", code="NOT_FOUND", status=404)
                data = values[parts[2]]
            else:
                data = {"items": list(values.values()), "expected_design": state["data"]["expected_design"],
                        "biological_n": state["data"]["biological_n"]}
            self._snapshot(snapshot("/".join(parts[1:]), state["revision"], registry.environment_kind, data))
            return
        if parts == ["v1", "platform", "selected-input-observation"]:
            from .selected_input_observation import capability
            value = capability(self.server.selected_input_observation_configuration,
                namespace_id=self.server.profile.project_id,
                source_fingerprint=self.server.profile.source_fingerprint,
                environment_kind=registry.environment_kind, error=self.server.selected_input_observation_error)
            self._snapshot(snapshot("selected-input-observation-status", digest(value),
                                    registry.environment_kind, value))
            return
        if parts == ["v1", "platform", "workspace"]:
            self._snapshot(self.server.workspace_identity.read())
            return
        if parts == ["v1", "platform", "native-metadata-queue"]:
            data = self.server.native_metadata_queue_status()
            self._snapshot(snapshot("platform/native-metadata-queue", digest(data), registry.environment_kind, data))
            return
        if parts == ["v1", "platform", "native-plane-collection-queue"]:
            require(not query, "Collection queue query overrides forbidden.")
            value = self.server.native_collection_queue_status()
            self._snapshot(snapshot("platform/native-plane-collection-queue", digest(value),
                                    self.server.registry.environment_kind, value))
            return

        if parts == ["v1", "platform", "native-plane-queue"]:
            data = self.server.native_plane_queue_status()
            self._snapshot(snapshot("platform/native-plane-queue", digest(data), registry.environment_kind, data))
            return
        if parts == ["v1", "platform", "input-copy-queue"]:
            data = self.server.input_copy_queue_status()
            self._snapshot(snapshot("platform/input-copy-queue", digest(data), registry.environment_kind, data))
            return
        if parts == ["v1", "platform", "byte-queue"]:
            data = self.server.byte_queue_status()
            self._snapshot(snapshot("platform/byte-queue", digest(data), registry.environment_kind, data))
            return
        if parts == ["v1", "platform", "environments"]:
            data = self.server.runtime_catalog
            self._snapshot(snapshot("platform/environments", digest(data), "DOCUMENT_ONLY", data))
            return
        if parts == ["v1", "platform", "admission"]:
            self._snapshot(self.server.resource_store().read())
            return
        if parts == ["v1", "platform", "resources"]:
            data = resource_observation(registry.directory, registry.filesystem)
            self._snapshot(snapshot("platform/resources", digest(data), registry.environment_kind, data))
            return
        if parts == ["v1", "platform"]:
            self._send(200, {"schema_version": "platform/1", "python": platform.python_version(),
                             "os": platform.system(), "architecture": platform.machine(),
                             "sqlite": sqlite3.sqlite_version, "registry_filesystem": registry.filesystem,
                             "scientific_runtime_qualification": "NOT_QUALIFIED",
                             "capabilities": ["SOURCE_PROFILE", "REGISTRY", "EVENT_REPLAY"]})
            return
        raise ContractError("UNSUPPORTED_ENDPOINT", "Этот endpoint ещё не реализован.",
                            status=501, category="SUPPORT", stage="api")

    def _mutate(self, method, parts, command):
        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] == "selected-input-observations":
            from .selected_input_observation import SelectedInputObservationRequest, observe_selected_inputs
            request = SelectedInputObservationRequest.from_dict(command)
            workspace = self._require_bound_workspace_revision(request.to_dict()["workspace_revision"])
            self.conflict_snapshot = self.server.registry.read
            require(self.server.selected_input_observation_configuration is not None,
                    "Explicit selected-input observation configuration required.",
                    code=self.server.selected_input_observation_error or "SELECTED_INPUT_OBSERVATION_CONFIGURATION_REQUIRED",
                    status=503, category="SUPPORT")
            result = observe_selected_inputs(configuration=self.server.selected_input_observation_configuration,
                request=request, profile=self.server.profile, registry=self.server.registry,
                selections=self.server.import_selection_store(), project_id=parts[2],
                workspace_revision=workspace["revision"])
            self._snapshot(snapshot("selected-input-observation/" + request.to_dict()["request_id"],
                result.sha256, self.server.registry.environment_kind, result.to_dict()))
            return
        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] == "source-read-receipt-views":
            from .source_read_receipt_view import SourceReadReceiptRequest
            from .source_read_receipt_read import read_source_read_receipt
            request = SourceReadReceiptRequest.from_dict(command)
            workspace = self._require_bound_workspace_revision(request.to_dict()["expected_workspace_revision"])
            self.conflict_snapshot = self.server.registry.read
            self._snapshot(read_source_read_receipt(registry=self.server.registry, profile=self.server.profile,
                workspace_revision=workspace["revision"], project_id=parts[2], request=request))
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "native-producer-proof":
            from .native_producer_proof import NativeProducerProofRequest, read_native_producer_proof
            request = NativeProducerProofRequest.from_dict(command)
            workspace = self._require_bound_workspace_revision(request.to_dict()["expected_workspace_revision"])
            self._snapshot(read_native_producer_proof(registry=self.server.registry, profile=self.server.profile,
                workspace_revision=workspace["revision"], artifact_id=parts[2], request=request))
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] == "source-read-publications":
            from .contracts import validate_command
            from .native_source_publication_contract import NativeSourcePublicationRequest
            from .native_source_publication import publish_native_source_read
            validate_command(command)
            closed(command["payload"], {"request"})
            request = NativeSourcePublicationRequest.from_dict(command["payload"]["request"])
            workspace = self._require_bound_workspace_revision(request.to_dict()["expected_workspace_revision"])
            self.conflict_snapshot = self.server.registry.read
            result = publish_native_source_read(registry=self.server.registry, profile=self.server.profile,
                workspace_revision=workspace["revision"], project_id=parts[2], command=command,
                artifacts_factory=self.server.artifact_store)
            self._send(200, result, revision=result["new_revision"])
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] == "source-command-receipts":
            from .source_command_receipt import SourceCommandReceiptRequest, read_source_command_receipt
            request = SourceCommandReceiptRequest.from_dict(command)
            workspace = self.server.workspace_identity.read()
            self.conflict_snapshot = (lambda: workspace) if request.to_dict()["expected_workspace_revision"] != workspace["revision"] else self.server.registry.read
            result = read_source_command_receipt(self.server.registry,profile=self.server.profile,
                workspace_revision=workspace["revision"],project_id=parts[2],request=request)
            command_id=request.to_dict()["original_source_command"]["command_id"]
            self._snapshot(snapshot("source-command-receipt/"+parts[2]+"/"+command_id,
                result.sha256,self.server.registry.environment_kind,result.to_dict()))
            return

        if method == "POST" and len(parts) == 6 and parts[:2] == ["v1", "projects"] and parts[3] == "sources" and parts[5] == "copy-lineage":
            from .source_copy_lineage import SourceCopyLineageRequest, read_source_copy_lineage
            request = SourceCopyLineageRequest.from_dict(command)
            workspace = self.server.workspace_identity.read()
            self.conflict_snapshot = (lambda: workspace) if request.to_dict()["expected_workspace_revision"] != workspace["revision"] else self.server.registry.read
            result = read_source_copy_lineage(self.server.registry,self.server.artifact_store(),
                profile=self.server.profile,workspace_revision=workspace["revision"],
                project_id=parts[2],source_id=parts[4],request=request)
            self._snapshot(snapshot("source-copy-lineage/"+parts[2]+"/"+parts[4],
                result.sha256,self.server.registry.environment_kind,result.to_dict()))
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "input-cache-location":
            from .input_copy_location_contract import InputCopyLocationRequest
            from .input_copy_location import observe_input_copy_location
            request = InputCopyLocationRequest.from_dict(command)
            current_workspace = self.server.workspace_identity.read()
            if request.to_dict()["expected_workspace_revision"] != current_workspace["revision"]:
                self.conflict_snapshot = lambda: current_workspace
            result = observe_input_copy_location(self.server.artifact_store(),profile=self.server.profile,
                environment_kind=self.server.registry.environment_kind,workspace_revision=current_workspace["revision"],
                artifact_id=parts[2],request=request)
            self._snapshot(snapshot("input-copy-location/"+parts[2],result.sha256,
                self.server.registry.environment_kind,result.to_dict()))
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] == "input-copy-preflight":
            from .input_copy_preflight import InputCopyPreflightRequest, preflight_input_copy
            request = InputCopyPreflightRequest.from_dict(command)
            workspace = self.server.workspace_identity.read()
            result = preflight_input_copy(profile=self.server.profile, registry=self.server.registry,
                project_id=parts[2], workspace_revision=workspace["revision"], request=request)
            self._snapshot(snapshot("input-copy-preflight/" + parts[2], result.sha256,
                self.server.registry.environment_kind, result.to_dict()))
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] in {"report-read-grants", "report-file-bytes"}:
            from .report_file_contract import ReportFileReadRequest, ReportFileChunkRequest
            from .report_file_read import build_report_read_grant, read_report_file_chunk
            workspace = self.server.workspace_identity.read()
            self.conflict_snapshot = lambda: workspace
            context = dict(profile=self.server.profile,
                environment_kind=self.server.registry.environment_kind, workspace_revision=workspace["revision"])
            if parts[3] == "report-read-grants":
                request = ReportFileReadRequest.from_dict(command)
                require(request.to_dict()["artifact_id"] == parts[2], "Original report artifact differs from route.",
                        code="REPORT_READ_GRANT_MISMATCH", status=409)
                grant = build_report_read_grant(self.server.artifact_store(), request=request, **context)
                self._snapshot(snapshot("report-file-grant/" + parts[2], grant.sha256,
                    self.server.registry.environment_kind, grant.to_dict()))
            else:
                request = ReportFileChunkRequest.from_dict(command)
                require(request.to_dict()["grant"]["request"]["artifact_id"] == parts[2],
                        "Original report artifact differs from route.", code="REPORT_READ_GRANT_MISMATCH", status=409)
                data, receipt = read_report_file_chunk(self.server.artifact_store(), request=request, **context)
                self._report_bytes(data, receipt)
            return

        if method == "POST" and parts == ["v1", "preparation-plans", "preview"]:
            from .preparation_plan_contract import PreparationPlanRequest, build_preparation_plan
            request = PreparationPlanRequest.from_dict(command)
            require(request.to_dict()["schema_version"] == "preparation-plan-request/2",
                    "HTTP preview requires an explicit original biological project ID in request/2.",
                    code="PREPARATION_PLAN_PROJECT_REQUIRED", status=409)
            require(request.to_dict()["environment_kind"] == self.server.registry.environment_kind,
                    "Preparation intent belongs to another server environment.",
                    code="PREPARATION_PLAN_CONTEXT_MISMATCH", status=409)
            value = build_preparation_plan(request, profile=self.server.profile).to_dict()
            result = snapshot("preparation-plan/" + value["plan_sha256"], digest(value),
                              self.server.registry.environment_kind, value)
            require(len(canonical(result).encode()) <= 2*1024*1024,
                    "Complete preparation plan exceeds HTTP capacity; no truncation.",
                    code="PREPARATION_PLAN_TRANSPORT_LIMIT", status=413)
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "subblock-fields":
            from .artifact_report import read_artifact_report
            from .native_metadata_report_contract import NativeMetadataReportView
            from .metadata_scalar_extraction import XmlExtractionLimits
            from .native_subblock_fields import read_saved_native_subblock_fields
            from .native_subblock_fields_view import NativeSubblockFieldsRequest
            request=NativeSubblockFieldsRequest.from_dict(command);options=request.to_dict()
            require(options["namespace_id"]==self.server.profile.project_id
                    and options["source_fingerprint"]==self.server.profile.source_fingerprint
                    and options["environment_kind"]==self.server.registry.environment_kind,
                    "Raw subblock view belongs to another server namespace/source.",
                    code="NATIVE_SUBBLOCK_CONTEXT_MISMATCH",status=409)
            store=self.server.artifact_store()
            def current_artifact():
                parent=store.get(parts[2])
                return snapshot("artifact/"+parts[2],digest(parent),self.server.registry.environment_kind,parent)
            self.conflict_snapshot=current_artifact
            report=NativeMetadataReportView.from_dict(read_artifact_report(store,parts[2]))
            request.require_report(report,dictionary=self.server.metadata_dictionary)
            value=read_saved_native_subblock_fields(report,dictionary=self.server.metadata_dictionary,
                xml_limits=XmlExtractionLimits.from_dict(options["xml_limits"]),start_record_index=options["start_record_index"],
                limit=options["limit"],max_field_occurrences=options["max_field_occurrences"]).to_dict()
            result=snapshot("native-subblock-fields/"+parts[2],digest(value),self.server.registry.environment_kind,value)
            require(len(canonical(result).encode())<=2*1024*1024,"Full subblock field view exceeds HTTP capacity; no truncation.",
                    code="NATIVE_SUBBLOCK_TRANSPORT_LIMIT",status=413,category="RESOURCE",stage="native-subblock-fields")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "metadata-context":
            from .artifact_report import read_artifact_report
            from .native_metadata_report_contract import NativeMetadataReportView
            from .native_context_xml_inventory import NativeContextInventoryLimits,inventory_saved_native_xml_context
            from .native_context_xml_view import NativeContextXmlRequest
            request=NativeContextXmlRequest.from_dict(command);options=request.to_dict()
            require(options["namespace_id"]==self.server.profile.project_id
                    and options["source_fingerprint"]==self.server.profile.source_fingerprint
                    and options["environment_kind"]==self.server.registry.environment_kind,
                    "Raw metadata context belongs to another server namespace/source.",
                    code="NATIVE_CONTEXT_XML_CONTEXT_MISMATCH",status=409)
            store=self.server.artifact_store()
            def current_artifact():
                parent=store.get(parts[2])
                return snapshot("artifact/"+parts[2],digest(parent),self.server.registry.environment_kind,parent)
            self.conflict_snapshot=current_artifact
            report=NativeMetadataReportView.from_dict(read_artifact_report(store,parts[2]))
            request.require_report(report,dictionary=self.server.metadata_dictionary)
            value=inventory_saved_native_xml_context(report,dictionary=self.server.metadata_dictionary,
                limits=NativeContextInventoryLimits.from_dict(options["limits"])).to_dict()
            result=snapshot("native-metadata-context/"+parts[2],digest(value),self.server.registry.environment_kind,value)
            require(len(canonical(result).encode())<=2*1024*1024,
                    "Full raw metadata context exceeds HTTP capacity; no truncation.",
                    code="NATIVE_CONTEXT_XML_TRANSPORT_LIMIT",status=413,category="RESOURCE",stage="metadata-context")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "channel-xml-inventory":
            from .artifact_report import read_artifact_report
            from .native_metadata_report_contract import NativeMetadataReportView
            from .native_channel_xml_inventory import NativeChannelInventoryLimits,inventory_saved_native_xml_channels
            from .native_channel_xml_view import NativeChannelXmlRequest
            request=NativeChannelXmlRequest.from_dict(command);options=request.to_dict()
            require(options["namespace_id"]==self.server.profile.project_id
                    and options["source_fingerprint"]==self.server.profile.source_fingerprint
                    and options["environment_kind"]==self.server.registry.environment_kind,
                    "Channel XML view belongs to another server namespace/source.",
                    code="NATIVE_CHANNEL_XML_CONTEXT_MISMATCH",status=409)
            store=self.server.artifact_store()
            def current_artifact():
                parent=store.get(parts[2])
                return snapshot("artifact/"+parts[2],digest(parent),self.server.registry.environment_kind,parent)
            self.conflict_snapshot=current_artifact
            report=NativeMetadataReportView.from_dict(read_artifact_report(store,parts[2]))
            request.require_report(report,dictionary=self.server.metadata_dictionary)
            value=inventory_saved_native_xml_channels(report,dictionary=self.server.metadata_dictionary,
                limits=NativeChannelInventoryLimits.from_dict(options["limits"])).to_dict()
            result=snapshot("native-channel-xml-inventory/"+parts[2],digest(value),self.server.registry.environment_kind,value)
            require(len(canonical(result).encode())<=2*1024*1024,
                    "Full channel XML view exceeds HTTP capacity; no truncation.",
                    code="NATIVE_CHANNEL_XML_TRANSPORT_LIMIT",status=413,category="RESOURCE",stage="channel-xml-inventory")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "native-plane-collection-header":
            from .native_plane_collection_view import NativeCollectionHeaderRequest
            from .native_plane_collection_read import read_native_collection_header
            request = NativeCollectionHeaderRequest.from_dict(command)
            store = self.server.artifact_store()
            # This endpoint reports recorded acceptance, not a new array-byte audit.
            self.conflict_snapshot = self.server.registry.read
            value = read_native_collection_header(profile=self.server.profile,
                registry=self.server.registry, artifacts=store, artifact_id=parts[2],
                request=request, workspace_revision=self.server.workspace_identity.read()["revision"])
            result = snapshot("native-plane-collection-header/" + parts[2], digest(value),
                              self.server.registry.environment_kind, value)
            require(len(canonical(result).encode()) <= 2 * 1024 * 1024,
                    "Complete collection metadata exceeds HTTP capacity; no truncation.",
                    code="NATIVE_COLLECTION_HEADER_TRANSPORT_LIMIT", status=413,
                    category="RESOURCE", stage="native-plane-collection-header")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "native-plane-snapshot-producer":
            from .native_plane_snapshot_producer import (
                NativePlaneSnapshotProducerRequest, read_native_plane_snapshot_producer)
            request = NativePlaneSnapshotProducerRequest.from_dict(command)
            store = self.server.artifact_store()
            def current_artifact():
                parent = store.get(parts[2])
                return snapshot("artifact/" + parts[2], digest(parent),
                                self.server.registry.environment_kind, parent)
            self.conflict_snapshot = current_artifact
            value = read_native_plane_snapshot_producer(
                profile=self.server.profile, registry=self.server.registry,
                artifacts=store, artifact_id=parts[2], request=request,
                workspace_revision=self.server.workspace_identity.read()["revision"])
            result = snapshot("native-plane-snapshot-producer/" + parts[2], digest(value),
                              self.server.registry.environment_kind, value)
            require(len(canonical(result).encode()) <= 2 * 1024 * 1024,
                    "Full snapshot producer metadata exceeds HTTP capacity; no truncation.",
                    code="NATIVE_SNAPSHOT_PRODUCER_TRANSPORT_LIMIT", status=413,
                    category="RESOURCE", stage="native-plane-snapshot-producer")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "native-plane-snapshot":
            from .native_plane_snapshot_view import NativePlaneSnapshotRequest
            from .native_plane_snapshot_read import read_native_plane_snapshot
            request = NativePlaneSnapshotRequest.from_dict(command)
            store = self.server.artifact_store()
            def current_artifact():
                parent = store.get(parts[2])
                return snapshot("artifact/" + parts[2], digest(parent),
                                self.server.registry.environment_kind, parent)
            self.conflict_snapshot = current_artifact
            value = read_native_plane_snapshot(profile=self.server.profile, registry=self.server.registry,
                artifacts=store, artifact_id=parts[2], request=request,
                workspace_revision=self.server.workspace_identity.read()["revision"])
            result = snapshot("native-plane-snapshot/" + parts[2], digest(value),
                              self.server.registry.environment_kind, value)
            require(len(canonical(result).encode()) <= 2 * 1024 * 1024,
                    "Full native snapshot metadata exceeds HTTP capacity; no truncation.",
                    code="NATIVE_SNAPSHOT_VIEW_TRANSPORT_LIMIT", status=413,
                    category="RESOURCE", stage="native-plane-snapshot")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "recorded-native-plane-support":
            from .native_plane_recorded_support_api import (RecordedNativePlaneSupportRequest,
                                                            read_registered_native_plane_support)
            request = RecordedNativePlaneSupportRequest.from_dict(command)
            options = request.to_dict()
            require(options["namespace_id"] == self.server.profile.project_id
                    and options["source_fingerprint"] == self.server.profile.source_fingerprint
                    and options["environment_kind"] == self.server.registry.environment_kind,
                    "Recorded support request belongs to another server source/workspace.",
                    code="NATIVE_PLANE_RECORDED_SUPPORT_CONTEXT_MISMATCH", status=409)
            store = self.server.artifact_store()
            def current_artifact():
                parent = store.get(parts[2])
                return snapshot("artifact/" + parts[2], digest(parent),
                                self.server.registry.environment_kind, parent)
            self.conflict_snapshot = current_artifact
            value = read_registered_native_plane_support(profile=self.server.profile,
                registry=self.server.registry, artifacts=store, jobs=self.server.job_store(),
                artifact_id=parts[2], request=request)
            result = snapshot("recorded-native-plane-support/" + parts[2] + "/" + value["plane_plan_sha256"],
                              digest(value), self.server.registry.environment_kind, value)
            require(len(canonical(result).encode()) <= 2 * 1024 * 1024,
                    "Full recorded support exceeds HTTP capacity; no truncation.",
                    code="NATIVE_PLANE_RECORDED_SUPPORT_TRANSPORT_LIMIT", status=413,
                    category="RESOURCE", stage="recorded-native-plane-support")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "metadata-index-census":
            from .artifact_report import read_artifact_report
            from .native_metadata_report_contract import NativeMetadataReportView
            from .native_index_census import NativeIndexCensusLimits,census_saved_native_index
            from .native_index_census_view import NativeIndexCensusRequest
            request=NativeIndexCensusRequest.from_dict(command);options=request.to_dict()
            require(options["namespace_id"]==self.server.profile.project_id
                    and options["source_fingerprint"]==self.server.profile.source_fingerprint
                    and options["environment_kind"]==self.server.registry.environment_kind,
                    "Census view belongs to another server namespace/source.",
                    code="NATIVE_INDEX_CENSUS_CONTEXT_MISMATCH",status=409)
            store=self.server.artifact_store()
            def current_artifact():
                parent=store.get(parts[2])
                return snapshot("artifact/"+parts[2],digest(parent),self.server.registry.environment_kind,parent)
            self.conflict_snapshot=current_artifact
            report=NativeMetadataReportView.from_dict(read_artifact_report(store,parts[2]))
            request.require_report(report)
            value=census_saved_native_index(report,limits=NativeIndexCensusLimits.from_dict(options["limits"])).to_dict()
            result=snapshot("native-index-census/"+parts[2],digest(value),self.server.registry.environment_kind,value)
            require(len(canonical(result).encode())<=2*1024*1024,
                    "Full census view exceeds HTTP capacity; no truncation.",
                    code="NATIVE_INDEX_CENSUS_TRANSPORT_LIMIT",status=413,category="RESOURCE",stage="native-index-census")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "metadata-processing-xml":
            from .artifact_report import read_artifact_report
            from .native_metadata_report_contract import NativeMetadataReportView
            from .metadata_processing_view import NativeProcessingXmlRequest
            from .metadata_processing_xml import extract_processing_xml
            from .metadata_scalar_extraction import XmlExtractionLimits
            request = NativeProcessingXmlRequest.from_dict(command)
            options = request.to_dict()
            require(options["namespace_id"] == self.server.profile.project_id
                    and options["source_fingerprint"] == self.server.profile.source_fingerprint
                    and options["environment_kind"] == self.server.registry.environment_kind,
                    "Processing XML request belongs to another server namespace/source.",
                    code="METADATA_PROCESSING_CONTEXT_MISMATCH", status=409)
            store = self.server.artifact_store()
            def current_artifact():
                parent = store.get(parts[2])
                return snapshot("artifact/" + parts[2], digest(parent),
                                self.server.registry.environment_kind, parent)
            self.conflict_snapshot = current_artifact
            report = NativeMetadataReportView.from_dict(read_artifact_report(store, parts[2]))
            request.require_report(report, dictionary=self.server.metadata_dictionary)
            value = extract_processing_xml(report, dictionary=self.server.metadata_dictionary,
                limits=XmlExtractionLimits.from_dict(options["limits"]),
                max_channels=options["max_channels"],
                max_processing_sections=options["max_processing_sections"]).to_dict()
            result = snapshot("metadata-processing-xml/" + parts[2], digest(value),
                              self.server.registry.environment_kind, value)
            require(len(canonical(result).encode()) <= 2 * 1024 * 1024,
                    "Full processing XML response exceeds HTTP capacity; no truncation.",
                    code="METADATA_PROCESSING_TRANSPORT_LIMIT", status=413,
                    category="RESOURCE", stage="metadata-processing-xml")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "metadata-channel-text":
            from .artifact_report import read_artifact_report
            from .native_metadata_report_contract import NativeMetadataReportView
            from .metadata_channel_text_view import NativeChannelTextRequest
            from .metadata_channel_text import extract_channel_xml_text
            from .metadata_scalar_extraction import XmlExtractionLimits
            request = NativeChannelTextRequest.from_dict(command)
            options = request.to_dict()
            require(options["namespace_id"] == self.server.profile.project_id
                    and options["source_fingerprint"] == self.server.profile.source_fingerprint
                    and options["environment_kind"] == self.server.registry.environment_kind,
                    "Channel text belongs to another server namespace/source.",
                    code="METADATA_CHANNEL_TEXT_CONTEXT_MISMATCH", status=409)
            store = self.server.artifact_store()
            def current_artifact():
                parent = store.get(parts[2])
                return snapshot("artifact/" + parts[2], digest(parent),
                                self.server.registry.environment_kind, parent)
            self.conflict_snapshot = current_artifact
            report = NativeMetadataReportView.from_dict(read_artifact_report(store, parts[2]))
            request.require_report(report, dictionary=self.server.metadata_dictionary)
            value = extract_channel_xml_text(report, dictionary=self.server.metadata_dictionary,
                limits=XmlExtractionLimits.from_dict(options["limits"]),
                max_channels=options["max_channels"]).to_dict()
            result = snapshot("metadata-channel-text/" + parts[2], digest(value),
                              self.server.registry.environment_kind, value)
            require(len(canonical(result).encode()) <= 2 * 1024 * 1024,
                    "Full channel XML view exceeds HTTP capacity; no truncation.",
                    code="METADATA_CHANNEL_TEXT_TRANSPORT_LIMIT", status=413,
                    category="RESOURCE", stage="metadata-channel-text")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "native-collection-member":
            from .native_collection_member import NativeCollectionMemberRequest, read_native_collection_member
            request = NativeCollectionMemberRequest.from_dict(command)
            options = request.to_dict()
            anchor = options["header_request"]
            current_workspace = self._require_bound_workspace_revision(anchor["expected_workspace_revision"])
            require(anchor["namespace_id"] == self.server.profile.project_id
                    and anchor["source_fingerprint"] == self.server.profile.source_fingerprint
                    and anchor["environment_kind"] == self.server.registry.environment_kind
                    and anchor["original_job_spec"]["expected_artifacts"][0]["metadata"]["id"] == parts[2],
                    "Complete native member differs from independently bound collection.",
                    code="NATIVE_COLLECTION_MEMBER_CONTEXT_MISMATCH", status=409)
            value = read_native_collection_member(profile=self.server.profile,
                registry=self.server.registry, artifacts=self.server.artifact_store(), artifact_id=parts[2],
                request=request, workspace_revision=current_workspace["revision"])
            resource = "native-collection-member/" + parts[2] + "/" + str(options["member_index"])
            result = snapshot(resource, digest(value), self.server.registry.environment_kind, value)
            require(len(canonical(result).encode()) <= options["max_output_bytes"],
                    "WHOLE complete-member Snapshot exceeds explicit capacity; no truncation.",
                    code="NATIVE_COLLECTION_MEMBER_OUTPUT_LIMIT", status=413,
                    category="RESOURCE", stage="native-collection-member")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "native-collection-byte-chunk":
            from .native_collection_byte_chunk import (
                NativeCollectionByteChunkRequest, read_native_collection_byte_chunk)
            request = NativeCollectionByteChunkRequest.from_dict(command)
            options = request.to_dict()
            anchor = options["header_request"]
            current_workspace = self._require_bound_workspace_revision(
                anchor["expected_workspace_revision"])
            require(anchor["namespace_id"] == self.server.profile.project_id
                    and anchor["source_fingerprint"] == self.server.profile.source_fingerprint
                    and anchor["environment_kind"] == self.server.registry.environment_kind
                    and anchor["original_job_spec"]["expected_artifacts"][0]["metadata"]["id"] == parts[2],
                    "Native byte recipient differs from independently bound collection.",
                    code="NATIVE_COLLECTION_CHUNK_CONTEXT_MISMATCH", status=409)
            value = read_native_collection_byte_chunk(profile=self.server.profile,
                registry=self.server.registry, artifacts=self.server.artifact_store(),
                artifact_id=parts[2], request=request,
                workspace_revision=current_workspace["revision"])
            resource = "native-collection-byte-chunk/" + parts[2] + "/" + "/".join(
                str(options[k]) for k in ("member_index", "byte_offset", "byte_count"))
            result = snapshot(resource, digest(value), self.server.registry.environment_kind, value)
            require(len(canonical(result).encode()) <= options["max_output_bytes"],
                    "Complete byte snapshot exceeds explicit capacity; no truncation.",
                    code="NATIVE_COLLECTION_CHUNK_OUTPUT_LIMIT", status=413,
                    category="RESOURCE", stage="native-collection-byte-chunk")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "source-z-index":
            from .native_source_z_index import NativeSourceZIndexRequest
            from .native_source_z_index_read import read_native_source_z_index
            request = NativeSourceZIndexRequest.from_dict(command)
            options = request.to_dict()
            anchor = options["metadata_request"]
            current_workspace = self._require_bound_workspace_revision(
                anchor["expected_workspace_revision"])
            require(anchor["namespace_id"] == self.server.profile.project_id
                    and anchor["source_fingerprint"] == self.server.profile.source_fingerprint
                    and anchor["environment_kind"] == self.server.registry.environment_kind
                    and anchor["expected_parent"]["spec"]["metadata"]["id"] == parts[2],
                    "Source-Z metadata recipient/independent parent differs.",
                    code="SOURCE_Z_INDEX_CONTEXT_MISMATCH", status=409)
            value = read_native_source_z_index(profile=self.server.profile,
                registry=self.server.registry, artifacts=self.server.artifact_store(),
                artifact_id=parts[2], request=request,
                dictionary=self.server.metadata_dictionary,
                workspace_revision=current_workspace["revision"])
            result = snapshot("native-source-z-index/" + parts[2], digest(value),
                              self.server.registry.environment_kind, value)
            require(len(canonical(result).encode()) <= options["max_output_bytes"],
                    "Full source-Z snapshot exceeds explicit capacity; no truncation.",
                    code="SOURCE_Z_INDEX_OUTPUT_LIMIT", status=413,
                    category="RESOURCE", stage="native-source-z-index")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "geometry-metadata":
            from .native_geometry_metadata_view import NativeGeometryMetadataRequest
            from .native_geometry_metadata_read import read_native_geometry_metadata
            request = NativeGeometryMetadataRequest.from_dict(command)
            options = request.to_dict()
            current_workspace = self.server.workspace_identity.read()
            self.conflict_snapshot = lambda: current_workspace
            require(options["namespace_id"] == self.server.profile.project_id
                    and options["source_fingerprint"] == self.server.profile.source_fingerprint
                    and options["environment_kind"] == self.server.registry.environment_kind
                    and options["expected_workspace_revision"] == current_workspace["revision"]
                    and options["expected_parent"]["spec"]["metadata"]["id"] == parts[2],
                    "Geometry metadata recipient/workspace/independent parent differs.",
                    code="GEOMETRY_METADATA_CONTEXT_MISMATCH", status=409)
            value = read_native_geometry_metadata(profile=self.server.profile,
                registry=self.server.registry, artifacts=self.server.artifact_store(),
                artifact_id=parts[2], request=request, dictionary=self.server.metadata_dictionary,
                workspace_revision=current_workspace["revision"])
            result = snapshot("native-geometry-metadata/" + parts[2], digest(value),
                              self.server.registry.environment_kind, value)
            require(len(canonical(result).encode()) <= options["max_output_bytes"],
                    "Full geometry metadata snapshot exceeds explicit capacity; no truncation.",
                    code="GEOMETRY_METADATA_OUTPUT_LIMIT", status=413,
                    category="RESOURCE", stage="native-geometry-metadata")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "metadata-scalars":
            from .artifact_report import read_artifact_report
            from .native_metadata_report_contract import NativeMetadataReportView
            from .metadata_scalar_view import NativeScalarRequest
            from .metadata_scalar_extraction import XmlExtractionLimits, extract_native_global_scalars
            request = NativeScalarRequest.from_dict(command)
            options = request.to_dict()
            require(options["namespace_id"] == self.server.profile.project_id
                    and options["source_fingerprint"] == self.server.profile.source_fingerprint
                    and options["environment_kind"] == self.server.registry.environment_kind,
                    "Scalar view belongs to another server namespace/source.",
                    code="METADATA_SCALAR_CONTEXT_MISMATCH", status=409)
            store = self.server.artifact_store()
            def current_artifact():
                parent = store.get(parts[2])
                return snapshot("artifact/" + parts[2], digest(parent), self.server.registry.environment_kind, parent)
            self.conflict_snapshot = current_artifact
            report = NativeMetadataReportView.from_dict(read_artifact_report(store, parts[2]))
            request.require_report(report, dictionary=self.server.metadata_dictionary)
            value = extract_native_global_scalars(report, dictionary=self.server.metadata_dictionary,
                limits=XmlExtractionLimits.from_dict(options["limits"])).to_dict()
            result = snapshot("native-global-scalars/" + parts[2], digest(value),
                              self.server.registry.environment_kind, value)
            require(len(canonical(result).encode()) <= 2 * 1024 * 1024,
                    "Full scalar view exceeds HTTP transport capacity; no truncation.",
                    code="METADATA_EXTRACTION_TRANSPORT_LIMIT", status=413, category="RESOURCE",
                    stage="metadata-scalar-view")
            self._snapshot(result)
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] == "prepared-input-copy-jobs":
            from .input_copy_prepare import PrepareInputCopyJobRequest, prepare_registered_input_copy_job
            request = PrepareInputCopyJobRequest.from_dict(command)
            current_workspace = self.server.workspace_identity.read()
            if request.to_dict()["expected_workspace_revision"] != current_workspace["revision"]:
                self.conflict_snapshot = lambda: current_workspace
            prepared = prepare_registered_input_copy_job(profile=self.server.profile,
                registry=self.server.registry, project_id=parts[2],
                workspace_revision=current_workspace["revision"], request=request)
            self._send(200, prepared.to_dict())
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] == "prepared-native-plane-collection-jobs":
            from .native_plane_collection_prepare import (PrepareNativeCollectionJobRequest,
                                                         prepare_registered_native_collection_job)
            request = PrepareNativeCollectionJobRequest.from_dict(command)
            current_workspace = self.server.workspace_identity.read()
            if request.to_dict()["expected_workspace"] != current_workspace["data"]:
                self.conflict_snapshot = lambda: current_workspace
            prepared = prepare_registered_native_collection_job(profile=self.server.profile,
                registry=self.server.registry, workspace=current_workspace,
                project_id=parts[2], request=request)
            self._send(200, prepared.to_dict())
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] == "prepared-native-plane-jobs":
            from .native_plane_prepare import (PrepareNativePlaneJobRequest,
                                                prepare_registered_native_plane_job)
            request = PrepareNativePlaneJobRequest.from_dict(command)
            prepared = prepare_registered_native_plane_job(profile=self.server.profile,
                registry=self.server.registry, project_id=parts[2], request=request)
            self._send(200, prepared.to_dict())
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] == "prepared-native-metadata-jobs":
            from .native_metadata_prepare import (PrepareNativeMetadataJobRequest,
                                                   prepare_registered_native_metadata_job)
            request = PrepareNativeMetadataJobRequest.from_dict(command)
            prepared = prepare_registered_native_metadata_job(profile=self.server.profile,
                registry=self.server.registry, project_id=parts[2], request=request)
            self._send(200, prepared.to_dict())
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] == "prepared-byte-jobs":
            from .byte_job_prepare import prepare_registered_byte_job, PrepareByteJobRequest
            command = PrepareByteJobRequest.from_dict(command).to_dict()
            profile = self.server.profile
            require(command["namespace_id"] == profile.project_id
                    and command["source_fingerprint"] == profile.source_fingerprint
                    and command["environment_kind"] == self.server.registry.environment_kind,
                    "Preparation context differs from the active writer.",
                    code="PREPARE_CONTEXT_MISMATCH", status=409)
            options = {k: v for k, v in command.items()
                       if k not in {"schema_version", "namespace_id", "source_fingerprint"}}
            prepared = prepare_registered_byte_job(profile=profile, registry=self.server.registry,
                                                    project_id=parts[2], **options)
            self._send(200, prepared.to_dict())
            return

        if method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] == "import-selections":
            store = self.server.import_selection_store()
            self.conflict_snapshot = lambda: store.read(parts[2])
            receipt = store.execute(parts[2], command)
            self._send(200, receipt, revision=receipt["new_revision"])
            return

        if method == "POST" and len(parts) == 4 and parts[:3] == ["v1", "platform", "admission"] and parts[3] in {"policy", "priority"}:
            resources = self.server.resource_store()
            self.conflict_snapshot = resources.read
            registry = self.server.registry
            receipt = resources.execute(parts[3], command,
                observation=resource_observation(registry.directory, registry.filesystem))
            self._send(200, receipt, revision=receipt["new_revision"])
            return

        if method == "POST" and (parts == ["v1", "jobs"] or
                (len(parts) == 4 and parts[:2] == ["v1", "jobs"] and parts[3] in {"intent", "retry"})):
            jobs = self.server.job_store()
            job_id = None if len(parts) == 2 else parts[2]
            self.conflict_snapshot = lambda: jobs.read(job_id)
            receipt = jobs.execute("create" if job_id is None else parts[3], command, job_id=job_id)
            self._send(202 if job_id is None else 200, receipt, revision=receipt["new_revision"])
            return

        action = None
        if method == "POST" and parts == ["v1", "experiments"]:
            action = "create_experiment"
        elif method == "POST" and parts == ["v1", "projects"]:
            action = "register_project"
        elif method == "POST" and parts == ["v1", "source-groups"]:
            action = "register_source_group"
        elif method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "projects"] and parts[3] in {"source-revisions", "scene-selectors"}:
            require(isinstance(command, dict) and isinstance(command.get("payload"), dict), "Нужна typed command.")
            closed(command["payload"], {"record", "reason"})
            command["payload"] = command["payload"] | {"project_id": parts[2]}
            action = "register_source_revision" if parts[3] == "source-revisions" else "register_scene_selector"
        elif method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "experiments"] and parts[3] == "membership-revisions":
            require(isinstance(command, dict) and isinstance(command.get("payload"), dict), "Нужна typed command.")
            closed(command["payload"], {"slots", "reason"})
            command["payload"] = command["payload"] | {"experiment_id": parts[2]}
            action = "revise_membership"
        elif method == "PATCH" and len(parts) == 5 and parts[:2] == ["v1", "experiments"] and parts[3] == "slots":
            require(isinstance(command, dict) and isinstance(command.get("payload"), dict), "Нужна typed command.")
            closed(command["payload"], {"project_id"})
            command["payload"] = command["payload"] | {"experiment_id": parts[2], "slot_id": parts[4]}
            action = "assign_slot"
        require(action is not None, "Эта операция ещё не реализована.", code="UNSUPPORTED_ENDPOINT", status=501)
        receipt = self.server.registry.execute(action, command)
        self._send(200, receipt, revision=receipt["new_revision"])
