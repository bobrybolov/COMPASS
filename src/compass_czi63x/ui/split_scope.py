"""Projection of registered groups for one biological unit, never a certified source closure."""
from dataclasses import dataclass
from compass_czi63x.contracts import canonical, closed, identifier, require, text
from .foundation_client import ClientError, Snapshot


@dataclass(frozen=True)
class SplitScope:
    registry: Snapshot
    project_id: str | None
    unit_id: str | None
    groups_json: str

    @property
    def groups(self):
        import json
        return tuple(json.loads(self.groups_json))

    @classmethod
    def parse(cls, snapshot, project_id):
        try:
            require(isinstance(snapshot, Snapshot) and snapshot.resource_id == "registry",
                    "Нужен реальный registry snapshot.")
            data = snapshot.data
            require(data["environment_kind"] == snapshot.environment_kind,
                    "Registry namespace mismatch.")
            require(isinstance(data["projects"], dict) and isinstance(data["biological_units"], dict)
                    and isinstance(data["source_groups"], dict), "Registry records отсутствуют.")
            require(project_id is None or identifier(project_id), "Неверный project ID.")
            project = data["projects"].get(project_id)
            unit_id = None
            if project is not None:
                require(project["id"] == project_id
                        and project["biological_unit_id"] in data["biological_units"],
                        "Project biological identity mismatch.")
                unit_id = project["biological_unit_id"]
            groups = []
            for key, group in data["source_groups"].items():
                closed(group, {"id", "biological_unit_id", "source_ids", "alias_ids", "provenance",
                               "closure_policy_revision", "scientific_qualification", "split_eligibility"})
                require(key == group["id"] and identifier(key)
                        and group["biological_unit_id"] in data["biological_units"],
                        "Source group identity mismatch.")
                for field in ("source_ids", "alias_ids"):
                    values = group[field]
                    require(isinstance(values, list) and all(text(x) for x in values)
                            and len(set(values)) == len(values), "Неверный source/alias manifest.")
                require(bool(group["source_ids"]) and text(group["provenance"])
                        and text(group["scientific_qualification"]) and text(group["split_eligibility"])
                        and (group["closure_policy_revision"] is None or text(group["closure_policy_revision"])),
                        "Неполный source closure status.")
                if unit_id is not None and group["biological_unit_id"] == unit_id:
                    groups.append(group)
            return cls(snapshot, project_id, unit_id, canonical(groups))
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise ClientError("UI_INVALID_SPLIT_SCOPE",
                              "Registry/group scope повреждён или не поддерживается.") from exc
