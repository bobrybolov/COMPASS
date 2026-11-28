"""Read-only outbox presentation fed by the existing EventReplay owner."""
from compass_czi63x.records import EventRecord
from .foundation_client import ClientError


class EventHistory:
    def __init__(self, limit=500):
        if type(limit) is not int or not 1 <= limit <= 2000:
            raise ValueError("bounded event history required")
        self.limit = limit
        self.records = ()
        self.cursor = 0
        self.environment = None
        self.history_gap = False
        self.omitted = 0

    def apply(self, update):
        # Validate the whole update before changing the visible history.
        try:
            records = tuple(EventRecord.from_dict(x) for x in update.events)
            environment = update.snapshot.environment_kind if update.snapshot is not None else self.environment
            if any(r.to_dict()["environment_kind"] != environment for r in records):
                raise ValueError("mixed event namespace")
            if (self.environment is not None and environment != self.environment
                    and not update.snapshot_recovered):
                raise ValueError("namespace changed without snapshot recovery")
        except (ValueError, TypeError, KeyError) as exc:
            raise ClientError("UI_INVALID_EVENT_HISTORY", "Контекст журнала событий не подтверждён.") from exc
        if update.cursor < self.cursor and not update.snapshot_recovered:
            return
        retained = () if update.snapshot_recovered else self.records
        known = {r.to_dict()["event_id"] for r in retained}
        watermark = 0 if update.snapshot_recovered else self.cursor
        incoming = tuple(r for r in records
                         if r.to_dict()["seq"] > watermark and r.to_dict()["event_id"] not in known)
        combined = retained + incoming
        dropped = max(0, len(combined) - self.limit)
        self.omitted = dropped if update.snapshot_recovered else self.omitted + dropped
        self.records = combined[-self.limit:]
        self.cursor = update.cursor
        self.environment = environment
        self.history_gap = self.history_gap or update.snapshot_recovered
