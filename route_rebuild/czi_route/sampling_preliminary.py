"""Explicit, project-bound use of the current preliminary H3 rating.

This admission is for annotation development. It does not qualify a rating or
turn a previously exposed CHECK acquisition into independent validation.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3

from .core import RouteError, TARGETS, check_cancel, finite, identity

MODE = "CURRENT_PRELIMINARY_RANK3_V1"
SCHEMA = "czi-route.preliminary-sampling-policy/1"
CHECK_PREVIEW = "independent_check_preview"
LEGACY_ADMISSION = "OWNER_ACCEPTED_PRELIMINARY_PROFILE"
LEGACY_AMENDMENT = "a9407898a427e8933ebdf33d087310e88f9215e74190c61923310a86eee28c8d"


def _require(condition, code, message):
    if not condition:
        raise RouteError(code, message)


def _binding(project):
    result = {}
    for scene in project.list("scene"):
        key = scene["id"]
        window = project.get("window", key) or {}
        result[key] = {
            "source_sha256": scene.get("source_sha256"),
            "source_z": scene.get("source_z"),
            "channel_map": scene.get("channel_map"),
            "selectors": scene.get("selectors"),
            "shape_yx": scene.get("shape_yx"),
            "spacing_xyz_um": scene.get("spacing_xyz_um"),
            "window": {k: window.get(k) for k in
                       ("scene_key", "source_sha256", "source_z", "method", "stale")},
        }
    return result


def _source_roles(project):
    """A new W/rating cannot erase source-level TRAIN/CHECK exposure."""
    roles = {}
    def remember(row):
        _require(isinstance(row, dict) and isinstance(row.get("role"), str),
                 "SOURCE_ROLE_HISTORY_INVALID", "В истории TRAIN/CHECK отсутствует явная роль задания.")
        role = row["role"].removeprefix("DEMO_")
        if role in ("TRAIN", "TRAIN_DEVELOPMENT"):
            role = "TRAIN"
        elif role in ("CHECK", "CHECK_DEVELOPMENT", "CHECK_LOCKED"):
            role = "CHECK"
        else:
            return
        source = row.get("source_sha256")
        _require(_sha256(source), "SOURCE_ROLE_HISTORY_INVALID",
                 "В истории TRAIN/CHECK не подтверждена идентичность исходного CZI.")
        roles.setdefault(source, set()).add(role)
    snapshots = project.list("sample_version")
    current = project.get("sample", "current")
    if current is not None:
        snapshots.append(current)
    for sample in snapshots:
        if sample.get("frozen"):
            for row in sample.get("selected", []):
                remember(row)
    for task in project.list("annotation_task"):
        remember(task)  # Stale tasks still record prior exposure.
    return {key: sorted(value) for key, value in sorted(roles.items())}


def _check_roles(selected, history):
    conflicts = []
    for row in selected:
        role = "TRAIN" if row["role"] == "TRAIN_DEVELOPMENT" else "CHECK"
        previous = history.get(row["source_sha256"], [])
        if previous and previous != [role]:
            conflicts.append(dict(source_sha256=row["source_sha256"], previous=previous,
                                  proposed=role, scene_key=row["scene_key"]))
    if conflicts:
        raise RouteError("SOURCE_ROLE_HISTORY_CONFLICT",
            "Новый состав меняет прежнюю роль исходного CZI в TRAIN/CHECK. "
            "Зафиксированная выборка и история сохранены; автоматическая смена ролей запрещена.",
            conflicts=conflicts)


def _sha256(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def rating_digest(project):
    """Hash canonical persisted JSON without decoding every object on Qt's thread."""
    db = vars(project).get("db")
    if db is not None:
        row = db.execute("SELECT value FROM records WHERE kind='rating' AND id='current'").fetchone()
        _require(row is not None, "RATING_REQUIRED", "Сначала рассчитайте рейтинг.")
        return hashlib.sha256(row[0].encode()).hexdigest()
    cached = vars(project).get("_rating_digest")
    return cached if cached is not None else identity(project.get("rating", "current"))


def _policy(project, rating, *, legacy=False):
    _require(isinstance(project.meta("id"), str) and bool(project.meta("id")),
             "SAMPLING_PROJECT_REQUIRED", "Нужен зарегистрированный проект с собственной идентичностью.")
    _require(type(project.meta("biological_n")) is int and project.meta("biological_n") == 1,
             "SAMPLING_BIOLOGICAL_UNIT", "Выборка относится к одному биологическому образцу.")
    _require(rating.get("schema") == "czi-route.rating/1" and rating.get("method") == "P02/3.0"
             and rating.get("scientific_qualification") is False,
             "PRELIMINARY_RATING_REQUIRED", "Нужен текущий предварительный рейтинг RANK3 с сохранённым происхождением.")
    _require(not rating.get("stale"), "SAMPLING_RATING_STALE", "Рейтинг устарел; обновите его до выбора сцен.")
    profiles = {}
    for target in TARGETS:
        rows = [r for r in rating["rows"] if r.get("target") == target
                and (not legacy or r.get("admission") == LEGACY_ADMISSION)]
        profiles[target] = {}
        for field in ("profile_id", "model_sha256", "probe_profile_hash"):
            values = {r.get(field) for r in rows}
            _require(len(values) == 1 and all(isinstance(v, str) and v for v in values),
                     "INCOMPARABLE_SCORE_PROFILES", "Нужен один явный профиль рейтинга и модели для каждого канала.")
            profiles[target][field] = next(iter(values))
        # Older RANK3 packages do not have a contrast revision. Mixed revisions
        # within one target must still never share a sampling population.
        contrasts = {r.get("contrast_profile_sha256") for r in rows}
        _require(len(contrasts) == 1, "INCOMPARABLE_SCORE_PROFILES",
                 "В одном канале обнаружены разные редакции измерения контраста.")
        profiles[target]["contrast_profile_sha256"] = next(iter(contrasts))
    if legacy:
        _require(profiles["DAPI_nucleus"]["profile_id"] == "da14fbb0ac1080d2d1b8",
                 "SAMPLING_POLICY_MISMATCH", "Не совпал закреплённый профиль DAPI архивной партии.")
    policy = dict(schema=SCHEMA, mode=MODE, project_id=project.meta("id"),
                rating_hash=rating_digest(project), profiles=profiles, scene_bindings=_binding(project),
                prior_source_roles=_source_roles(project),
                score="H3", assignment="P06_SOURCE_DISJOINT_JOINT_QUANTILES_V1",
                score_semantics="CONDITIONAL_PRELIMINARY_NOT_STRICT_QUALIFIED",
                scope="DEVELOPMENT_SOURCE_DISJOINT_ONLY", scientific_qualification=False)
    if legacy:
        policy.update(archived_admission=LEGACY_ADMISSION, owner_amendment_sha256=LEGACY_AMENDMENT)
    return policy


def _ordered_z(value):
    return (isinstance(value, list) and bool(value)
            and all(type(z) is int and z >= 0 for z in value)
            and value == list(range(value[0], value[0] + len(value))))


def candidates(rating, policy):
    """Read scalar metadata only; do not materialize W, masks or GT."""
    _require(policy.get("schema") == SCHEMA and policy.get("mode") == MODE
             and policy.get("scientific_qualification") is False
             and policy.get("score") == "H3" and policy.get("rating_hash") == identity(rating),
             "SAMPLING_POLICY_MISMATCH", "Рейтинг изменился после подготовки политики выборки.")
    grouped = {}
    legacy = policy.get("archived_admission")
    for row in rating["rows"]:
        if legacy and row.get("admission") != legacy:
            continue
        channels = grouped.setdefault(row["scene_key"], {})
        _require(row["target"] in TARGETS, "INVALID_SAMPLING_INPUT", "Неизвестный канал рейтинга.")
        _require(row["target"] not in channels, "AMBIGUOUS_SCORE_PROFILE",
                 "Для сцены и канала есть несколько строк рейтинга.")
        channels[row["target"]] = row
    accepted, excluded = [], []
    bindings = policy["scene_bindings"]
    policy_hash = identity(policy)
    for key in sorted(set(grouped) | set(bindings)):
        channels = grouped.get(key, {})
        binding = bindings.get(key)
        reasons = []
        if binding is None:
            reasons.append("FOREIGN_PROJECT_SCENE")
        if set(channels) != set(TARGETS):
            reasons.append("MISSING_TARGET_CHANNEL")
        if not reasons:
            window = binding["window"]
            window_unregistered = bool(legacy and window["source_z"] is None and not window["stale"])
            z = channels[TARGETS[0]].get("core_source_z") if window_unregistered else window["source_z"]
            mapping = binding["channel_map"]
            sha = binding["source_sha256"]
            if not _sha256(sha):
                reasons.append("SOURCE_IDENTITY_REQUIRED")
            if (not _ordered_z(binding["source_z"]) or not _ordered_z(z)
                    or not set(z) <= set(binding["source_z"]) or window["stale"]
                    or not window_unregistered and (window["scene_key"] not in (None, key)
                    or window["source_sha256"] != binding["source_sha256"])):
                reasons.append("CURRENT_COMMON_WINDOW_REQUIRED")
            if (not isinstance(mapping, dict) or set(mapping) != set(TARGETS)
                    or not all(type(v) is int and v >= 0 for v in mapping.values())
                    or len(set(mapping.values())) != len(TARGETS)):
                reasons.append("CHANNEL_MAPPING_REQUIRED")
            for target in TARGETS:
                row = channels[target]
                if row.get("stale"):
                    reasons.append("SOURCE_INPUTS_SUPERSEDED")
                if row.get("domain") != "window":
                    reasons.append("WINDOW_RATING_DOMAIN_REQUIRED")
                if (row.get("source_sha256") != binding["source_sha256"]
                        or row.get("core_source_z") != z
                        or row.get("expected_z") != binding["source_z"]):
                    reasons.append("CHANNEL_LINEAGE_MISMATCH")
                if any(row.get(k) != v for k, v in policy["profiles"][target].items()):
                    reasons.append("INCOMPARABLE_SCORE_PROFILES")
                if (row.get("admission") != (legacy or "PRELIMINARY_UNQUALIFIED")
                        or row.get("scientific_qualification") is not False):
                    reasons.append("CURRENT_PRELIMINARY_SCOPE_REQUIRED")
                try:
                    if not 0 <= finite(row.get("H3")) <= 100:
                        reasons.append("RATING_UNAVAILABLE")
                except RouteError:
                    reasons.append("RATING_UNAVAILABLE")
            if not reasons:
                accepted.append(dict(scene_key=key, source_sha256=binding["source_sha256"],
                    core_source_z=list(z), H={t: channels[t]["H3"] for t in TARGETS},
                    profiles={t: channels[t]["profile_id"] for t in TARGETS},
                    policy_hash=policy_hash, preliminary=True))
        if reasons:
            excluded.append(dict(scene_key=key, reasons=sorted(set(reasons))))
    return accepted, excluded


def plan_for_project(project, *, replace_check=False, archive_scenes=()):
    """Create a preview; the caller owns any subsequent project transaction."""
    from .sampling import assign_six
    rating = project.get("rating", "current")
    _require(rating is not None, "RATING_REQUIRED", "Сначала рассчитайте рейтинг.")
    original = project.get("sample", "current") if replace_check else None
    previous_policy = (original or {}).get("policy", {})
    legacy = (LEGACY_ADMISSION in (previous_policy.get("mode"), previous_policy.get("archived_admission")) and
              previous_policy.get("owner_amendment_sha256") in (None, LEGACY_AMENDMENT))
    policy = _policy(project, rating, legacy=legacy)
    rows, excluded = candidates(rating, policy)
    if replace_check:
        _require(original and original.get("frozen") and not original.get("stale") and original.get("freeze_id"),
                 "FROZEN_SAMPLE_REQUIRED", "Для замены CHECK нужна действующая выборка с двумя TRAIN.")
        train = [r for r in original["selected"] if r["role"].removeprefix("DEMO_").split("_", 1)[0] == "TRAIN"]
        _require(len(train) == 2 and len({r["source_sha256"] for r in train}) == 2
                 and all(_current_member(policy, r) for r in train),
                 "SAMPLE_TRAIN_CHANGED", "Обе исходные TRAIN-сцены должны совпадать с текущими CZI и Z.")
        archive_scenes = sorted(set(archive_scenes))
        seen = _excluded_check_files(policy, policy["prior_source_roles"], archive_scenes)
        result = assign_six(rows, retained_train=train, excluded_sources=seen)
        result["check_replacement"] = dict(parent_id=original["freeze_id"], excluded_files=sorted(seen),
                                           archive_scenes=archive_scenes)
    else:
        result = assign_six(rows)
    _check_roles(result.get("selected", []), policy["prior_source_roles"])
    result.setdefault("candidate_count", len(rows))
    result.update(policy=policy, excluded=excluded, rating_hash=policy["rating_hash"],
                  development_exposed=True, scientific_qualification=False)
    result["preview_digest"] = _preview_digest(result)
    return result


def _preview_digest(sample):
    keys = ("state", "policy", "selected", "excluded", "rating_hash", "candidate_count",
            "development_exposed", "scientific_qualification")
    value = {k: sample.get(k) for k in keys}
    if "check_replacement" in sample:
        value["check_replacement"] = sample["check_replacement"]
    return identity(value)


def _current_member(policy, member):
    scene = policy["scene_bindings"].get(member["scene_key"], {})
    window = scene.get("window", {})
    if scene.get("source_sha256") != member["source_sha256"] or window.get("stale"):
        return False
    if policy.get("archived_admission") and window.get("source_z") is None:
        z = member["core_source_z"]
        return _ordered_z(z) and set(z) <= set(scene.get("source_z") or [])
    return window.get("source_sha256") == member["source_sha256"] and window.get("source_z") == member["core_source_z"]


def _excluded_check_files(policy, history, archive_scenes):
    files = {s["source_sha256"] for scene, s in policy["scene_bindings"].items()
             if scene in archive_scenes and s.get("source_sha256")}
    return files | set(history)


def validate_plan(project, sample, *, archive_scenes=()):
    """Recheck the exact preview and its inputs without repeating assignment."""
    if sample.get("policy", {}).get("mode") != MODE:
        return  # Existing imported and qualified contracts keep their own gates.
    policy = sample["policy"]
    _require(policy.get("schema") == SCHEMA and policy.get("project_id") == project.meta("id")
             and type(project.meta("biological_n")) is int and project.meta("biological_n") == 1
             and policy.get("scene_bindings") == _binding(project)
             and sample.get("rating_hash") == policy.get("rating_hash") == rating_digest(project)
             and sample.get("preview_digest") == _preview_digest(sample),
             "SAMPLE_INPUTS_CHANGED", "Проект, рейтинг или Z-окна изменились; пересчитайте выборку.")
    history = {key: set(value) for key, value in policy.get("prior_source_roles", {}).items()}
    current_roles = _source_roles(project)
    for key, roles in current_roles.items():
        history.setdefault(key, set()).update(roles)
    _check_roles(sample.get("selected", []), {key: sorted(roles) for key, roles in history.items()})
    replacement = sample.get("check_replacement")
    if replacement and not sample.get("frozen"):
        original = project.get("sample", "current") or {}
        _require(original.get("frozen") and not original.get("stale")
                 and original.get("freeze_id") == replacement["parent_id"],
                 "SAMPLE_CHANGED", "Действующая выборка изменилась. Подготовьте новый CHECK.")
        seen = _excluded_check_files(policy, history, set(archive_scenes) | set(replacement["archive_scenes"]))
        selected = sample["selected"]
        if sample["state"] != "SELECTION_PLAN_READY":
            return
        train = [r for r in original["selected"] if r["role"].removeprefix("DEMO_").split("_", 1)[0] == "TRAIN"]
        checks = selected[2:]
        _require(selected[:2] == train and len(checks) == 4 and len({r["source_sha256"] for r in checks}) == 4
                 and all(r["role"] == "CHECK_DEVELOPMENT" and _current_member(policy, r) for r in checks),
                 "SAMPLE_CHANGED", "Выборка должна содержать прежние TRAIN и четыре допустимых CHECK.")
        _require(all(r["source_sha256"] not in seen for r in checks),
                 "SAMPLE_CHECK_EXPOSED", "У одного из предложенных CHECK появился предыдущий просмотр. Обновите черновик.")


def preview_directory(directory, cancel=None, progress=None, *, replace_check=False, experiment=None):
    """Coherent read-only snapshot for the existing project-owned worker."""
    check_cancel(cancel)
    file = Path(directory).resolve() / "project.sqlite3"
    with sqlite3.connect(file.as_uri() + "?mode=ro", uri=True) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        metadata = {k: json.loads(v) for k, v in db.execute("SELECT key,value FROM metadata")}
        _require(metadata.get("schema") == "czi-route.project/1", "SAMPLING_PROJECT_REQUIRED",
                 "Нужен существующий проект COMPASS.")
        records = {}
        rating_hash = None
        for kind, key, raw in db.execute("SELECT kind,id,value FROM records WHERE kind IN "
                                       "('rating','scene','window','sample','sample_version','annotation_task')"):
            if kind == "rating" and key != "current":
                continue
            records[(kind, key)] = json.loads(raw)
            if kind == "rating":
                rating_hash = hashlib.sha256(raw.encode()).hexdigest()
    check_cancel(cancel)
    if progress:
        progress(1, 2, "Выбор четырёх новых CHECK" if replace_check else "Выбор 2 TRAIN и 4 CHECK по текущему рейтингу")

    class Snapshot:
        def __init__(self):
            self._rating_digest = rating_hash

        def meta(self, key):
            return metadata.get(key)

        def get(self, kind, key):
            return records.get((kind, key))

        def list(self, kind):
            return [v for (k, _), v in records.items() if k == kind]

    archive_scenes = check_exposures(experiment, metadata["id"]) if replace_check else ()
    result = plan_for_project(Snapshot(), replace_check=replace_check, archive_scenes=archive_scenes)
    check_cancel(cancel)
    if progress:
        progress(2, 2, "Предварительный состав готов к просмотру")
    return result


def check_exposures(experiment, project_id):
    if experiment is None:
        return ()
    from .learning_channel_validation import reserved_check_scenes
    return reserved_check_scenes(experiment, project_id)
