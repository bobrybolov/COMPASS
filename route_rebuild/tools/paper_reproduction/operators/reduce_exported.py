"""Rebuild paired endpoint tables from the released per-object and per-field exports."""
import csv
from pathlib import Path

import four_neun_three_z_20261128 as links
import four_th_check_signal as signal
import four_th_check_transitions as transitions

DATA = Path(__file__).resolve().parents[1] / "07_tables/data"


def rows(folder, name):
    with (folder / (name + ".csv")).open(newline="") as stream:
        return list(csv.DictReader(stream))


def paired_check():
    folder = DATA / "four_th_check_transitions"
    objects = rows(folder, "gt_objects")
    for row in objects:
        for key in ("gt_occupied_z", "touches_z_bound", "base_matched", "local_matched",
                    "base_positive_contacts", "local_positive_contacts", "base_iou50_candidates", "local_iou50_candidates"):
            row[key] = int(row[key])
        row["gt_volume_um3"] = float(row["gt_volume_um3"])
    fields = rows(folder, "field")
    identity = {"animal", "week", "case", "scene", "czi_sha256"}
    for row in fields:
        for key in row.keys() - identity:
            row[key] = int(row[key])
    animals, reasons, sizes = transitions.aggregate_objects(objects, fields)
    for name, records in (("animal", animals), ("reasons", reasons), ("gt_size", sizes)):
        transitions.emit(folder / (name + ".csv"), records)
    folder = DATA / "four_th_check_signal"
    records = rows(folder, "object")
    cases = {}
    for row in records:
        cases.setdefault(row["case"], {"case":row["case"], "animal":row["animal"]})
        row["week"] = int(row["week"])
        row["grid_pixels_with_saturated_native_input"] = int(row["grid_pixels_with_saturated_native_input"])
        for key in ("net_adu", "raw_adu", "volume_um3"):
            row[key] = float(row[key]) if row[key] else None
    fields, animals = signal.aggregate_objects(records, cases.values())
    for name, result in (("field", fields), ("animal", animals)):
        signal.write_csv(folder / (name + ".csv"), result)


def matched_profiles():
    folder = DATA / "four_neun_three_z_20261128"
    objects = rows(folder, "matched_field_objects")
    for row in objects:
        row["volume_um3"] = float(row["volume_um3"])
    audit = rows(folder, "source_fields")
    for row in audit:
        for key in ("n_anchor", "eligible_profiles", "eligible_exact_3z", "exact_3z_unassigned", "mixed_field"):
            row[key] = int(row[key])
    for name, result in links.aggregate(objects, audit).items():
        with (folder / (name + ".csv")).open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=result[0])
            writer.writeheader()
            writer.writerows(result)


if __name__ == "__main__":
    paired_check()
    matched_profiles()
