"""Foundation CLI; scientific execution is not implemented."""
import argparse
import json
import os
from pathlib import Path
import secrets
import stat
from .contracts import ContractError, require
from .sources import SourceError, load_profile


def main():
    parser = argparse.ArgumentParser(prog="compass-czi63x")
    parser.add_argument("command", choices=["source-profile", "archive-source-profile", "run-document-archive", "verify-declared-source-bytes", "prepare-declared-source-byte-job", "scan-source-bytes", "run-native-metadata", "run-input-cache-copy", "serve"])
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--expected-fingerprint", required=True)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--environment-kind", choices=["REAL", "SYNTHETIC", "DOCUMENT_ONLY"])
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--resource-policy",type=Path)
    parser.add_argument("--document-runtime",type=Path)
    parser.add_argument("--job-id")
    parser.add_argument("--request-id")
    parser.add_argument("--cpu-tokens",type=int)
    parser.add_argument("--ram-address-bound-bytes",type=int)
    parser.add_argument("--io-slots",type=int)
    parser.add_argument("--blas-threads",type=int)
    parser.add_argument("--operation-timeout-seconds",type=int)
    parser.add_argument("--source-directory", type=Path)
    parser.add_argument("--scan-recursive", action="store_true")
    parser.add_argument("--scan-hash-bytes", action="store_true")
    for option in ("max-depth", "max-entries", "row-budget-bytes", "chunk-bytes", "max-file-bytes", "timeout-seconds"):
        parser.add_argument("--scan-" + option, type=int)
    parser.add_argument("--copy-plan",type=Path)
    parser.add_argument("--copy-runtime",type=Path)
    parser.add_argument("--copy-registry-revision")
    parser.add_argument("--copy-request-generation")
    parser.add_argument("--copy-start-mode",choices=["START","RESUME"])
    for option in ("cpu-time-seconds","heartbeat-seconds","lease-seconds","max-attempts"):
        parser.add_argument("--copy-"+option,type=int)
    parser.add_argument("--native-plan",type=Path)
    parser.add_argument("--native-runtime",type=Path)
    parser.add_argument("--native-heartbeat-seconds",type=int)
    parser.add_argument("--native-lease-seconds",type=int)
    parser.add_argument("--native-max-attempts",type=int)
    parser.add_argument("--byte-dispatch-configuration", type=Path)
    parser.add_argument("--native-metadata-dispatch-configuration", type=Path)
    parser.add_argument("--native-plane-dispatch-configuration", type=Path)
    parser.add_argument("--native-collection-dispatch-configuration", type=Path)
    parser.add_argument("--input-copy-dispatch-configuration", type=Path)
    parser.add_argument("--selected-input-observation-configuration", type=Path)
    parser.add_argument("--byte-jobs-revision")
    parser.add_argument("--byte-project-id")
    parser.add_argument("--byte-registry-revision")
    parser.add_argument("--byte-manifest-revision")
    parser.add_argument("--byte-source-revision-id")
    parser.add_argument("--byte-chunk-bytes", type=int)
    parser.add_argument("--byte-max-file-bytes", type=int)
    args = parser.parse_args()
    try:
        require(args.byte_dispatch_configuration is None or args.command == "serve",
                "Byte dispatch configuration applies only to explicit serve.")
        require(args.native_metadata_dispatch_configuration is None or args.command == "serve",
                "Native metadata dispatch configuration applies only to explicit serve.")
        require(args.native_plane_dispatch_configuration is None or args.command == "serve",
                "Native plane dispatch configuration applies only to explicit serve.")
        require(args.native_collection_dispatch_configuration is None or args.command == "serve",
                "Native collection dispatch configuration applies only to explicit serve.")
        require(args.input_copy_dispatch_configuration is None or args.command == "serve",
                "Input-copy dispatch configuration applies only to explicit serve.")
        require(args.selected_input_observation_configuration is None or args.command == "serve",
                "Selected-input observation configuration applies only to explicit serve.")
        copy_options=("copy_plan","copy_runtime","copy_registry_revision","copy_request_generation",
            "copy_start_mode","copy_cpu_time_seconds","copy_heartbeat_seconds","copy_lease_seconds","copy_max_attempts")
        require(not any(getattr(args,k) is not None for k in copy_options)
            or args.command=="run-input-cache-copy", "Copy options require the explicit copy command.")
        if args.command == "source-profile":
            result = load_profile(args.root, expected_fingerprint=args.expected_fingerprint)
            print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            return 0
        if args.command == "scan-source-bytes":
            from .scan_cli import run_scan_command
            result = run_scan_command(args)
            print(json.dumps(result, ensure_ascii=True))
            return 0 if result["status"] == "COMPLETE" else 130 if result["status"] == "CANCELLED" else 2
        require(args.workspace is not None and args.environment_kind is not None,
                "serve требует явные workspace и environment-kind.")
        workspace = args.workspace.resolve()
        if args.command in {"verify-declared-source-bytes", "prepare-declared-source-byte-job", "run-native-metadata", "run-input-cache-copy"}:
            require(workspace.is_dir() and (workspace / "registry.sqlite3").is_file(),
                    "Byte worker requires existing registered source workspace.",
                    code="REGISTERED_SOURCE_WORKSPACE_REQUIRED")
        workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
        info = workspace.stat()
        require(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
                "API workspace должен принадлежать пользователю и иметь mode0700.")
        if args.command == "prepare-declared-source-byte-job":
            require(all(getattr(args, key) is not None for key in
                ("job_id", "request_id", "byte_jobs_revision", "byte_project_id",
                 "byte_registry_revision", "byte_manifest_revision", "byte_source_revision_id",
                 "byte_chunk_bytes", "byte_max_file_bytes", "source_directory")),
                "Preparation requires exact source/queue revisions, IDs and byte budgets.")
            from .byte_job_prepare import prepare_byte_job
            prepared = prepare_byte_job(root=args.root, workspace=workspace,
                expected_fingerprint=args.expected_fingerprint, environment_kind=args.environment_kind,
                project_id=args.byte_project_id, expected_registry_revision=args.byte_registry_revision,
                expected_manifest_revision=args.byte_manifest_revision,
                source_revision_id=args.byte_source_revision_id, source_directory=args.source_directory,
                chunk_bytes=args.byte_chunk_bytes, max_file_bytes=args.byte_max_file_bytes,
                job_id=args.job_id, command_id=args.request_id,
                expected_queue_revision=args.byte_jobs_revision)
            print(json.dumps(prepared.to_dict(), ensure_ascii=False))
            return 0
        if args.command=="run-input-cache-copy":
            require(all(getattr(args,k) is not None for k in copy_options+(
                "resource_policy","job_id","request_id","ram_address_bound_bytes",
                "cpu_tokens","io_slots","blas_threads","operation_timeout_seconds")),
                "Copy requires explicit original plan/start mode/revisions/generation/runtime/policy/limits/IDs.")
            require(args.cpu_tokens==1 and args.io_slots==1 and args.blas_threads==1,
                "The copy profile admits exactly one CPU, one IO slot and one BLAS thread.")
            from .artifact_staging import read_regular
            from .sources import parse_json
            from .input_copy_contract import InputCacheCopyPlan
            from .input_copy_entry import run_registered_input_copy
            plan=InputCacheCopyPlan.from_dict(parse_json(read_regular(args.copy_plan,limit=32768),"input-copy-plan"))
            result=run_registered_input_copy(root=args.root,workspace=workspace,
                expected_fingerprint=args.expected_fingerprint,environment_kind=args.environment_kind,
                plan=plan,expected_registry_revision=args.copy_registry_revision,
                resume=args.copy_start_mode=="RESUME",request_generation=args.copy_request_generation,
                cpu_time_limit_seconds=args.copy_cpu_time_seconds,
                heartbeat_seconds=args.copy_heartbeat_seconds,lease_expiry_seconds=args.copy_lease_seconds,
                max_attempts=args.copy_max_attempts,policy_path=args.resource_policy,
                runtime_python=args.copy_runtime,job_id=args.job_id,request_id=args.request_id,
                ram_address_bound_bytes=args.ram_address_bound_bytes,timeout_seconds=args.operation_timeout_seconds)
            print(json.dumps(result,ensure_ascii=False))
            return 0 if (result.get("decision")=="CACHED_ACCEPTED_INPUT_COPY_REPORT"
                or result.get("result",{}).get("record",{}).get("observed_state")=="SUCCEEDED") else 2
        if args.command == "verify-declared-source-bytes":
            require(all(getattr(args, key) is not None for key in
                ("resource_policy", "document_runtime", "job_id", "request_id", "cpu_tokens",
                 "ram_address_bound_bytes", "io_slots", "blas_threads", "operation_timeout_seconds",
                 "byte_project_id", "byte_registry_revision", "byte_manifest_revision",
                 "byte_source_revision_id", "byte_chunk_bytes", "byte_max_file_bytes", "source_directory")),
                "Byte worker requires explicit registered input/policy/runtime/limits/IDs/timeout.")
            from .byte_io_operation import run_byte_verification
            result = run_byte_verification(
                root=args.root, workspace=workspace, expected_fingerprint=args.expected_fingerprint,
                environment_kind=args.environment_kind, project_id=args.byte_project_id,
                expected_registry_revision=args.byte_registry_revision,
                expected_manifest_revision=args.byte_manifest_revision, source_revision_id=args.byte_source_revision_id,
                source_directory=args.source_directory, chunk_bytes=args.byte_chunk_bytes,
                max_file_bytes=args.byte_max_file_bytes, policy_path=args.resource_policy,
                runtime_python=args.document_runtime, job_id=args.job_id, request_id=args.request_id,
                cpu_tokens=args.cpu_tokens, ram_address_bound_bytes=args.ram_address_bound_bytes,
                io_slots=args.io_slots, blas_threads=args.blas_threads, timeout_seconds=args.operation_timeout_seconds)
            print(json.dumps(result, ensure_ascii=False))
            return 0 if (result.get("decision") == "CACHED_ACCEPTED_BYTE_REPORT"
                         or result.get("result", {}).get("record", {}).get("observed_state") == "SUCCEEDED") else 2
        if args.command=="run-native-metadata":
            require(all(getattr(args,key) is not None for key in
                ("native_plan","native_runtime","native_heartbeat_seconds","native_lease_seconds",
                 "native_max_attempts","resource_policy","job_id","request_id","cpu_tokens",
                 "ram_address_bound_bytes","io_slots","blas_threads","operation_timeout_seconds")),
                 "Native metadata requires explicit immutable plan/runtime/policy/IDs/resource/lease/timeout.")
            from .native_metadata_entry import run_native_metadata_job
            result=run_native_metadata_job(root=args.root,workspace=workspace,
                expected_fingerprint=args.expected_fingerprint,environment_kind=args.environment_kind,
                plan_path=args.native_plan,policy_path=args.resource_policy,runtime_python=args.native_runtime,
                job_id=args.job_id,request_id=args.request_id,cpu_tokens=args.cpu_tokens,
                ram_address_bound_bytes=args.ram_address_bound_bytes,io_slots=args.io_slots,
                blas_threads=args.blas_threads,timeout_seconds=args.operation_timeout_seconds,
                heartbeat_seconds=args.native_heartbeat_seconds,lease_expiry_seconds=args.native_lease_seconds,
                max_attempts=args.native_max_attempts)
            print(json.dumps(result,ensure_ascii=False))
            return 0 if (result.get("decision")=="CACHED_ACCEPTED_NATIVE_METADATA_REPORT"
                or result.get("result",{}).get("record",{}).get("observed_state")=="SUCCEEDED") else 2
        if args.command == "run-document-archive":
            require(args.environment_kind == "DOCUMENT_ONLY", "Document worker requires DOCUMENT_ONLY workspace.")
            require(all(getattr(args,key) is not None for key in
                ("resource_policy","document_runtime","job_id","request_id","cpu_tokens",
                 "ram_address_bound_bytes","io_slots","blas_threads","operation_timeout_seconds")),
                "Document worker requires explicit policy/runtime/identities/resource quantities/timeout.")
            from .document_operation import run_document_archive
            result=run_document_archive(root=args.root,workspace=workspace,
                expected_fingerprint=args.expected_fingerprint,policy_path=args.resource_policy,
                runtime_python=args.document_runtime,job_id=args.job_id,request_id=args.request_id,
                cpu_tokens=args.cpu_tokens,ram_address_bound_bytes=args.ram_address_bound_bytes,
                io_slots=args.io_slots,blas_threads=args.blas_threads,timeout_seconds=args.operation_timeout_seconds)
            print(json.dumps(result,ensure_ascii=False))
            return 0 if result.get("decision") == "CACHED_ACCEPTED_DOCUMENT" or result.get("result",{}).get("decision") == "FINISHED" else 2
        if args.command == "archive-source-profile":
            require(args.environment_kind == "DOCUMENT_ONLY", "Source archive требует DOCUMENT_ONLY workspace.")
            from .registry import RegistryStore
            from .artifact_store import ArtifactStore
            from .artifact_profile import archive_source_profile, profile_validators
            profile = load_profile(args.root, expected_fingerprint=args.expected_fingerprint)
            with RegistryStore(workspace, environment_kind="DOCUMENT_ONLY") as registry:
                store = ArtifactStore(registry, validators=profile_validators(profile))
                print(json.dumps(archive_source_profile(store, profile), ensure_ascii=False))
            return 0
        token_path = workspace / "api.token"
        if not token_path.exists():
            descriptor = os.open(token_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(descriptor, "w") as file:
                file.write(secrets.token_urlsafe(32))
                file.flush()
                os.fsync(file.fileno())
        require(not token_path.is_symlink(), "Symlink API token запрещён.")
        info = token_path.stat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o077 == 0,
                "API token должен быть private regular file.")
        from .api import AppHTTPServer
        with AppHTTPServer(root=args.root, workspace=workspace, expected_fingerprint=args.expected_fingerprint,
                           environment_kind=args.environment_kind, token=token_path.read_text().strip(),
                           port=args.port, byte_dispatch_configuration=args.byte_dispatch_configuration,
                           native_metadata_dispatch_configuration=args.native_metadata_dispatch_configuration,
                           native_plane_dispatch_configuration=args.native_plane_dispatch_configuration,
                           native_collection_dispatch_configuration=args.native_collection_dispatch_configuration,
                           input_copy_dispatch_configuration=args.input_copy_dispatch_configuration,
                           selected_input_observation_configuration=args.selected_input_observation_configuration) as server:
            print(json.dumps({"schema_version": "compass.api/1", "host": "127.0.0.1",
                              "port": server.server_address[1], "token_file": str(token_path),
                              "scientific_runtime_qualification": "NOT_QUALIFIED"}), flush=True)
            server.serve_forever()
    except (SourceError, ContractError) as exc:
        print(json.dumps({"status": "BLOCKED_INPUT", "code": exc.code, "detail": str(exc)}, ensure_ascii=False))
        return 2
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
