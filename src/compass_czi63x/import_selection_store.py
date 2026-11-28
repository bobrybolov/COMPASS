"""Controller DB persistence for S02 selection intents, with no raw filesystem IO."""
from datetime import datetime, timezone
import json
import os
import sqlite3
import uuid

from .artifact_staging import sync_directory
from .contracts import ContractError, canonical, closed, require, snapshot, validate_command
from .import_selection_contract import ImportSelection, MAX_SAVED_SELECTIONS, MAX_SELECTION_BYTES, selection_preview
from .queue_contract import hash_value
from .source_registry import inventory_view


class ImportSelectionStore:
    def __init__(self, registry, *, namespace_id, source_fingerprint):
        self.registry, self.db = registry, registry.db
        self.namespace_id, self.source_fingerprint = namespace_id, source_fingerprint
        exists = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='import_selection_schema'").fetchone()
        table = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='import_selections'").fetchone()
        if exists:
            try:
                version = self.db.execute("SELECT version FROM import_selection_schema").fetchall()
                layout = [(r[1], r[2], r[5]) for r in self.db.execute("PRAGMA table_info(import_selections)")]
            except sqlite3.Error as exc:
                raise ContractError("IMPORT_SELECTION_STORE_INVALID", "Unknown import selection schema layout.", status=503, category="SUPPORT") from exc
            require(table and version == [(1,)], "Unknown/incomplete import selection schema.",
                    code="IMPORT_SELECTION_STORE_INVALID", status=503, category="SUPPORT")
            require(layout == [("id", "TEXT", 1), ("project_id", "TEXT", 0), ("body", "TEXT", 0), ("body_sha256", "TEXT", 0)],
                    "Unknown import selection table.", code="IMPORT_SELECTION_STORE_INVALID", status=503, category="SUPPORT")
        else:
            require(not table, "Orphan import selection table.", code="IMPORT_SELECTION_STORE_INVALID", status=503, category="SUPPORT")
            directory = registry.directory / "schema_backups"
            directory.mkdir(exist_ok=True, mode=0o700)
            path = directory / ("before-import-selection-v1-" + str(uuid.uuid4()) + ".sqlite3")
            target = sqlite3.connect(path)
            try:
                self.db.backup(target)
            finally:
                target.close()
            with path.open("rb") as file:
                os.fsync(file.fileno())
            sync_directory(directory)
            self.db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE import_selection_schema(version INTEGER PRIMARY KEY CHECK(version=1));
                INSERT INTO import_selection_schema VALUES(1);
                CREATE TABLE import_selections(id TEXT PRIMARY KEY, project_id TEXT NOT NULL,
                                               body TEXT NOT NULL, body_sha256 TEXT NOT NULL);
                COMMIT;
            """)

    def _context(self, project_id):
        state = self.registry.read()
        require(project_id in state["data"]["projects"], "Project не найден.", code="NOT_FOUND", status=404)
        project = state["data"]["projects"][project_id]
        return state, project

    def _items(self, project_id, current_manifest):
        count = self.db.execute("SELECT COUNT(*) FROM import_selections WHERE project_id=?", (project_id,)).fetchone()[0]
        require(count <= MAX_SAVED_SELECTIONS, "Persisted import selection inventory exceeds bounded history.",
                code="IMPORT_SELECTION_STORE_INVALID", status=503, category="SUPPORT")
        oversized = self.db.execute(
            "SELECT 1 FROM import_selections WHERE project_id=? AND length(CAST(body AS BLOB))>? LIMIT 1",
            (project_id, MAX_SELECTION_BYTES)).fetchone()
        require(oversized is None, "Persisted import selection body exceeds byte bound.",
                code="IMPORT_SELECTION_STORE_INVALID", status=503, category="SUPPORT")
        items = []
        for id_, project, body, digest in self.db.execute(
                "SELECT id,project_id,body,body_sha256 FROM import_selections WHERE project_id=? ORDER BY id",
                (project_id,)):
            try:
                value = ImportSelection.from_dict(json.loads(body)).to_dict()
            except (ValueError, TypeError, RecursionError) as exc:
                raise ContractError("IMPORT_SELECTION_STORE_INVALID", "Persisted import selection JSON invalid.", status=503, category="SUPPORT") from exc
            require((value["id"], value["project_id"]) == (id_, project)
                    and hash_value(value) == digest and value["namespace_id"] == self.namespace_id
                    and value["environment_kind"] == self.registry.environment_kind,
                    "Persisted import selection identity mismatch.", code="IMPORT_SELECTION_STORE_INVALID", status=503, category="SUPPORT")
            current = value["source_fingerprint"] == self.source_fingerprint and value["source_manifest_revision"] == current_manifest
            items.append({"intent": value, "intent_sha256": digest, "preview": selection_preview(value),
                          "source_binding": "CURRENT" if current else "STALE",
                          "execution": "NOT_REQUESTED", "source_registration": "NOT_PERFORMED"})
        require(len(items) <= MAX_SAVED_SELECTIONS, "Import selection count corrupted.",
                code="IMPORT_SELECTION_STORE_INVALID", status=503, category="SUPPORT")
        return items

    def read(self, project_id):
        state, project = self._context(project_id)
        data = {"schema_version": "import-selections/1", "project_id": project_id,
                "namespace_id": self.namespace_id, "source_fingerprint": self.source_fingerprint,
                "registry_revision": state["revision"],
                "source_manifest_revision": project["source_manifest_revision"],
                "items": self._items(project_id, project["source_manifest_revision"]),
                "max_saved_selections": MAX_SAVED_SELECTIONS,
                "execution": "NOT_REQUESTED", "byte_diagnostic": "FOREGROUND_CLI_ONLY",
                "app_import_worker": "NOT_IMPLEMENTED", "czi_decoder_qualification": "NOT_QUALIFIED",
                "scientific_execution": "NOT_RUN"}
        return snapshot("import-selections/" + project_id, hash_value(data),
                        self.registry.environment_kind, data)

    def execute(self, project_id, command):
        validate_command(command)
        require(command["environment_kind"] == self.registry.environment_kind,
                "Import selection command namespace mismatch.")
        closed(command["payload"], {"intent"})
        intent = ImportSelection.from_dict(command["payload"]["intent"]).to_dict()
        require(intent["project_id"] == project_id and intent["namespace_id"] == self.namespace_id
                and intent["environment_kind"] == self.registry.environment_kind
                and intent["source_fingerprint"] == self.source_fingerprint,
                "Import selection project/namespace/source mismatch.")
        fingerprint = hash_value({"action": "save_import_selection", "project_id": project_id, "command": command})
        self.db.execute("BEGIN IMMEDIATE")
        try:
            prior = self.db.execute("SELECT fingerprint,receipt FROM commands WHERE id=?",
                                    (command["command_id"],)).fetchone()
            if prior is not None:
                require(prior[0] == fingerprint, "Command ID уже использован.",
                        code="COMMAND_ID_CONFLICT", status=409)
                self.db.execute("ROLLBACK")
                return json.loads(prior[1])
            current = self.read(project_id)
            require(command["expected_revision"] == current["revision"], "Обновите import selections snapshot.",
                    code="REVISION_CONFLICT", status=409, stage="import-selection",
                    expected_dependencies={"import_selection_revision": command["expected_revision"]},
                    actual_dependencies={"import_selection_revision": current["revision"]})
            require(intent["source_manifest_revision"] == current["data"]["source_manifest_revision"],
                    "Source manifest изменился.", code="IMPORT_SOURCE_MANIFEST_CONFLICT", status=409)
            require(len(current["data"]["items"]) < MAX_SAVED_SELECTIONS,
                    "Достигнут явный engineering limit 32 saved selections; история не удаляется.",
                    code="IMPORT_SELECTION_LIMIT", status=409)
            state, _ = self._context(project_id)
            if intent["selection"]["mode"] == "REGISTERED":
                active = {r["id"] for r in inventory_view(state["data"], project_id)["source_revisions"]}
                require(set(intent["selection"]["source_revision_ids"]) <= active,
                        "Выбраны неактуальные или чужие source revisions.",
                        code="IMPORT_SOURCE_MANIFEST_CONFLICT", status=409)
            require(not self.db.execute("SELECT 1 FROM import_selections WHERE id=?", (intent["id"],)).fetchone(),
                    "Selection ID неизменяем.", code="ID_CONFLICT", status=409)
            self.db.execute("INSERT INTO import_selections VALUES(?,?,?,?)",
                            (intent["id"], project_id, canonical(intent), hash_value(intent)))
            new = self.read(project_id)
            receipt = {"command_id": command["command_id"], "accepted": True, "job_id": None,
                       "plan_id": intent["id"], "new_revision": new["revision"],
                       "environment_kind": self.registry.environment_kind, "blockers": []}
            event = {"schema_version": "event/1", "event_id": command["command_id"] + ":import-selection",
                     "occurred_at_utc": datetime.now(timezone.utc).isoformat(), "aggregate_type": "import-selection",
                     "aggregate_id": project_id, "previous_revision": current["revision"], "revision": new["revision"],
                     "job_id": None, "attempt_id": None, "event_type": "import-selection.saved",
                     "environment_kind": self.registry.environment_kind,
                     "payload": {"selection_id": intent["id"], "intent_sha256": hash_value(intent),
                                 "execution": "NOT_REQUESTED"},
                     "causal_command_id": command["command_id"]}
            self.db.execute("INSERT INTO commands VALUES(?,?,?)",
                            (command["command_id"], fingerprint, canonical(receipt)))
            self.db.execute("INSERT INTO outbox(event) VALUES(?)", (canonical(event),))
            self.db.execute("COMMIT")
            return receipt
        except Exception:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise
