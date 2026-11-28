"""Assemble field-level additive endpoints for sampling comparisons across CZI."""
from study_inputs import study_value
import argparse
import csv
import gzip
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "07_tables/data"
DEFAULT_ARCHIVE = Path(study_value('four_sampling_inputs.l13c23'))
CHANNELS = {"488_soma": "TH", "647_soma": "NeuN", "DAPI_nucleus": "DAPI"}
PROFILE = {"647_soma": "MORPHOLOGY_PLUS_RELATIVE_PERCENTILE", "DAPI_nucleus": "MORPHOLOGY"}
PROFILE_KEYS = ("eligible", "C0", "C1", "C2", "unassigned")
RULES = ("GEOMETRY_FRAGMENTED", "LOW_AXIAL_SUPPORT", "LOW_CONTRAST", "LOW_MARGIN")
FIELD_COLUMNS = ["week", "animal", "field", "czi", "mode_joint"] + [
    f"{v}_{ch}" if v != "vol" else f"vol_{ch}_um3"
    for v in ("mode", "n", "vol") for ch in CHANNELS.values()
] + [f"{ch}_{v}" for ch in ("NeuN", "DAPI") for v in PROFILE_KEYS]


def require(state, text):
    if not state:
        raise ValueError(text)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rows(path):
    reader = gzip.open if path.suffix == ".gz" else open
    with reader(path, "rt", newline="") as f:
        yield from csv.DictReader(f)


def record(path):
    return json.loads(path.read_bytes())


def checked_inputs(directory, key, names):
    receipt = record(directory / "receipt.json")
    for name in names:
        require(sha(directory/name) == receipt[key][name], f"Changed input {directory/name}")
    return receipt


def write_csv(path, columns, rr):
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, columns, lineterminator="\n")
        w.writeheader()
        w.writerows(rr)


def read_modes(archive, directory):
    checked_inputs(directory, "artifacts", ["modes.csv", "source-files.csv"])
    fields = {}
    sources = {}
    sstates = Counter()
    for r in rows(directory/"modes.csv"):
        key = (r["animal"], r["scene"])
        field = fields.setdefault(key, dict(week=int(r["week"]), animal=key[0], field=key[1], czi=r["czi"]))
        mode = "mode_" + r["channel"]
        require(field["czi"] == r["czi"] and mode not in field and len(r["mode"]) == study_value('four_sampling_inputs.l66c85'), f"Mode collision {key}")
        field[mode] = r["mode"]
        sstates[bool(r["section"])] += 1
    compared = set()
    for r in rows(directory/"source-files.csv"):
        p = archive/"window-evidence"/r["animal"]/(r["czi"]+".json")
        bound = p.with_name(r["czi"] + ".receipt.json")
        require(sha(p) == record(bound)["sha256"] == r["sha256"], f"Changed mode evidence {p}")
        source = record(p)
        require((source["animal"], source["source"], source["name"]) == (r["animal"], r["czi"], r["name"]), str(p))
        selected = [s for s in source["rows"] if s["status"] == "OBSERVED"]
        require(len(selected) == int(r["scenes"]), f"Scene count {p}")
        for s in selected:
            key = (r["animal"], s["scene"])
            require(key not in compared and r["czi"] == fields[key]["czi"], str(key))
            for target, ch in CHANNELS.items():
                require(s["photometry"][target]["mode"] == fields[key]["mode_" + ch], str(key))
            compared.add(key)
        sources[r["czi"]] = r["name"]
    require(set(fields) == compared and len(sources) == study_value('four_sampling_inputs.l85c56'), "Incomplete source coverage")
    for d in fields.values():
        modes = [d["mode_" + c] for c in CHANNELS.values()]
        d["mode_joint"] = hashlib.sha256(json.dumps(modes, separators=(",", ":")).encode()).hexdigest()
        d.update({f"{name}_{c}": 0 for name in ("NeuN", "DAPI") for c in PROFILE_KEYS})
    return fields, sources, sstates


def density_selection(r):
    return (r["domain"], r["zone"], r["qc"], r["min_z"], r["donor_qc"]) == (
        "GEOMETRIC", "whole", "UNION_4", "3", "ALL_IDS")


def densities(fields, archive, directory):
    checked_inputs(directory, "files", ["field-domains.csv.gz", "field-sha256.csv", "animal-domains.csv"])
    for r in rows(directory/"field-domains.csv.gz"):
        if density_selection(r):
            d = fields[r["animal"], r["scene"]]
            n, v = "n_"+r["channel"], "vol_"+r["channel"]+"_um3"
            require(n not in d and d["czi"] == r["czi"] and r["state"] == "OBSERVED", str(r))
            d[n], d[v] = int(r["N"]), float(r["V_um3"])
            require(d[n] >= 0 and d[v] > 0, str(r))
    visited = set()
    for item in rows(directory/"field-sha256.csv"):
        key = item["animal"], item["scene"]
        d = fields[key]
        files = [base/key[0]/(key[1]+".json.gz") for base in (archive/"biology", archive/"extra-biology/LOCAL")]
        found = [p for p in files if p.is_file()]
        require(len(found) == 1 and sha(found[0]) == item["sha256"] and key not in visited, str(key))
        with gzip.open(found[0], "rt") as f:
            local = json.load(f)
        require((local["source_sha256"], local["scene"], local["animal"]) == (d["czi"],key[1],key[0]), str(key))
        grid = local["grid"]
        require(len(grid["core_source_z"]) == study_value('four_sampling_inputs.l118c46') and grid["spacing_zyx_um"][0] == 2.5, str(key))
        for t, c in CHANNELS.items():
            raw = local["channels"][t]
            n = 0
            for obj in raw["objects"]:
                if obj["core"]:
                    rules = dict(obj["rules"])
                    rules["LOW_AXIAL_SUPPORT"] = ("TRUE" if len(obj["z"]) < 3 else "FALSE") if obj["z"] else "UNKNOWN"
                    n += not any(rules[r] == "TRUE" for r in RULES)
            require(n == d["n_"+c] and raw["volumes"]["whole"]["volume_um3"] == d["vol_"+c+"_um3"], f"Local density mismatch {key} {c}")
        visited.add(key)
    require(visited == set(fields), "Missing LOCAL fields")
    for r in rows(directory/"animal-domains.csv"):
        if density_selection(r):
            c, a = r["channel"], r["animal"]
            selected = [d for d in fields.values() if d["animal"] == a]
            n = sum(d["n_"+c] for d in selected)
            volume = math.fsum(d["vol_"+c+"_um3"] for d in selected)
            require(n == int(r["N"]) and math.isclose(volume,float(r["V_um3"]),rel_tol=1e-12)
                    and math.isclose(n*1e9/volume,float(r["density_mm3"]),rel_tol=1e-12), f"Mouse density {a} {c}")


def profiles(fields, directory):
    checked_inputs(directory, "artifacts", ["assignments.csv.gz", "components.csv", "coverage.csv"])
    seen = set()
    for r in rows(directory/"assignments.csv.gz"):
        t = r["target"]
        if PROFILE.get(t) != r["space"]:
            continue
        ch = CHANNELS[t]
        d = fields[r["animal"], r["field"]]
        require((r["czi"],r["mode"]) == (d["czi"],d["mode_"+ch]) and r["key"] not in seen, f"Duplicate or mismatched {r['key']}")
        seen.add(r["key"])
        if r["inner"] == r["strict"] == r["eligible"] == "True":
            require(r["complete"] == "True", "Censored profile")
            k = r["component"]
            require(k in ("0","1","2",""), "Unexpected frozen component")
            d[ch+"_eligible"] += 1
            d[ch+("_C"+k if k else "_unassigned")] += 1
    totals = defaultdict(Counter)
    for d in fields.values():
        for ch in ("DAPI","NeuN"):
            require(sum(d[ch+"_"+p] for p in PROFILE_KEYS[1:]) == d[ch+"_eligible"], str(d["field"]))
            totals[d["animal"],ch].update({p:d[ch+"_"+p] for p in PROFILE_KEYS})
    for filename in ("coverage.csv", "components.csv"):
        checked = 0
        for r in rows(directory/filename):
            t = r["target"]
            if PROFILE.get(t) == r["space"] and r["zone"] == "inner" and r["qc"] == "UNION_4":
                v = totals[r["animal"],CHANNELS[t]]
                require(v["eligible"] == int(r["eligible"]) and v["eligible"]-v["unassigned"] == int(r["assigned"]), f"Profile denominator {r}")
                if filename == "components.csv":
                    require(v["C"+r["component"]] == int(r["N"]), f"Profile numerator {r}")
                checked += 1
        require(checked == (study_value('four_sampling_inputs.l172c28') if filename=="coverage.csv" else study_value('four_sampling_inputs.l172c63')), filename)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path, default=DEFAULT_ARCHIVE)
    args = parser.parse_args()
    modes, local, base = [DATA/s for s in ("four_window_photometry",study_value('four_sampling_inputs.l179c68'),study_value('four_sampling_inputs.l179c93'))]
    fields, sources, sstates = read_modes(args.archive, modes)
    densities(fields, args.archive, local)
    profiles(fields, base)
    output = DATA/"four_sampling_inputs"
    output.mkdir(exist_ok=True)
    rr = sorted(fields.values(), key=lambda d:(d["week"],d["czi"],d["field"]))
    require([sum(d["week"]==w for d in rr) for w in (1,study_value('four_sampling_inputs.l186c55'),study_value('four_sampling_inputs.l186c57'),study_value('four_sampling_inputs.l186c59'))] == [study_value('four_sampling_inputs.l186c67'),study_value('four_sampling_inputs.l186c71'),study_value('four_sampling_inputs.l186c75'),study_value('four_sampling_inputs.l186c79')], "Unexpected cohort")
    write_csv(output/"fields.csv",FIELD_COLUMNS,rr)
    strata = defaultdict(Counter)
    by_czi = defaultdict(set)
    for d in rr:
        strata[d["week"],d["mode_joint"]][d["czi"]] += 1
        by_czi[d["week"],d["czi"]].add(d["mode_joint"])
    require(all(len(v) == 1 for v in by_czi.values()), "Mixed-mode CZI")
    sources_meta = {p.name:sha(p/"receipt.json") for p in (modes, local, base)}
    receipt = dict(article_version="0.54.5rc3", fields=len(rr), czi=len(sources), code_sha256=sha(Path(__file__)),
                   source_receipts=sources_meta,archive=str(args.archive),
                   mode_joint="SHA256 of JSON array [mode_TH,mode_NeuN,mode_DAPI], UTF-8, compact separators; only recorded settings",
                   section_uid_channel_records=sum(n for state,n in sstates.items() if state), sources_by_czi=sources,
                   density="LOCAL, whole 9 acquired planes, strict UNION_4, minimum 3 planes; sum(n)*1e9/sum(geometric observed volume in um3). Unknown QC is not a confirmed exclusion.",
                   profiles="BASE/W/G0: strict, complete eligible inner P10. Frozen NeuN morphology+relative rank; DAPI morphology. Denominator includes unassigned.",
                   checks=study_value('four_sampling_inputs.l201c26'),
                   joint_mode_czi_field_counts=[dict(week=w,mode_joint=m,czi_fields=dict(sorted(c.items()))) for (w,m),c in sorted(strata.items())],
                   output_sha256={"fields.csv":sha(output/"fields.csv")})
    (output/"receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2)+"\n")


if __name__ == "__main__":
    main()
