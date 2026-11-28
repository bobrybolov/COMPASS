"""View-only field search over a validated scalar presentation; no I/O or extraction."""
from dataclasses import dataclass
import json


@dataclass(frozen=True)
class FieldFilterEntry:
    field_key: str
    coverage_row: tuple
    observation_statuses: frozenset
    search_text: str


@dataclass(frozen=True)
class ScalarFieldIndex:
    entries: tuple
    observation_count: int

    @classmethod
    def build(cls, presentation):
        data = presentation.view.to_dict()
        observations = {}
        for value in data["observations"]:
            observations.setdefault(value["field_key"], []).append(value)
        entries = []
        for row, coverage in zip(presentation.coverage_rows(), data["coverage"], strict=True):
            key = coverage["field_key"]
            values = observations.get(key, ())
            searchable = dict(
                definition=presentation.attempt.dictionary_view.dictionary.definition(key),
                coverage=coverage, observations=values)
            entries.append(FieldFilterEntry(
                key, row, frozenset(value["status"] for value in values),
                json.dumps(searchable, ensure_ascii=False, sort_keys=True,
                           allow_nan=False).casefold()))
        return cls(tuple(entries), len(data["observations"]))

    @property
    def coverage_states(self):
        return tuple(sorted({entry.coverage_row[1] for entry in self.entries}))

    @property
    def observation_statuses(self):
        return tuple(sorted({status for entry in self.entries
                             for status in entry.observation_statuses}))

    def matching(self, *, query="", coverage_state=None, observation_status=None):
        """Return whole fields in source order; never hide a field's other observations."""
        needle = query.strip().casefold()
        return tuple(entry for entry in self.entries
                     if (not needle or needle in entry.search_text)
                     and (coverage_state is None or entry.coverage_row[1] == coverage_state)
                     and (observation_status is None
                          or observation_status in entry.observation_statuses))
