"""Immutable UI navigation context and request fencing; no backend schema."""
from dataclasses import dataclass, replace
from math import isfinite


@dataclass(frozen=True)
class PhysicalAnchor:
    world_frame_id: str
    z_um: float
    y_um: float
    x_um: float

    def __post_init__(self):
        if (not isinstance(self.world_frame_id, str) or not self.world_frame_id
                or not all(type(v) in (int, float) and isfinite(v)
                           for v in (self.z_um, self.y_um, self.x_um))):
            raise ValueError("Explicit physical frame and finite micrometre coordinates required")


@dataclass(frozen=True)
class NavigationContext:
    screen_id: str
    experiment_id: str | None = None
    project_id: str | None = None
    scene_id: str | None = None
    target: str | None = None
    generation_id: str | None = None
    source_z: int | None = None
    physical_anchor: PhysicalAnchor | None = None
    filters: tuple[tuple[str, str], ...] = ()
    scroll_position: int = 0

    def __post_init__(self):
        if self.screen_id not in {f"S{i:02}" for i in range(1, 16)}:
            raise ValueError("Unknown screen")
        if self.source_z is not None and (type(self.source_z) is not int or self.source_z < 0):
            raise ValueError("Invalid acquired source-Z index")
        if type(self.scroll_position) is not int or self.scroll_position < 0:
            raise ValueError("Invalid scroll position")


class ContextHistory:
    def __init__(self, initial: NavigationContext):
        self.current = initial
        self.revision = 0
        self._back = []
        self._request_ids = {}

    def navigate(self, screen_id, **changes):
        if changes.get("project_id", self.current.project_id) != self.current.project_id:
            changes = {"scene_id": None, "generation_id": None, "source_z": None,
                       "physical_anchor": None, "scroll_position": 0} | changes
        updated = replace(self.current, screen_id=screen_id, **changes)
        self._back.append(self.current)
        self.current = updated
        self.revision += 1
        return updated

    def back(self):
        if self._back:
            self.current = self._back.pop()
            self.revision += 1
        return self.current

    def begin_request(self, resource="default"):
        self._request_ids[resource] = self._request_ids.get(resource, 0) + 1
        return self.revision, resource, self._request_ids[resource]

    def accepts(self, request_token):
        revision, resource, number = request_token
        return revision == self.revision and self._request_ids.get(resource) == number
