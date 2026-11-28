"""Build the four-control figure table from the saved, per-animal measurements."""
from study_inputs import study_value
import csv
import gzip
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile

if __package__:
    from .export_control_replicates import DATA, DOMAINS, MARKERS, MICE, PROFILES, ROOT, SHAPE, SPATIAL, four_mice, read_table, result
else:
    from export_control_replicates import DATA, DOMAINS, MARKERS, MICE, PROFILES, ROOT, SHAPE, SPATIAL, four_mice, read_table, result

OUT = DATA / "four_mouse_measurements_for_figures.csv"
COHORT = "four_control_replicates_20261128.csv"
DONORS = "four_donor_density_20261128/animal.csv"
NEUN_XY = "four_neun_xy_sections/animal.csv"
DAPI_Z = "four_dapi_three_z_20261128/animal.csv"
RAW_TH = "four_th_in_neun_20261128/animal.csv"
RADIAL = "four_th_neun_radial/animal.csv"
LOCAL = "LOCAL, W, G0"
BASE = "BASE, W, G0"
QC = study_value('build_four_measurements_for_figures.l26c5')
MORPH = study_value('build_four_measurements_for_figures.l27c8')
PROFILE = study_value('build_four_measurements_for_figures.l28c10')
SPATIAL_RULE = study_value('build_four_measurements_for_figures.l29c15')
PAIR_RULE = study_value('build_four_measurements_for_figures.l30c12')
MOUSE_COLUMNS = list(MICE.values())


def check(value, expected):
    if not math.isclose(float(value), float(expected), rel_tol=1e-9, abs_tol=1e-10):
        raise ValueError(f"Published values disagree: {value!r}, {expected!r}")


def numbers(rows, key, scale=1.0):
    return [float(r[key]) * scale for r in rows]


def integers(rows, key):
    return [int(r[key]) for r in rows]


def add(output, section, key, marker, title, unit, model, rule, source, values,
        *, counts=None, denominators=None, denominator_unit="", multiplier=None):
    row = result(key, marker, title, unit, model, rule, source, values)
    if key in output or not Path(ROOT / row["source_table"]).is_file():
        raise ValueError(f"Duplicate endpoint or absent source: {key}")
    row["section"] = section
    row["denominator_unit"] = denominator_unit
    row["ratio_multiplier"] = "" if multiplier is None else multiplier
    for index, mouse in enumerate(MOUSE_COLUMNS):
        row["numerator_" + mouse] = "" if counts is None else counts[index]
        row["denominator_" + mouse] = "" if denominators is None else denominators[index]
        if multiplier is not None:
            if denominators[index] <= 0 or counts[index] < 0:
                raise ValueError(f"Invalid denominator or count: {key}, {mouse}")
            check(values[index], multiplier * counts[index] / denominators[index])
    output[key] = row


def domain_measurements(output):
    domain_rows = read_table(DOMAINS)
    donor_rows = read_table(DONORS)
    directory = DATA / Path(DOMAINS).parent
    receipt = json.loads((directory / "receipt.json").read_text())
    if receipt["fields"] != study_value('build_four_measurements_for_figures.l70c28') or receipt["model_branch"] != "LOCAL":
        raise ValueError("Different cohort or model")
    for name in ("animal-domains.csv", "field-domains.csv.gz"):
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != receipt["files"][name]:
            raise ValueError(f"Unexpected source checksum: {name}")

    fields = defaultdict(dict)
    with gzip.open(directory / "field-domains.csv.gz", "rt", newline="") as stream:
        for r in csv.DictReader(stream):
            if (r["zone"], r["min_z"], r["qc"]) != ("whole", "3", "UNION_4") or r["domain"] == "TISSUE":
                continue
            key = r["animal"], r["channel"], r["domain"], r["donor"], r["donor_qc"]
            sample = fields[key]
            n, v = int(r["N"]), float(r["V_um3"])
            if r["scene"] in sample or v < 0 or n < 0 or (v == 0 and n) or r["state"] not in ("OBSERVED", "VALID_EMPTY_DOMAIN"):
                raise ValueError(f"Invalid field in {key}")
            sample[r["scene"]] = (n, v, r["czi"])

    for marker in MARKERS:
        domains = [("GEOMETRIC", "", "ALL_IDS", study_value('build_four_measurements_for_figures.l89c48'))]
        if marker in ("TH", "NeuN"):
            donor = {"TH": "NeuN", "NeuN": "DAPI"}[marker]
            domains += [("DONOR_FRAME", donor, "ALL_IDS", (study_value('build_four_measurements_for_figures.l92c58part0') + f'{donor}')),
                        ("DONOR_MASK", donor, "UNION_4", (study_value('build_four_measurements_for_figures.l93c57part0') + f'{donor}')),
                        ("DONOR_MASK", donor, "ALL_IDS", (study_value('build_four_measurements_for_figures.l94c57part0') + f'{donor}'))]
        for domain, donor, donor_qc, label in domains:
            rows = four_mice(domain_rows, channel=marker, zone="whole", qc="UNION_4", min_z="3",
                             domain=domain, donor=donor, donor_qc=donor_qc, state="OBSERVED")
            n, v = integers(rows, "N"), numbers(rows, "V_um3", 1e-9)
            d = numbers(rows, "density_mm3")
            coverage, files = [], []
            for i, r in enumerate(rows):
                per_field = fields[r["animal"], marker, domain, donor, donor_qc]
                check(len(per_field), r["fields_expected"])
                check(len(per_field), r["fields_observed"])
                check(n[i], sum(a for a, _, _ in per_field.values()))
                check(v[i], math.fsum(b for _, b, _ in per_field.values()) * 1e-9)
                coverage.append(len(per_field))
                files.append(len({c for _, _, c in per_field.values()}))
            if sum(coverage) != study_value('build_four_measurements_for_figures.l109c32') or sum(files) != study_value('build_four_measurements_for_figures.l109c53'):
                raise ValueError("Incomplete sampling frame")
            if marker != "DAPI":
                cross = four_mice(donor_rows, branch="LOCAL", target=marker, domain=domain, donor=donor,
                                  donor_qc=donor_qc, target_qc="UNION_4", min_z="3", zone="whole")
                for row, num, vol, dens in zip(cross, n, v, d):
                    check(row["target_N"], num)
                    check(row["domain_mm3"], vol)
                    check(row["density_per_mm3"], dens)
            group = study_value('build_four_measurements_for_figures.l118c20') if not donor else study_value('build_four_measurements_for_figures.l118c78')
            suffix = marker if not donor else f"{marker}_{donor}_{domain.lower()}_{donor_qc.lower()}"
            rule = QC + (study_value('build_four_measurements_for_figures.l120c24part0') + f'{label}' + study_value('build_four_measurements_for_figures.l120c24part2'))
            if not donor and marker == "TH":
                add(output, group, "fields", study_value('build_four_measurements_for_figures.l122c45'), study_value('build_four_measurements_for_figures.l122c55'), study_value('build_four_measurements_for_figures.l122c94'), LOCAL, study_value('build_four_measurements_for_figures.l122c115'), DOMAINS, coverage)
                add(output, group, "czi", study_value('build_four_measurements_for_figures.l123c42'), study_value('build_four_measurements_for_figures.l123c52'), "CZI", LOCAL, study_value('build_four_measurements_for_figures.l123c101'),
                    str(Path(DOMAINS).parent / "field-domains.csv.gz"), files)
                add(output, group, "volume_9z_mm3", study_value('build_four_measurements_for_figures.l125c52'), study_value('build_four_measurements_for_figures.l125c62'), study_value('build_four_measurements_for_figures.l125c183'), LOCAL,
                    study_value('build_four_measurements_for_figures.l126c20'), DOMAINS, v)
            if not donor:
                for vol, mouse in zip(v, MOUSE_COLUMNS):
                    check(vol, output["volume_9z_mm3"][mouse])
            else:
                add(output, group, "domain_mm3_" + suffix, marker, study_value('build_four_measurements_for_figures.l131c67') + label, study_value('build_four_measurements_for_figures.l131c124'), LOCAL, rule, DOMAINS, v)
            add(output, group, "count_" + suffix, marker, study_value('build_four_measurements_for_figures.l132c58') + label, study_value('build_four_measurements_for_figures.l132c123'), LOCAL, rule, DOMAINS, n)
            add(output, group, "density_" + suffix, marker, study_value('build_four_measurements_for_figures.l133c60') + label, study_value('build_four_measurements_for_figures.l133c114'), LOCAL, rule, DOMAINS, d,
                counts=n, denominators=v, denominator_unit=study_value('build_four_measurements_for_figures.l134c59'), multiplier=1)


def physical_and_profiles(output):
    shape = read_table(SHAPE)
    for marker in MARKERS:
        for feature, label, unit in (("volume_um3", study_value('build_four_measurements_for_figures.l140c52'), study_value('build_four_measurements_for_figures.l140c66')), ("sphericity", study_value('build_four_measurements_for_figures.l140c94'), study_value('build_four_measurements_for_figures.l140c120')),
                                     ("axis_ratio_L1_L2", study_value('build_four_measurements_for_figures.l141c58'), study_value('build_four_measurements_for_figures.l141c110'))):
            rows = four_mice(shape, channel=marker, branch="LOCAL", zone="inner_complete", qc="UNION_4", z="3", feature=feature)
            if any(not float(r["q25"]) <= float(r["median"]) <= float(r["q75"]) or int(r["N"]) == 0 for r in rows):
                raise ValueError(f"Invalid morphology distribution: {marker}, {feature}")
            add(output, study_value('build_four_measurements_for_figures.l145c24'), feature + "_" + marker, marker, label + study_value('build_four_measurements_for_figures.l145c99'), unit, LOCAL, MORPH, SHAPE, numbers(rows, "median"))

    source = read_table(PROFILES)
    for marker, features, total in [("NeuN", "MORPHOLOGY_PLUS_RELATIVE_PERCENTILE", 3), ("DAPI", "MORPHOLOGY", 3), ("TH", "MORPHOLOGY", 1)]:
        rule = PROFILE + (study_value('build_four_measurements_for_figures.l149c26') if marker == "NeuN" else study_value('build_four_measurements_for_figures.l149c144'))
        component_counts = []
        for c in range(total):
            rows = four_mice(source, branch="BASE", marker=marker, features=features, component=str(c), profile_status="OBSERVED")
            n, eligible = integers(rows, "N"), integers(rows, "eligible")
            if any(int(r["fitted_components"]) != total for r in rows):
                raise ValueError("Unexpected fitted model")
            if c and (eligible != target_eligible or integers(rows, "assigned") != assigned):
                raise ValueError("Inconsistent profile denominators")
            target_eligible, assigned = eligible, integers(rows, "assigned")
            component_counts.append(n)
            add(output, study_value('build_four_measurements_for_figures.l160c24'), f"profile_{marker}_C{c}", marker, (study_value('build_four_measurements_for_figures.l160c87part0') + f'{c}'), study_value('build_four_measurements_for_figures.l160c111'), BASE,
                rule, PROFILES, numbers(rows, "percent_eligible"), counts=n, denominators=eligible, denominator_unit=study_value('build_four_measurements_for_figures.l161c117'), multiplier=100)
        if list(map(sum, zip(*component_counts))) != assigned:
            raise ValueError("Inconsistent profile assignments")
        for kind, label, n in [("assigned", study_value('build_four_measurements_for_figures.l164c44'), assigned), ("unassigned", study_value('build_four_measurements_for_figures.l164c105'), [e-a for a,e in zip(assigned,target_eligible)])]:
            add(output, study_value('build_four_measurements_for_figures.l165c24'), f"profile_{marker}_{kind}", marker, label, study_value('build_four_measurements_for_figures.l165c96'), BASE, rule, PROFILES,
                [100*a/e for a,e in zip(n,target_eligible)], counts=n, denominators=target_eligible, denominator_unit=study_value('build_four_measurements_for_figures.l166c118'), multiplier=100)
    xy = read_table(NEUN_XY)
    for c in range(3):
        rows = four_mice(xy, component=str(c))
        add(output, study_value('build_four_measurements_for_figures.l170c20'), f"neun_max_xy_C{c}", "NeuN", (study_value('build_four_measurements_for_figures.l170c83part0') + f'{c}' + study_value('build_four_measurements_for_figures.l170c83part2')), study_value('build_four_measurements_for_figures.l170c168'), BASE,
            study_value('build_four_measurements_for_figures.l171c12'),
            NEUN_XY, numbers(rows, "median_max_xy_area_um2"))


def links_and_brightness(output):
    source = read_table(SPATIAL)
    for marker, measure, state, label in [
            ("TH", "TH_to_NeuN", "qualified", study_value('build_four_measurements_for_figures.l178c46')),
            ("NeuN", "NeuN_to_TH", "qualified", study_value('build_four_measurements_for_figures.l179c48')),
            ("DAPI", "DAPI_to_NeuN", "qualified", study_value('build_four_measurements_for_figures.l180c50')),
            ("NeuN", "NeuN_number_of_DAPI", "1", study_value('build_four_measurements_for_figures.l181c49')),
            ("NeuN", "NeuN_TH_and_one_DAPI", "yes", study_value('build_four_measurements_for_figures.l182c52')),
            ("DAPI", "DAPI_both", "qualified_both", study_value('build_four_measurements_for_figures.l183c52')),
            ("DAPI", "DAPI_to_TH", "zero", study_value('build_four_measurements_for_figures.l184c43')),
            ("DAPI", "DAPI_both", "zero_both", study_value('build_four_measurements_for_figures.l185c47'))]:
        rows = four_mice(source, branch="LOCAL", zone="inner", stage="strict_anchors_all_partners",
                         anchor=marker, measure=measure, state=state)
        n = integers(rows, "n")
        add(output, study_value('build_four_measurements_for_figures.l189c20'), "TH_to_NeuN_after" if measure == "TH_to_NeuN" else f"{measure}_{state}_pct", marker, label,
            study_value('build_four_measurements_for_figures.l190c12'), LOCAL, SPATIAL_RULE + study_value('build_four_measurements_for_figures.l190c71'),
            SPATIAL, numbers(rows, "fraction", 100), counts=n, denominators=integers(rows, "n_anchor"), denominator_unit=study_value('build_four_measurements_for_figures.l191c121'), multiplier=100)
        add(output, study_value('build_four_measurements_for_figures.l192c20'), f"{measure}_{state}_density", marker, label, study_value('build_four_measurements_for_figures.l192c118'), LOCAL,
            SPATIAL_RULE + study_value('build_four_measurements_for_figures.l193c27'), SPATIAL, numbers(rows, "density_mm3"),
            counts=n, denominators=numbers(rows, "volume_mm3"), denominator_unit=study_value('build_four_measurements_for_figures.l194c81'), multiplier=1)

    direct = read_table(DAPI_Z)
    for feature, label in [("volume_um3", study_value('build_four_measurements_for_figures.l197c42')), ("axis_ratio_L1_L2", study_value('build_four_measurements_for_figures.l197c116'))]:
        rows = four_mice(direct, scope="eq3_matched", feature=feature)
        add(output, study_value('build_four_measurements_for_figures.l199c20'), "eq3_DAPI_" + feature, "DAPI", label + study_value('build_four_measurements_for_figures.l199c96'), study_value('build_four_measurements_for_figures.l199c111'), LOCAL,
            study_value('build_four_measurements_for_figures.l200c12'),
            DAPI_Z, numbers(rows, "concordance", 100))
    for path, endpoints in [(RAW_TH, [("p_net", study_value('build_four_measurements_for_figures.l202c48'))]),
                            (RADIAL, [("p_core_qualified_gt_reference", study_value('build_four_measurements_for_figures.l203c72')), ("p_rim_qualified_gt_reference", study_value('build_four_measurements_for_figures.l203c125'))])]:
        rows = four_mice(read_table(path), scope="ge3", comparator="zero")
        for key, label in endpoints:
            add(output, study_value('build_four_measurements_for_figures.l206c24'), "th_in_neun_" + key, "NeuN/TH",
                label + study_value('build_four_measurements_for_figures.l207c24'), study_value('build_four_measurements_for_figures.l207c122'), LOCAL,
                PAIR_RULE + (study_value('build_four_measurements_for_figures.l208c29') if path == RADIAL else ""), path, numbers(rows, key, 100))


def verify(output):
    previous = read_table(COHORT)
    for old in previous:
        key = old["endpoint"]
        if key not in output:
            continue
        for col in [*MOUSE_COLUMNS, "median", "min", "max"]:
            check(output[key][col], old[col])
    for row in output.values():
        vals = [row[k] for k in MOUSE_COLUMNS]
        if row["n_mice"] != study_value('build_four_measurements_for_figures.l221c28') or not row["rule_ru"] or not row["unit"] or not all(math.isfinite(x) and x >= 0 for x in vals):
            raise ValueError(f"Invalid output row: {row['endpoint']}")
        for expected, stored in [(median(vals), row["median"]), (min(vals), row["min"]), (max(vals), row["max"])]:
            check(stored, expected)
        if row["unit"].startswith("%") and any(v > study_value('build_four_measurements_for_figures.l225c51') for v in vals):
            raise ValueError(f"Invalid percentage: {row['endpoint']}")


def main():
    output = {}
    domain_measurements(output)
    physical_and_profiles(output)
    links_and_brightness(output)
    verify(output)
    cols = ["endpoint", "section", "marker", "measurement_ru", "unit", "operator", "rule_ru",
            *MOUSE_COLUMNS, "n_mice", "median", "min", "max", "source_table", "denominator_unit", "ratio_multiplier"]
    cols += ["numerator_" + k for k in MOUSE_COLUMNS] + ["denominator_" + k for k in MOUSE_COLUMNS]
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=OUT.parent, delete=False) as stream:
        writer = csv.DictWriter(stream, fieldnames=cols, lineterminator="\n")
        writer.writeheader()
        writer.writerows(output.values())
    Path(stream.name).replace(OUT)
    print((f'{OUT.name}' + ': ' + f'{len(output)}' + study_value('build_four_measurements_for_figures.l243c10part3')))


if __name__ == "__main__":
    main()
