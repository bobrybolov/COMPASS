"""Transactional acquired-plane annotation with durable undo/redo and review."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import sys
import uuid
import zlib
from pathlib import Path

import numpy as np
from scipy import ndimage
from skimage.draw import polygon
from skimage.measure import label as label_components

from .core import RouteError, atomic_bytes, atomic_json, canonical, file_hash, identity
from .project import now


def encode_array(array: np.ndarray) -> str:
    buffer = io.BytesIO()
    np.save(buffer, array, allow_pickle=False)
    return base64.b64encode(zlib.compress(buffer.getvalue(), 3)).decode("ascii")


def decode_array(value: str) -> np.ndarray:
    return np.load(io.BytesIO(zlib.decompress(base64.b64decode(value))), allow_pickle=False)


def polygon_mask(points_yx: list[tuple[float, float]], shape: tuple[int, int]) -> np.ndarray:
    if len(points_yx) < 3:
        raise RouteError("CONTOUR_NOT_CLOSED", "Для замкнутого контура нужны минимум три точки.")
    points = np.asarray(points_yx, dtype=float)
    if not np.isfinite(points).all():
        raise RouteError("INVALID_CONTOUR", "Координаты контура должны быть конечными.")
    rr, cc = polygon(points[:, 0], points[:, 1], shape)
    result = np.zeros(shape, dtype=bool)
    result[rr, cc] = True
    if not result.any():
        raise RouteError("EMPTY_CONTOUR", "Контур не содержит пикселей изображения.")
    return result


class Annotation:
    def __init__(self, project, task_id: str, shape_zyx: tuple[int, int, int], lineage: dict,
                 initial_labels: np.ndarray | None = None, valid_support: np.ndarray | None = None):
        self.project, self.task_id, self.lineage = project, task_id, lineage
        if len(shape_zyx) != 3 or shape_zyx[0] < 1 or tuple(shape_zyx[1:]) != (512, 512):
            raise RouteError("ANNOTATION_GRID_REQUIRED", "Аннотирование использует полный FOV 512×512 и приобретённые Z.")
        saved = project.db.execute("SELECT state,history,cursor,settings FROM annotation_states WHERE id=?", (task_id,)).fetchone()
        if saved:
            state = json.loads(zlib.decompress(saved[0]))
            if state["lineage_hash"] != identity(lineage):
                raise RouteError("STALE_ANNOTATION_LINEAGE", "Изменились изображения или геометрия этого задания.")
            self.labels = decode_array(state["labels"])
            self.support = decode_array(state["support"])
            self.review = decode_array(state["review"])
            self.history = json.loads(zlib.decompress(saved[1]))
            self.cursor = saved[2]
            self.settings = json.loads(saved[3])
            self.next_id = state["next_id"]
            self.last_frozen = state.get("last_frozen")
            if self.labels.shape != shape_zyx:
                raise RouteError("ANNOTATION_SHAPE_CHANGED", "Изменилась форма задания.")
        else:
            self.labels = np.zeros(shape_zyx, dtype=np.uint32)
            if valid_support is not None and not np.isin(valid_support,[0,1]).all():
                raise RouteError('INVALID_SUPPORT','Поддержка должна содержать только 0/1; значения не округляются.')
            self.support = np.ones(shape_zyx, dtype=np.uint8) if valid_support is None else np.asarray(valid_support, dtype=np.uint8).copy()
            if self.support.shape != shape_zyx or not np.isin(self.support, [0, 1]).all():
                raise RouteError("INVALID_SUPPORT", "Поддержка должна быть отдельным массивом 0/1 той же формы.")
            mapping = []
            if initial_labels is not None:
                if (initial_labels.shape != shape_zyx or initial_labels.dtype.kind not in "ui"
                        or np.any(initial_labels < 0) or np.any(initial_labels > np.iinfo(np.uint32).max)):
                    raise RouteError("INVALID_PRELABELS", "Предразметка должна иметь целую неотрицательную сетку ZYX.")
                # Numeric IDs repeated on two source planes are independent
                # until a human explicitly links them through acquired Z.
                next_id = 1
                for zi in range(shape_zyx[0]):
                    for original_id in np.unique(initial_labels[zi]):
                        if original_id == 0:
                            continue
                        self.labels[zi][initial_labels[zi] == original_id] = next_id
                        mapping.append({"z_index": zi, "local_id": int(original_id), "edit_id": next_id})
                        next_id += 1
            self.review = np.zeros(shape_zyx[0], dtype=np.uint8)
            self.history, self.cursor = [], 0
            self.next_id = int(self.labels.max()) + 1
            self.last_frozen = None
            self.settings = {"show_masks": True, "show_ids": True, "view": "V", "z": 0}
            if mapping:
                self.project.put("prelabel_mapping", task_id, {"task_id": task_id, "mapping": mapping, "lineage": lineage})
            self.save()
        self.validate_state()

    @property
    def engineering(self):
        return (self.project.meta('validation_scope') == 'ENGINEERING_GUI_TEST'
                or self.lineage.get('data_kind') == 'SYNTHETIC_DEMONSTRATION'
                or self.project.setting('data_kind') == 'SYNTHETIC_DEMONSTRATION'
                or self.lineage.get('role','').startswith('DEMO_'))

    def validate_state(self, *, freeze=False):
        shape = self.labels.shape
        if (self.labels.ndim != 3 or shape[0] < 1 or shape[1:] != (512,512)
                or self.labels.dtype.kind != 'u' or self.labels.dtype.itemsize != 4):
            raise RouteError('INVALID_ANNOTATION_LABELS','Разметка должна быть uint32 ZYX на приобретённой сетке 512×512.')
        if self.support.shape != shape or self.support.dtype != np.uint8 or not np.isin(self.support,[0,1]).all():
            raise RouteError('INVALID_SUPPORT','Поддержка должна быть отдельным uint8 массивом 0/1 той же сетки.')
        if self.review.shape != (shape[0],) or self.review.dtype != np.uint8 or not np.isin(self.review,[0,1]).all():
            raise RouteError('INVALID_REVIEW','Review должен содержать одну отметку 0/1 для каждого приобретённого Z.')
        if (type(self.cursor) is not int or not 0 <= self.cursor <= len(self.history)
                or type(self.next_id) is not int or not 1 <= self.next_id <= 2**32
                or self.next_id <= int(self.labels.max())):
            raise RouteError('INVALID_ANNOTATION_HISTORY','Нарушены позиция истории или следующий устойчивый ID.')
        if freeze:
            required = {'working_sha256','display_sha256','source_z','spacing_zyx_um','target','geometry_hash'}
            if not required.issubset(self.lineage):
                raise RouteError('REFERENCE_LINEAGE_MISSING','Не хватает происхождения изображений или геометрии GT.')
            z, spacing = self.lineage['source_z'], self.lineage['spacing_zyx_um']
            if (len(z) != shape[0] or any(type(i) is not int or i < 0 for i in z)
                    or z != sorted(set(z)) or len(spacing) != 3 or not np.isfinite(spacing).all()
                    or any(v <= 0 for v in spacing)):
                raise RouteError('REFERENCE_GEOMETRY_INVALID','Нужны точные source-Z и положительные конечные шаги Z/Y/X.')

    def save(self, event: dict | None = None) -> None:
        self.validate_state()
        state = {"labels": encode_array(self.labels), "support": encode_array(self.support),
                 "review": encode_array(self.review), "next_id": self.next_id,
                 "lineage_hash": identity(self.lineage), "last_frozen": self.last_frozen}
        with self.project.db:
            if event is not None:
                event = dict(event, task_id=self.task_id)
                self.project._put_no_commit("annotation_event", event["id"], event)
            self.project.db.execute("INSERT OR REPLACE INTO annotation_states VALUES(?,?,?,?,?)",
                                    (self.task_id, zlib.compress(canonical(state)),
                                     zlib.compress(canonical(self.history)), self.cursor,
                                     canonical(self.settings).decode()))

    def new_id(self) -> int:
        if self.next_id > np.iinfo(np.uint32).max:
            raise RouteError("LABEL_ID_EXHAUSTED", "Исчерпан диапазон устойчивых uint32 ID.")
        return self.next_id

    def _transaction(self, changes: dict[int, tuple[np.ndarray, np.ndarray]], tool: str, details: dict) -> bool:
        self.require_resolved_overlap()
        patches = []
        for z, (labels, support) in changes.items():
            if labels.shape != self.labels[z].shape or support.shape != self.support[z].shape:
                raise RouteError("EDIT_SHAPE_MISMATCH", "Правка имеет неверную форму.")
            changed = (labels != self.labels[z]) | (support != self.support[z])
            if not changed.any():
                continue
            yy, xx = np.where(changed)
            box = [int(yy.min()), int(yy.max()) + 1, int(xx.min()), int(xx.max()) + 1]
            sl = np.s_[box[0]:box[1], box[2]:box[3]]
            patches.append({"z": z, "box": box, "labels_before": encode_array(self.labels[z][sl]),
                            "labels_after": encode_array(labels[sl].astype(np.uint32)),
                            "support_before": encode_array(self.support[z][sl]),
                            "support_after": encode_array(support[sl].astype(np.uint8)),
                            "review_before": int(self.review[z]), "review_after": 0})
        if not patches:
            return False
        event = {"id": str(uuid.uuid4()), "at": now(), "tool": tool, "details": details, "patches": patches,
                 "actor": "AUTOMATED_GUI_TEST" if self.engineering else "USER_ACTION",
                 "view_context": self.settings.get('view','V'),
                 "source_z": [self.lineage['source_z'][p['z']] for p in patches] if 'source_z' in self.lineage else None,
                 "lineage_hash": identity(self.lineage), "successor_of": self.last_frozen}
        previous_history,previous_cursor,previous_id = self.history,self.cursor,self.next_id
        self.history = self.history[:self.cursor] + [event]
        self.cursor += 1
        self._apply_event(event, True)
        self.next_id = max(self.next_id, int(self.labels.max()) + 1)
        try:
            self.save(event)
        except Exception:
            self._apply_event(event,False)
            self.history,self.cursor,self.next_id = previous_history,previous_cursor,previous_id
            raise
        return True

    def _apply_event(self, event: dict, forward: bool) -> None:
        suffix = "after" if forward else "before"
        for patch in event["patches"]:
            z, (y0, y1, x0, x1) = patch["z"], patch["box"]
            self.labels[z, y0:y1, x0:x1] = decode_array(patch["labels_" + suffix])
            self.support[z, y0:y1, x0:x1] = decode_array(patch["support_" + suffix])
            self.review[z] = patch["review_" + suffix]

    def undo(self) -> bool:
        if self.overlap_draft is not None:
            return self._move_overlap_cursor(-1)
        if self.cursor == 0:
            return False
        previous_review=self.review.copy()
        self.cursor -= 1
        event=self.history[self.cursor]
        self._apply_event(event, False)
        try:
            self.save({"id": str(uuid.uuid4()), "at": now(), "tool": "UNDO", "event_id": event['id'], "cursor": self.cursor})
        except Exception:
            self._apply_event(event,True);self.review[:]=previous_review;self.cursor+=1
            raise
        return True

    def redo(self) -> bool:
        if self.overlap_draft is not None:
            return self._move_overlap_cursor(1)
        if self.cursor == len(self.history):
            return False
        previous_review=self.review.copy()
        event_id = self.history[self.cursor]["id"]
        event=self.history[self.cursor]
        self._apply_event(event, True)
        self.cursor += 1
        try:
            self.save({"id": str(uuid.uuid4()), "at": now(), "tool": "REDO", "event_id": event_id, "cursor": self.cursor})
        except Exception:
            self._apply_event(event,False);self.review[:]=previous_review;self.cursor-=1
            raise
        return True

    def apply_mask(self, z: int, mask: np.ndarray, object_id: int, *, replace=False, tool="DRAW",
                   details=None, retain_overlap=False) -> bool:
        self.require_resolved_overlap()
        if not isinstance(object_id, (int, np.integer)) or isinstance(object_id, bool) or not 0 < object_id <= np.iinfo(np.uint32).max:
            raise RouteError("INVALID_OBJECT_ID", "Выберите положительный устойчивый ID.")
        object_id=int(object_id)
        mask = np.asarray(mask, dtype=bool)
        if mask.shape != self.labels[z].shape:
            raise RouteError("EDIT_SHAPE_MISMATCH", "Правка имеет неверную форму.")
        labels = self.labels[z]
        intersection = mask & (labels != 0) & (labels != object_id)
        if intersection.any():
            if not retain_overlap:
                raise RouteError("OBJECT_OVERLAP", "Правка пересекает другую маску.",
                                 conflicting_ids=np.unique(labels[intersection]).astype(int).tolist())
            proposal = mask if replace else mask | (labels == object_id)
            self._save_overlap(dict(z=z, object_id=object_id, plane_sha256=self._plane_hash(z),
                                    masks=[encode_array(proposal)], cursor=0, tool=tool,
                                    details=dict(details or {}), initial_overlap_px=int(intersection.sum())))
            return True
        changed = self.labels[z].copy()
        if replace:
            changed[changed == object_id] = 0
        changed[mask] = object_id
        return self._transaction({z: (changed, self.support[z])}, tool, {"object_id": object_id, "replace": replace, **(details or {})})

    @property
    def overlap_draft(self):
        # Older readers preserve unknown settings when saving accepted labels.
        return self.settings.get("overlap_draft")

    def require_resolved_overlap(self):
        if self.overlap_draft is not None:
            raise RouteError("OVERLAP_DRAFT_PENDING", "Сначала исправьте и примите конфликтную маску или отбросьте её.")

    def _plane_hash(self, z):
        return hashlib.sha256(self.labels[z].tobytes()).hexdigest()

    def overlap_is_current(self):
        draft = self.overlap_draft
        return draft is not None and draft["plane_sha256"] == self._plane_hash(draft["z"])

    def _save_overlap(self, draft):
        previous = self.settings.copy()
        if draft is None:
            self.settings.pop("overlap_draft", None)
        else:
            self.settings["overlap_draft"] = draft
        try:
            self.save()
        except Exception:
            self.settings = previous
            raise

    def overlap_mask(self):
        draft = self.overlap_draft
        return decode_array(draft["masks"][draft["cursor"]])

    def overlap_pixels(self, mask):
        draft = self.overlap_draft
        labels = self.labels[draft["z"]]
        return mask & (labels != 0) & (labels != draft["object_id"])

    def edit_overlap(self, z, region, *, erase=False):
        draft = self.overlap_draft
        if draft is None or draft["z"] != z:
            raise RouteError("OVERLAP_DRAFT_PLANE", "Перейдите к слою конфликтной маски.")
        self._require_current_overlap()
        mask = self.overlap_mask()
        if mask.shape != region.shape:
            raise RouteError("EDIT_SHAPE_MISMATCH", "Правка имеет неверную форму.")
        updated = mask & ~region if erase else mask | region
        if not np.array_equal(mask, updated):
            masks = draft["masks"][:draft["cursor"] + 1] + [encode_array(updated)]
            self._save_overlap(dict(draft, masks=masks, cursor=len(masks) - 1))

    def _move_overlap_cursor(self, offset):
        draft = self.overlap_draft
        index = draft["cursor"] + offset
        if not 0 <= index < len(draft["masks"]):
            return False
        self._save_overlap(dict(draft, cursor=index))
        return True

    def _require_current_overlap(self):
        if not self.overlap_is_current():
            raise RouteError("OVERLAP_DRAFT_STALE", "Исходный слой изменился. Отбросьте черновик и повторите правку.")

    def accept_overlap(self):
        self._require_current_overlap()
        draft = self.overlap_draft
        mask = self.overlap_mask()
        if not mask.any() or self.overlap_pixels(mask).any():
            raise RouteError("OVERLAP_DRAFT_UNRESOLVED", "Для принятия нужна непустая маска без пересечений.")
        self.settings.pop("overlap_draft")
        try:
            changed = self.apply_mask(draft["z"], mask, draft["object_id"], replace=True, tool=draft["tool"],
                                      details={**draft["details"], "resolved_overlap_px": draft["initial_overlap_px"]})
            if not changed:
                self.save()
        except Exception:
            self.settings["overlap_draft"] = draft
            raise
        return changed

    def discard_overlap(self):
        self._save_overlap(None)

    def erase(self, z: int, mask: np.ndarray, object_id: int) -> bool:
        if object_id <= 0:
            raise RouteError("SELECT_OBJECT", "Для ластика выберите объект.")
        changed = self.labels[z].copy()
        changed[np.asarray(mask, dtype=bool) & (changed == object_id)] = 0
        return self._transaction({z: (changed, self.support[z])}, "ERASE_SELECTED", {"object_id": object_id})

    def fill(self, z: int, point_yx: tuple[int, int], object_id: int) -> bool:
        y, x = point_yx
        if not 0 <= y < self.labels.shape[1] or not 0 <= x < self.labels.shape[2]:
            raise RouteError("POINT_OUTSIDE_IMAGE", "Точка вне изображения.")
        if self.labels[z, y, x] != 0:
            raise RouteError("FILL_REQUIRES_EMPTY_REGION", "Выберите незаполненную замкнутую область.")
        free = self.labels[z] == 0
        components, _ = ndimage.label(free)
        region = components == components[y, x]
        if region[0].any() or region[-1].any() or region[:, 0].any() or region[:, -1].any():
            raise RouteError("OPEN_FILL_REGION", "Область открыта к краю кадра; весь фон не будет залит.")
        return self.apply_mask(z, region, object_id, tool="FILL", details={"point_yx": [y, x]})

    def region_ids(self, z: int, region: np.ndarray, mode: str) -> list[int]:
        if mode not in {"INTERSECTING", "FULLY_INSIDE"}:
            raise ValueError(mode)
        region = np.asarray(region, dtype=bool)
        if region.shape != self.labels[z].shape:
            raise RouteError("REGION_SHAPE_MISMATCH", "Неверная область удаления.")
        ids = [int(i) for i in np.unique(self.labels[z][region]) if i > 0]
        return ids if mode == "INTERSECTING" else [i for i in ids if not np.any((self.labels[z] == i) & ~region)]

    def delete_region(self, z: int, region: np.ndarray, mode: str, confirmed_ids: list[int]) -> bool:
        actual = self.region_ids(z, region, mode)
        if sorted(actual) != sorted(confirmed_ids):
            raise RouteError("DELETE_PREVIEW_CHANGED", "Набор ID изменился после предварительного просмотра.")
        changed = self.labels[z].copy()
        changed[np.isin(changed, actual)] = 0
        return self._transaction({z: (changed, self.support[z])}, "REGION_DELETE", {"mode": mode, "ids": actual,
                                                                                 "region_hash": identity(np.argwhere(region).tolist())})

    def link_on_plane(self, z: int, local_id: int, global_id: int) -> bool:
        if local_id <= 0 or global_id <= 0 or not np.any(self.labels == global_id):
            raise RouteError("LINK_ID_NOT_FOUND", "Выберите существующие ID для явной связи через Z.")
        changed = self.labels[z].copy()
        changed[changed == local_id] = global_id
        return self._transaction({z: (changed, self.support[z])}, "LINK_ACQUIRED_PLANE", {"from": local_id, "to": global_id})

    def unlink_on_plane(self, z: int, object_id: int) -> bool:
        if object_id <= 0 or not np.any(self.labels[z] == object_id):
            raise RouteError("SELECT_OBJECT", "Выберите существующий объект для разрыва связи.")
        changed = self.labels[z].copy()
        changed[changed == object_id] = self.new_id()
        return self._transaction({z: (changed, self.support[z])}, "UNLINK_ACQUIRED_PLANE", {"from": object_id, "to": self.new_id()})

    def merge(self, ids: list[int], destination_id: int) -> bool:
        if destination_id not in ids or len(set(ids)) < 2 or any(i <= 0 or not np.any(self.labels == i) for i in ids):
            raise RouteError("MERGE_REQUIRES_IDS", "Выберите минимум два ID и сохраняемый ID.")
        changes = {}
        for z in range(len(self.labels)):
            changed = self.labels[z].copy()
            changed[np.isin(changed, ids)] = destination_id
            changes[z] = changed, self.support[z]
        return self._transaction(changes, "MERGE_GLOBAL_IDS", {"ids": sorted(set(ids)), "destination_id": destination_id})

    def split(self, z: int, object_id: int, region: np.ndarray, *, fragment_point_yx: tuple[int, int] | None = None) -> bool:
        selected = self.labels[z] == object_id
        part = selected & region
        if not part.any() or not np.any(selected & ~region):
            raise RouteError("SPLIT_REQUIRES_TWO_PARTS", "Контур должен разделять выбранную маску на две непустые части.")
        changed = self.labels[z].copy()
        new_id = self.new_id()
        changed[part] = new_id
        details = {"from": object_id, "new_id": new_id}
        if fragment_point_yx is not None:
            details.update(method="CLICKED_4_CONNECTED_COMPONENT", point_yx=list(fragment_point_yx))
        return self._transaction({z: (changed, self.support[z])}, "SPLIT_SELECTED", details)

    def split_component(self, z: int, point_yx: tuple[int, int]) -> int | None:
        """Assign a new ID to the clicked 4-connected fragment on one acquired plane."""
        self.require_resolved_overlap()
        if not 0 <= z < len(self.labels):
            raise RouteError("PLANE_OUTSIDE_ANNOTATION", "Выберите приобретённый слой разметки.")
        y, x = point_yx
        plane = self.labels[z]
        if not (0 <= y < plane.shape[0] and 0 <= x < plane.shape[1]):
            raise RouteError("POINT_OUTSIDE_IMAGE", "Точка вне изображения.")
        object_id = int(plane[y, x])
        if object_id == 0:
            return None
        # ndimage.label's default 2D neighborhood joins edge-adjacent pixels.
        components, count = ndimage.label(plane == object_id)
        if count < 2:
            return None
        self.split(z, object_id, components == components[y, x], fragment_point_yx=(int(y), int(x)))
        return int(plane[y, x])

    def assign_rectangle_ids(self, z: int, box: tuple[int, int, int, int]) -> tuple[int, int]:
        """Reassign enclosed fragments on one plane. Return assigned and boundary-crossing counts."""
        self.require_resolved_overlap()
        if not 0 <= z < len(self.labels):
            raise RouteError("PLANE_OUTSIDE_ANNOTATION", "Выберите приобретённый слой разметки.")
        plane = self.labels[z]
        y0, x0, y1, x1 = box
        if not (0 <= y0 < y1 <= plane.shape[0] and 0 <= x0 < x1 <= plane.shape[1]):
            raise RouteError("ANNOTATION_RECTANGLE_OUTSIDE", "Рамка должна лежать внутри изображения.")
        region = np.s_[y0:y1, x0:x1]
        if not plane[region].any():
            return 0, 0
        # Label the whole plane so a frame never cuts a component into a new ID.
        # Equal input IDs are grouped only across shared pixel edges.
        components = label_components(plane, background=0, connectivity=1)
        totals = np.bincount(components.ravel())
        visible, first, inside = np.unique(components[region], return_index=True, return_counts=True)
        enclosed = (visible > 0) & (inside == totals[visible])
        crossing = int(np.count_nonzero((visible > 0) & ~enclosed))
        order = np.argsort(first[enclosed])
        selected = visible[enclosed][order]
        if not len(selected):
            return 0, crossing
        start = self.new_id()
        stop = start + len(selected)
        if stop - 1 > np.iinfo(np.uint32).max:
            raise RouteError("LABEL_ID_EXHAUSTED", "Не хватает устойчивых uint32 ID для всех фрагментов в рамке.")
        new_ids = range(start, stop)
        replacement = np.zeros(len(totals), dtype=np.uint32)
        replacement[selected] = new_ids
        changed = plane.copy()
        updated = replacement[components[region]]
        np.copyto(changed[region], updated, where=updated != 0)
        source_ids = plane[region].ravel()[first[enclosed][order]]
        assignments = [{"from": int(old), "new_id": new}
                       for old, new in zip(source_ids, new_ids, strict=True)]
        self._transaction({z: (changed, self.support[z])}, "REASSIGN_RECTANGLE_COMPONENTS",
                          {"box_yxyx": list(map(int, box)), "assignments": assignments, "crossing": crossing})
        return len(assignments), crossing

    def set_support(self, z: int, region: np.ndarray, known: bool) -> bool:
        support = self.support[z].copy()
        support[region] = int(known)
        return self._transaction({z: (self.labels[z], support)}, "SUPPORT", {"known": known})

    def mark_reviewed(self, z: int, value=True) -> None:
        if self.overlap_draft is not None and self.overlap_draft["z"] == z and value:
            self.require_resolved_overlap()
        previous=int(self.review[z])
        self.review[z] = int(value)
        verification = self.engineering
        event = {"id": str(uuid.uuid4()), "at": now(), "task_id": self.task_id, "z": z,
                 "reviewed": bool(value), "includes_background_and_identity": bool(value),
                 "review_actor": "AUTOMATED_GUI_TEST" if verification else "USER_ACTION",
                 "unknown_pixels": int(np.count_nonzero(self.support[z] == 0))}
        try:
            self.save(dict(event, tool="REVIEW_PLANE"))
        except Exception:
            self.review[z]=previous
            raise

    def set_visibility(self, masks: bool | None = None, ids: bool | None = None) -> None:
        previous=self.settings.copy()
        if masks is not None:
            self.settings["show_masks"] = bool(masks)
        if ids is not None:
            self.settings["show_ids"] = bool(ids)
        try:
            self.save()
        except Exception:
            self.settings=previous
            raise

    def export_reference(self) -> dict:
        import tifffile
        self.require_resolved_overlap()
        self.validate_state(freeze=True)
        if not self.review.all():
            raise RouteError("REVIEW_INCOMPLETE", "Для фиксации GT проверьте все приобретённые core-слои и фон.",
                             unreviewed_indices=np.flatnonzero(self.review == 0).astype(int).tolist())
        required = {"working_sha256", "display_sha256", "source_z", "spacing_zyx_um", "target", "geometry_hash"}
        if not required.issubset(self.lineage) or len(self.lineage["source_z"]) != len(self.labels):
            raise RouteError("REFERENCE_LINEAGE_MISSING", "Не хватает происхождения изображений или геометрии GT.")
        verification = self.engineering
        freeze_inputs = {"lineage": self.lineage, "labels": encode_array(self.labels),
                         "support": encode_array(self.support), "review": self.review.tolist()}
        if verification:
            freeze_inputs["validation_scope"] = "ENGINEERING_GUI_TEST"
        frozen_id = identity(freeze_inputs)
        destination = self.project.directory / "references" / self.task_id / frozen_id
        if (destination / "GT_manifest.json").exists():
            existing = json.loads((destination / "GT_manifest.json").read_text())
            if any(file_hash(destination / name) != digest for name,digest in existing["files"].items()):
                raise RouteError("FROZEN_REFERENCE_CHANGED", "Повреждена ранее зафиксированная версия разметки.")
            self.last_frozen = frozen_id
            self.save()
            if self.project.get("reference", frozen_id) is None:
                self.project.put("reference", frozen_id, dict(existing, path=str(destination.relative_to(self.project.directory))))
            return existing
        final_destination = destination
        if destination.exists():
            os.replace(destination, destination.with_name(frozen_id + ".incomplete-" + str(uuid.uuid4())))
        destination = destination.parent / (".writing-" + str(uuid.uuid4()))
        destination.mkdir(parents=True, exist_ok=False)
        dz, sy, sx = self.lineage["spacing_zyx_um"]
        for name, array in (("labels.ome.tif", self.labels.astype(np.uint32)), ("valid_support.ome.tif", self.support.astype(np.uint8))):
            buffer = io.BytesIO()
            tifffile.imwrite(buffer, array, ome=True, photometric="minisblack", metadata={"axes": "ZYX",
                "PhysicalSizeX": sx, "PhysicalSizeXUnit": "µm", "PhysicalSizeY": sy, "PhysicalSizeYUnit": "µm",
                "PhysicalSizeZ": dz, "PhysicalSizeZUnit": "µm"})
            atomic_bytes(destination / name, buffer.getvalue())
        objects = []
        for object_id in np.unique(self.labels):
            if not object_id:
                continue
            coordinates = np.argwhere(self.labels == object_id)
            planes = np.unique(coordinates[:, 0]).astype(int).tolist()
            flags = []
            if max(planes) - min(planes) + 1 != len(planes):
                flags.append("ACQUIRED_Z_GAP")
            if 0 in planes or len(self.labels) - 1 in planes:
                flags.append("CORE_Z_BOUNDARY")
            if np.any((coordinates[:,1] == 0) | (coordinates[:,1] == self.labels.shape[1]-1) |
                      (coordinates[:,2] == 0) | (coordinates[:,2] == self.labels.shape[2]-1)):
                flags.append("SPATIAL_XY_BOUNDARY")
            if np.any(self.support[self.labels == object_id] == 0):
                flags.append("UNKNOWN_SUPPORT_INTERSECTION")
            if any(ndimage.label(self.labels[z] == object_id)[1] > 1 for z in planes):
                flags.append("MULTIPLE_COMPONENTS_ON_PLANE")
            objects.append({"id": int(object_id), "source_z": [self.lineage["source_z"][z] for z in planes],
                            "voxel_count": len(coordinates), "topology_flags": flags})
        atomic_json(destination / "objects.json", objects)
        atomic_json(destination / "review.json", {"reviewed": self.review.tolist(), "source_z": self.lineage["source_z"],
                                                   "unknown_pixels": int(np.count_nonzero(self.support == 0))})
        source_task = self.project.get("annotation_task", self.task_id)
        if source_task is not None:
            atomic_json(destination / "source_task.json", source_task)
            source_scene = self.project.get("scene", source_task["scene_key"])
            if source_scene is not None:
                atomic_json(destination / "source_scene.json", source_scene)
        journal = [json.loads(r[0]) for r in self.project.db.execute(
            "SELECT value FROM events WHERE kind='annotation_event' ORDER BY seq")]
        journal = [e for e in journal if e.get("task_id") == self.task_id]
        atomic_bytes(destination / "events.jsonl", b"".join(canonical(e) + b"\n" for e in journal))
        files = {p.name: file_hash(p) for p in destination.iterdir() if p.is_file()}
        manifest = {"schema": "czi-route.GT/1", "id": frozen_id, "task_id": self.task_id,
                    "state": "FROZEN_ENGINEERING_GUI_TEST" if verification else "FROZEN_HUMAN_REVIEWED_REFERENCE",
                    "at": now(), "lineage": self.lineage,
                    "reference_class": "ENGINEERING_TEST_NOT_GROUND_TRUTH" if verification else "HUMAN_CORRECTED_MODEL_ASSISTED_REFERENCE",
                    "validation_scope": "ENGINEERING_GUI_TEST" if verification else "USER_REVIEW",
                    "previous": self.last_frozen,
                    "unknown_pixels": int(np.count_nonzero(self.support == 0)), "files": files,
                    "scientific_validation": "NOT_ESTABLISHED_BY_FREEZE",
                    "runtime_platform": sys.platform,
                    "source_task_record_present": source_task is not None,
                    "data_kind": self.lineage.get("data_kind", "REAL_OBSERVATIONS")}
        atomic_json(destination / "GT_manifest.json", manifest)
        os.replace(destination, final_destination)
        parent = os.open(final_destination.parent, os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        destination = final_destination
        self.last_frozen = frozen_id
        self.save()
        self.project.put("reference", frozen_id, dict(manifest, path=str(destination.relative_to(self.project.directory))))
        return manifest
