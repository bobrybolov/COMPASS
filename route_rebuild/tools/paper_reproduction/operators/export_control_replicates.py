"""Export equal-weight, per-mouse descriptive summaries from the local article tables."""
from study_inputs import study_value
import csv
import math
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "07_tables/data"
DESTINATION = DATA / "four_control_replicates_20261128.csv"
MICE = {1: study_value('export_control_replicates.l11c11'), 4: study_value('export_control_replicates.l11c24'), 6: study_value('export_control_replicates.l11c37'), 8: study_value('export_control_replicates.l11c52')}
MARKERS = ("TH", "NeuN", "DAPI")
DOMAINS = study_value('export_control_replicates.l13c10')
SHAPE = "four_measurement_synthesis_20261128/physical-shape.csv"
PROFILES = "four_dominance_20261128/animal_components.csv"
SPATIAL = "four_biology_20261128/spatial_associations.csv"
BRIGHTNESS = study_value('export_control_replicates.l17c13')


def read_table(relative_path):
    with (DATA / relative_path).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def four_mice(rows, **filters):
    """Require one matching row for each sampled brain, in the study's display order."""
    selected = {}
    for row in rows:
        if any(row[key] != value for key, value in filters.items()):
            continue
        week = int(row["week"])
        if week not in MICE or week in selected:
            raise ValueError(f"Unexpected or duplicate mouse {week}: {filters}")
        animal = row.get("animal", row.get("mouse"))
        if animal is not None and animal != MICE[week]:
            raise ValueError(f"Mouse ID and sampling time disagree: {animal}, {week}")
        selected[week] = row
    if selected.keys() != MICE.keys():
        raise ValueError(f"Missing mouse for {filters}: {set(MICE) - set(selected)}")
    return [selected[week] for week in MICE]


def result(key, marker, label, unit, operator, rule, source, values):
    if len(values) != len(MICE) or not all(map(math.isfinite, values)):
        raise ValueError(f"Incomplete endpoint {key}")
    return {
        "endpoint": key, "marker": marker, "measurement_ru": label,
        "unit": unit, "operator": operator, "rule_ru": rule,
        **dict(zip(MICE.values(), values)),
        "n_mice": len(values), "median": median(values), "min": min(values), "max": max(values),
        "source_table": str((DATA / source).relative_to(ROOT)),
    }


def ratio(rows, numerator, denominator, stored, multiplier=1):
    values = []
    for row in rows:
        value = multiplier * int(row[numerator]) / float(row[denominator])
        if not math.isclose(value, float(row[stored]), rel_tol=1e-10, abs_tol=1e-10):
            raise ValueError(f"Ratio disagrees with {stored}: {row}")
        values.append(value)
    return values


def cell_measurements():
    domains, shape = read_table(DOMAINS), read_table(SHAPE)
    for marker in MARKERS:
        rows = four_mice(domains, channel=marker, domain="GEOMETRIC", zone="whole",
                         min_z="3", qc="UNION_4", state="OBSERVED")
        density = ratio(rows, "N", "V_um3", "density_mm3", 1e9)
        yield result(f"density_{marker}", marker, study_value('export_control_replicates.l71c50'),
                     study_value('export_control_replicates.l72c21'), "LOCAL", study_value('export_control_replicates.l72c63'),
                     DOMAINS, density)
        for feature, label, unit in [
            ("volume_um3", study_value('export_control_replicates.l75c27'), study_value('export_control_replicates.l75c75')),
            ("sphericity", study_value('export_control_replicates.l76c27'), study_value('export_control_replicates.l76c87')),
        ]:
            rows = four_mice(shape, channel=marker, branch="LOCAL", zone="inner_complete",
                             qc="UNION_4", z="3", feature=feature)
            yield result(f"{feature}_{marker}", marker, label, unit, "LOCAL",
                         study_value('export_control_replicates.l81c25'),
                         SHAPE, [float(row["median"]) for row in rows])


def cluster_measurements():
    source = read_table(PROFILES)
    neu_components = []
    for marker, features, component, label in [
        ("NeuN", "MORPHOLOGY_PLUS_RELATIVE_PERCENTILE", "0", study_value('export_control_replicates.l89c61')),
        ("NeuN", "MORPHOLOGY_PLUS_RELATIVE_PERCENTILE", "1", study_value('export_control_replicates.l90c61')),
        ("NeuN", "MORPHOLOGY_PLUS_RELATIVE_PERCENTILE", "2", study_value('export_control_replicates.l91c61')),
        ("DAPI", "MORPHOLOGY", "2", study_value('export_control_replicates.l92c36')),
    ]:
        rows = four_mice(source, branch="BASE", marker=marker, features=features, component=component,
                         profile_status="OBSERVED")
        if marker == "NeuN":
            neu_components.append(rows)
        values = ratio(rows, "N", "eligible", "percent_eligible", 100)
        yield result(f"profile_{marker}_C{component}", marker, label, study_value('export_control_replicates.l99c70'), "BASE/W/G0",
                     study_value('export_control_replicates.l100c21'),
                     PROFILES, values)

    assigned_shares = []
    for records in zip(*neu_components):
        row = records[0]
        if (len({r["eligible"] for r in records}) != 1 or len({r["assigned"] for r in records}) != 1
                or sum(int(r["N"]) for r in records) != int(row["assigned"])):
            raise ValueError(f"Inconsistent NeuN assignments for {row['mouse']}")
        assigned_shares.append(100 * int(row["assigned"]) / int(row["eligible"]))
    yield result("profile_NeuN_assigned", "NeuN", study_value('export_control_replicates.l110c50'),
                 study_value('export_control_replicates.l111c17'), "BASE/W/G0",
                 study_value('export_control_replicates.l112c17'),
                 PROFILES, assigned_shares)


def spatial_measurements():
    source = read_table(SPATIAL)
    base = dict(branch="LOCAL", zone="inner")
    paired = []
    for stage, key, label in [
        ("all_anchors_all_partners", "before", study_value('export_control_replicates.l121c47')),
        ("strict_anchors_all_partners", "after", study_value('export_control_replicates.l122c49')),
    ]:
        rows = four_mice(source, **base, stage=stage, measure="TH_to_NeuN", state="qualified")
        percentages = [100 * v for v in ratio(rows, "n", "n_anchor", "fraction")]
        paired.append(percentages)
        yield result(f"TH_to_NeuN_{key}", "TH", study_value('export_control_replicates.l127c48') + label,
                     study_value('export_control_replicates.l128c21'), "LOCAL", study_value('export_control_replicates.l128c60'),
                     SPATIAL, percentages)
    yield result("TH_to_NeuN_paired_change", "TH", study_value('export_control_replicates.l130c51'), study_value('export_control_replicates.l130c131'), "LOCAL",
                 study_value('export_control_replicates.l131c17'),
                 SPATIAL, [after-before for before, after in zip(*paired)])
    for marker, measure, state, label in [
        ("DAPI", "DAPI_to_NeuN", "qualified", study_value('export_control_replicates.l134c46')),
        ("NeuN", "NeuN_TH_and_one_DAPI", "yes", study_value('export_control_replicates.l135c48')),
        ("DAPI", "DAPI_both", "qualified_both", study_value('export_control_replicates.l136c48')),
        ("DAPI", "DAPI_to_TH", "zero", study_value('export_control_replicates.l137c39')),
        ("DAPI", "DAPI_both", "zero_both", study_value('export_control_replicates.l138c43')),
    ]:
        rows = four_mice(source, **base, stage="strict_anchors_all_partners", measure=measure, state=state)
        rule = study_value('export_control_replicates.l141c15')
        fractions = [100 * v for v in ratio(rows, "n", "n_anchor", "fraction")]
        yield result(f"{measure}_{state}_pct", marker, label, study_value('export_control_replicates.l143c62'), "LOCAL",
                     rule, SPATIAL, fractions)
        densities = ratio(rows, "n", "volume_mm3", "density_mm3")
        yield result(f"{measure}_{state}_density", marker, label, study_value('export_control_replicates.l146c66'), "LOCAL",
                     rule + study_value('export_control_replicates.l147c28'), SPATIAL, densities)


def brightness_measurements():
    source = read_table(BRIGHTNESS)
    for feature, label in [
        ("volume_um3", study_value('export_control_replicates.l153c23')),
        ("axis_ratio_L1_L2", study_value('export_control_replicates.l154c29')),
    ]:
        rows = four_mice(source, marker="DAPI", zone="whole", feature=feature)
        yield result(f"DAPI_brightness_{feature}", "DAPI", label, study_value('export_control_replicates.l157c66'), "LOCAL",
                     study_value('export_control_replicates.l158c21'),
                     BRIGHTNESS, [100 * float(row["concordance"]) for row in rows])


def main():
    results = [*cell_measurements(), *cluster_measurements(), *spatial_measurements(), *brightness_measurements()]
    if len({row["endpoint"] for row in results}) != len(results):
        raise ValueError("Duplicate cohort endpoint")
    with NamedTemporaryFile(mode="w", newline="", encoding="utf-8", dir=DESTINATION.parent,
                            delete=False) as output:
        writer = csv.DictWriter(output, fieldnames=list(results[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(results)
    Path(output.name).replace(DESTINATION)


if __name__ == "__main__":
    main()
