"""Independent saved native originals for publication UI; no IO or producer admission."""
from dataclasses import dataclass
from compass_czi63x.artifact_storage_contract import ArtifactStorageStatus
from compass_czi63x.contracts import ContractError, canonical, identifier, require
from compass_czi63x.native_metadata_operation import NativeMetadataPlan
from compass_czi63x.native_metadata_profile import plan_from_spec, report_spec
from compass_czi63x.queue_contract import JobSpec, hash_value
from compass_czi63x.records import sha
from compass_czi63x.sources import SourceProfile
from compass_czi63x.workspace_identity import WorkspaceIdentityView
from .foundation_client import ClientError, Snapshot
from .native_report_presentation import NativeReportPresentation
from .source_inventory import SourceInventoryView


@dataclass(frozen=True)
class PublicationOriginal:
    report: NativeReportPresentation
    parent: ArtifactStorageStatus
    job: JobSpec
    plan: NativeMetadataPlan
    profile: SourceProfile
    workspace: WorkspaceIdentityView
    profile_snapshot: Snapshot
    inventory: SourceInventoryView
    source_id: str

    @classmethod
    def capture(cls, *, report, parent, job, plan, profile, workspace, profile_snapshot,
                inventory, source_id):
        try:
            require(isinstance(report, NativeReportPresentation)
                and isinstance(parent, ArtifactStorageStatus) and isinstance(job, JobSpec)
                and isinstance(plan, NativeMetadataPlan) and isinstance(profile, SourceProfile)
                and isinstance(workspace, WorkspaceIdentityView)
                and isinstance(inventory, SourceInventoryView) and identifier(source_id),
                "Independent typed report/parent/job/plan/profile/workspace/source required.")
            parent = ArtifactStorageStatus.from_dict(parent.to_dict())
            job = JobSpec.from_dict(job.to_dict())
            plan = NativeMetadataPlan.from_dict(plan.to_dict())
            workspace = WorkspaceIdentityView.from_dict(workspace.to_dict())
            source = plan.source_plan.to_dict()
            record = source["source_record"]
            env, pid = record["environment_kind"], source["project_id"]
            saved = report.report.to_dict()
            report = NativeReportPresentation.from_snapshot(Snapshot(
                "artifact-report/" + saved["artifact_id"], hash_value(saved), env,
                "READY", canonical(saved), "[]"), parent=parent,
                namespace_id=profile.project_id, fingerprint=profile.source_fingerprint)
            require(isinstance(profile_snapshot, Snapshot)
                and profile_snapshot.resource_id == "source-profile"
                and profile_snapshot.environment_kind == "DOCUMENT_ONLY"
                and profile_snapshot.state == "READY" and not profile_snapshot.blockers
                and profile_snapshot.revision == profile.profile_sha256
                and profile_snapshot.data == profile.to_dict(),
                "Full accepted local/server profile differs.")
            w = workspace.to_dict()
            require(w["namespace_id"] == source["namespace_id"] == profile.project_id
                and w["source_fingerprint"] == source["source_fingerprint"] == profile.source_fingerprint
                and w["environment_kind"] == env == saved["environment_kind"],
                "Independent full workspace/namespace/environment differs.")
            require(plan_from_spec(job.to_dict(), profile).to_dict() == plan.to_dict()
                and saved["payload"]["plan"] == plan.to_dict()
                and parent.to_dict()["job_id"] == job.to_dict()["id"]
                and parent.to_dict()["spec"] == report_spec(plan),
                "Independent producer/native plan/retained report differs.")
            inventory = SourceInventoryView.parse(inventory.snapshot, project_id=pid, environment_kind=env)
            data = inventory.snapshot.data
            require(sha(inventory.snapshot.revision) and sha(data["source_manifest_revision"])
                and source_id == record["id"] and record["read_status"] == "PROVISIONAL"
                and record["read_receipt_id"] is None
                and any(row.to_dict() == record for row in inventory.sources),
                "Exact active original PROVISIONAL source required; no locator/ordinal alias.")
            return cls(report, parent, job, plan, profile, workspace, profile_snapshot, inventory, source_id)
        except (ContractError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            raise ClientError("UI_SOURCE_PUBLICATION_ORIGINALS_MISMATCH",
                "Независимые source/parent/report/producer/plan/profile/workspace не совпали.",
                status=409) from error

    def validated(self):
        return type(self).capture(report=self.report, parent=self.parent, job=self.job,
            plan=self.plan, profile=self.profile, workspace=self.workspace,
            profile_snapshot=self.profile_snapshot, inventory=self.inventory, source_id=self.source_id)

    def bindings(self):
        """Inputs for a future shared request; neither a candidate nor a command."""
        return dict(namespace_id=self.profile.project_id, source_fingerprint=self.profile.source_fingerprint,
            environment_kind=self.plan.source_plan.to_dict()["source_record"]["environment_kind"],
            expected_workspace_revision=self.workspace.revision,
            expected_registry_revision=self.inventory.snapshot.revision,
            expected_source_manifest_revision=self.inventory.snapshot.data["source_manifest_revision"],
            project_id=self.plan.source_plan.to_dict()["project_id"],
            expected_parent=self.parent.to_dict(),
            expected_payload_sha256=self.report.report.to_dict()["payload_sha256"],
            original_native_plan=self.plan.to_dict(), original_job_spec=self.job.to_dict())

    @property
    def key(self):
        return hash_value(dict(bindings=self.bindings(), profile=self.profile.to_dict(),
            workspace=self.workspace.to_dict(), report_sha256=hash_value(self.report.report.to_dict())))
