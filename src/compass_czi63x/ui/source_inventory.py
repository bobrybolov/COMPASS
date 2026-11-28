"""UI projections of existing SourceInventoryData and metadata-dictionary/1.

Shared RawSourceRecord/SceneSelectorRecord/MetadataDictionary remain authoritative.
This module performs no source-file, XML, array or scientific computation.
"""
from dataclasses import dataclass
from hashlib import sha256

from compass_czi63x.contracts import canonical, closed, identifier, require, text
from compass_czi63x.metadata_contract import MetadataDictionary
from compass_czi63x.source_contract import RawSourceRecord, SceneSelectorRecord
from .foundation_client import ClientError, Snapshot


def project_scope(snapshot):
    """Validate the actual ProjectsData subset used to establish S02 scope."""
    try:
        require(isinstance(snapshot, Snapshot) and snapshot.resource_id == "projects"
                and snapshot.state == "READY" and not snapshot.blockers,
                "Projects resource/state не подтверждены.")
        data = snapshot.data
        closed(data, {"items", "biological_n", "expected_design"})
        records = data["items"]
        require(isinstance(records, list) and isinstance(data["expected_design"], dict)
                and type(data["biological_n"]) is int and data["biological_n"] >= 0,
                "Projects inventory/denominator повреждены.")
        require(all(isinstance(row, dict) and identifier(row.get("id")) and text(row.get("title"))
                    for row in records)
                and len({row["id"] for row in records}) == len(records),
                "Project identity/title/uniqueness не подтверждены.")
        return records
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise ClientError("UI_INVALID_PROJECT_SCOPE",
                          "Project scope повреждён, заблокирован или относится к другому resource.") from exc



@dataclass(frozen=True)
class SourceInventoryView:
    snapshot: Snapshot
    sources: tuple[RawSourceRecord, ...]
    selectors: tuple[SceneSelectorRecord, ...]

    @classmethod
    def parse(cls, snapshot, *, project_id, environment_kind):
        try:
            require(isinstance(snapshot, Snapshot) and identifier(project_id),
                    "Нужен явный зарегистрированный project.")
            require(snapshot.resource_id == "sources/" + project_id and
                    snapshot.environment_kind == environment_kind and snapshot.state == "READY"
                    and not snapshot.blockers, "Source scope/environment/state не совпадает.")
            data = snapshot.data
            closed(data, {"project_id", "source_manifest_revision", "registration_status",
                          "expected_scope_known", "source_revisions", "scene_selectors",
                          "read_verification", "scientific_execution"})
            require(data["project_id"] == project_id, "Source inventory принадлежит другому project.")
            require(data["registration_status"] in {"NOT_REGISTERED", "DECLARED_NOT_READER_VERIFIED",
                                                       "DECLARED_WITH_VERIFIED_READ_RECEIPTS"}
                    and data["read_verification"] in {"NOT_VERIFIED", "PARTIALLY_VERIFIED_AT_CAPTURE",
                                                     "ALL_VERIFIED_AT_CAPTURE"}
                    and data["scientific_execution"] == "NOT_RUN",
                    "Неподдерживаемая qualification/execution семантика source inventory.")
            require(type(data["expected_scope_known"]) is bool and
                    (data["source_manifest_revision"] is None or text(data["source_manifest_revision"])),
                    "Неверный source manifest/scope.")
            require(isinstance(data["source_revisions"], list) and isinstance(data["scene_selectors"], list),
                    "Source/selector inventory должен быть списком.")
            sources = tuple(RawSourceRecord.from_dict(x) for x in data["source_revisions"])
            selectors = tuple(SceneSelectorRecord.from_dict(x) for x in data["scene_selectors"])
            indexed = {x.to_dict()["id"]: x for x in sources}
            require(len(indexed) == len(sources) and
                    len({x.to_dict()["id"] for x in selectors}) == len(selectors),
                    "Повторные source/selector IDs.")
            for source in sources:
                raw = source.to_dict()
                require(raw["environment_kind"] == environment_kind,
                        "Source record environment не совпадает.")
            for selector in selectors:
                selected = selector.to_dict()
                require(selected["source_revision_id"] in indexed,
                        "Selector ссылается на неактуальную source revision.")
                selector.validate_source(indexed[selected["source_revision_id"]])
            verified = sum(record.to_dict()["read_status"] == "VERIFIED" for record in sources)
            total = len(sources)
            expected = ("NOT_VERIFIED" if verified == 0 else
                        "ALL_VERIFIED_AT_CAPTURE" if verified == total else "PARTIALLY_VERIFIED_AT_CAPTURE")
            require(data["read_verification"] == expected,
                    "Read-at-capture aggregate противоречит полному активному списку.")
            require((data["registration_status"] == "DECLARED_WITH_VERIFIED_READ_RECEIPTS") == (verified > 0),
                    "Registration/read-at-capture states противоречат друг другу.")
            if data["registration_status"] == "NOT_REGISTERED":
                require(not sources and not selectors and data["source_manifest_revision"] is None,
                        "NOT_REGISTERED противоречит source manifest.")
            else:
                require(data["source_manifest_revision"] is not None,
                        "Declared source inventory требует явный manifest.")
            return cls(snapshot, sources, selectors)
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise ClientError("UI_INVALID_SOURCE_INVENTORY",
                              "Source inventory повреждён, устарел или не поддерживается.") from exc


    @property
    def read_counts(self):
        """Full active list only, never the displayed page or biological denominator."""
        return (sum(record.to_dict()["read_status"] == "VERIFIED" for record in self.sources),len(self.sources))

    @property
    def read_evidence_text(self):
        verified,total = self.read_counts
        return ("Доказательства чтения при capture: "+str(verified)+"/"+str(total)
            +" активных source revisions ["+self.snapshot.data["read_verification"]+"]. "
            +"Это не biological n, ожидаемые acquisitions или научное покрытие.")


@dataclass(frozen=True)
class DictionaryView:
    snapshot: Snapshot
    dictionary: MetadataDictionary
    protocol_status: str

    @classmethod
    def parse(cls, snapshot, profile_snapshot, *, expected_fingerprint, expected_project_id):
        try:
            require(isinstance(snapshot, Snapshot) and isinstance(profile_snapshot, Snapshot),
                    "Нужны typed source/dictionary snapshots.")
            require(snapshot.resource_id == "metadata-dictionary" and
                    snapshot.environment_kind == profile_snapshot.environment_kind == "DOCUMENT_ONLY",
                    "Словарь — только документальный источник.")
            profile, data = profile_snapshot.data, snapshot.data
            require(profile.get("schema_version") == "compass.source-profile/1" and
                    profile.get("project_id") == expected_project_id and
                    profile.get("source_fingerprint") == expected_fingerprint,
                    "Source profile pin/identity не совпадают.")
            closed(data, {"schema_version", "protocol_id", "protocol_revision", "source_sha256",
                          "source_fingerprint", "reader_reference", "fields", "evidence_kind",
                          "actual_metadata_extraction", "dictionary_sha256"})
            require(data["schema_version"] == "metadata-dictionary/1" and
                    data["evidence_kind"] == "DOCUMENT_ONLY" and data["actual_metadata_extraction"] == "NOT_RUN",
                    "Словарь не является извлечёнными metadata.")
            entry = next(x for x in profile["protocols"] if x["source_id"] == "P01")
            require(data["source_fingerprint"] == expected_fingerprint and
                    data["source_sha256"] == entry["sha256"] and
                    data["protocol_id"] == entry["protocol_id"] and
                    data["protocol_revision"] == entry["revision"], "P01 source revision не совпадает.")
            require(snapshot.revision == data["dictionary_sha256"], "Dictionary revision mismatch.")
            payload = {key: value for key, value in data.items() if key != "dictionary_sha256"}
            require(sha256(canonical(payload).encode()).hexdigest() == data["dictionary_sha256"],
                    "Dictionary content hash mismatch.")
            rows = data["fields"]
            require(isinstance(rows, list) and len(rows) == 76, "Нужны все76 определений P01.")
            keys = {"key", "source_path", "scope", "role", "unit_policy", "purpose", "notes"}
            for row in rows:
                closed(row, keys)
                require(all(isinstance(row[x], str) for x in keys) and
                        all(text(row[x]) for x in keys - {"notes"}), "Неверное определение metadata field.")
            require(len({row["key"] for row in rows}) == 76 and isinstance(data["reader_reference"], dict),
                    "Dictionary keys/reader reference повреждены.")
            return cls(snapshot, MetadataDictionary(snapshot.data_json), entry["status"])
        except (ValueError, TypeError, KeyError, StopIteration, RecursionError) as exc:
            raise ClientError("UI_INVALID_METADATA_DICTIONARY",
                              "Словарь P01 не соответствует принятому source pin или schema.") from exc
