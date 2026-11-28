"""S02 exact persisted import intent projection, no raw IO or worker call."""
from dataclasses import dataclass
from compass_czi63x.import_selection_contract import ImportSelection, ImportSelectionsView
from compass_czi63x.queue_contract import hash_value
from .foundation_client import ClientError, Snapshot


@dataclass(frozen=True)
class SavedSelections:
    snapshot: Snapshot
    data: ImportSelectionsView

    @classmethod
    def parse(cls, snapshot, *, project_id, namespace_id, fingerprint, environment):
        try:
            if (not isinstance(snapshot, Snapshot) or snapshot.resource_id != "import-selections/"+project_id
                    or snapshot.state != "READY" or snapshot.blockers
                    or snapshot.environment_kind != environment or environment not in {"REAL","SYNTHETIC"}):
                raise ValueError("unconfirmed selection resource/namespace")
            data=snapshot.data
            if data.get("schema_version") != "import-selections/1":
                raise ClientError("UI_UNSUPPORTED_SCHEMA","Неподдерживаемый import-selection contract.")
            parsed=ImportSelectionsView.from_dict(data,project_id=project_id,namespace_id=namespace_id,
                source_fingerprint=fingerprint,environment_kind=environment)
            if hash_value(data) != snapshot.revision:
                raise ValueError("selection snapshot content hash mismatch")
            return cls(snapshot,parsed)
        except ClientError:
            raise
        except (ValueError,TypeError,KeyError,RecursionError) as error:
            raise ClientError("UI_INVALID_IMPORT_SELECTIONS","Selection history/context/preview не подтверждены.") from error

    def intent(self, draft, id_):
        if draft.kind not in {"FILES","FOLDER"}:
            raise ClientError("UI_REGISTRY_PATH_SAVE_UNSUPPORTED",
                              "Путь внешнего реестра не является REGISTERED source revision ID.")
        if draft.error:
            raise ClientError("UI_INVALID_SELECTION_DRAFT",draft.error)
        data=self.data.to_dict()
        try:
            return ImportSelection.from_dict({
                "schema_version":"import-selection/1","id":id_,"project_id":data["project_id"],
                "namespace_id":data["namespace_id"],"environment_kind":self.snapshot.environment_kind,
                "source_fingerprint":data["source_fingerprint"],
                "source_manifest_revision":data["source_manifest_revision"],
                "selection":{"mode":draft.kind,"paths":[row.original_path for row in draft.rows],
                             "source_revision_ids":[]}})
        except (ValueError,TypeError,KeyError) as error:
            raise ClientError("UI_SELECTION_WIRE_LIMIT_OR_INPUT",
                "Выбор не принят: <=512 paths, intent <=16384 UTF-8 bytes, absolute POSIX без controls/parent traversal. "
                "Список не усечён; исправьте черновик.") from error
