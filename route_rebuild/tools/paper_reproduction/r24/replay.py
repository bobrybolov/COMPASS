"""Reproduce the revision 24 derived results in a new directory."""
from pathlib import Path
import argparse
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
RC = HERE.parents[2] / "czi_route"
S19 = "8cf37a1624a27310bf0b2a9afe95c18fa940ae37ed6833168c2831f8dcee8355"


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def match(p, ref):
    if digest(p) != digest(ref):
        raise ValueError(f"Different content: {p.name}")


def run(script, **env):
    subprocess.run([sys.executable, "-B", str(script)], check=True,
                   cwd=script.parent, env=dict(os.environ, **env))


def replay_s19(src, work):
    # Recreate the historical import path without modifying an installed package.
    descriptor = src / "checks/S19.json"
    assert digest(descriptor) == S19
    card = json.loads(descriptor.read_bytes())
    original = src / card["driver"]
    assert digest(original) == card["driver_sha256"]
    assert digest(src / card["receipt"]) == card["receipt_sha256"]
    portable = HERE / "source/compare.py"
    lines = original.read_text().splitlines()
    other = portable.read_text().splitlines()
    assert len(lines) == len(other)
    assert [i for i, (a, b) in enumerate(zip(lines, other), 1) if a != b] == [14, 15]
    for f, h in card["inputs_under_07_tables_data_sha256"].items():
        assert digest(src / "07_tables/data" / f) == h
    pkg = work / "rc3/czi_route"
    pkg.mkdir(parents=True)
    for name in ("__init__.py", "analysis_contracts.py", "analysis_features.py", "core.py"):
        shutil.copyfile(RC / name, pkg / name)
    operator = HERE / "source/experiment_cluster_model.py"
    assert digest(operator) == card["operator_sha256"]
    shutil.copyfile(operator, pkg / operator.name)
    out = work / "article/revision_24"
    for folder in ("source", "checks", "data"):
        (out / folder).mkdir(parents=True)
    shutil.copyfile(portable, out / "source/compare.py")
    run(out / "source/compare.py", COMPASS_RC3=str(pkg.parent), COMPASS_RESULTS=str(src / "returned"))
    for name, h in card["outputs_under_data_sha256"].items():
        assert digest(out / "data" / name) == digest(src / "data" / name) == h
    audit = json.loads((out / card["receipt"]).read_bytes())
    assert audit["study"]["common_fields_with_C0_and_C1_at_3Z"] == 85
    return {"results": audit["sha256_results"], "study": audit["study"]}


def replay_s14(src, work):
    tools = work / "tools"
    tools.mkdir()
    for name in ("four_th_in_neun_compare_20261128.py", "four_th_neun_radial_compare.py"):
        shutil.copyfile(HERE / "source" / name, tools / name)
    radial = Path("07_tables/data/four_th_neun_radial")
    # Keep the deposited object measurements but require new summary files.
    for n in ("animal.csv", "coverage.csv", "strata.csv", "receipt_compare.json"):
        (work / radial / n).unlink()
    run(tools / "four_th_neun_radial_compare.py")
    for n in ("animal.csv", "coverage.csv", "strata.csv"):
        match(work / radial / n, src / radial / n)
    with (work / radial / "animal.csv").open() as f:
        rows = [r for r in csv.DictReader(f) if r["comparator"] == "zero" and
                r["scope"] in ("ge3", "ge3_rim2", "ge3_rim1_common_2", "ge3_unsaturated", "eq3", "ge3_median")]
    with (src / "data/S14.csv").open() as f:
        subset = list(csv.DictReader(f))
    assert len(subset) == len(rows) == 24
    assert [{k: r[k] for k in subset[0]} for r in rows] == subset
    return len(rows)


def figures(src, work):
    from PIL import Image
    out = {}
    for fig, tables in [("Fig1", ["panel_e.csv"]), ("Fig6", ["Fig6_ABC.csv", "Fig6_D.csv", "Fig6_E.csv"])]:
        base = src / "figures" / fig
        target = work / fig
        shutil.copytree(base / "data", target / "data")
        for f in tables:
            (target / "data" / f).unlink()
        shutil.copyfile(HERE / fig / "render.py", target / "render.py")
        run(target / "render.py")
        for f in tables:
            match(target / "data" / f, base / "data" / f)
        with Image.open(target / (fig + ".png")) as actual, Image.open(base / (fig + ".png")) as ref:
            equal = actual.size == ref.size and actual.convert("RGBA").tobytes() == ref.convert("RGBA").tobytes()
        out[fig] = {"tables_verified": tables, "pixels_equal": equal}
    return out


def main():
    if not __debug__:
        raise RuntimeError("Run Python without -O")
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("data", type=Path, help="Extracted COMPASS-R24 folder")
    cli.add_argument("--out", type=Path, required=True, help="A new, empty output location")
    cli.add_argument("--figures", action="store_true", help="Also render Figures 1 and 6")
    args = cli.parse_args()
    src, work = args.data.resolve(), args.out.resolve()
    if work.is_relative_to(src):
        cli.error("Choose an output path outside the data folder")
    if (src / "SHA256SUMS.txt").is_file():
        for line in (src / "SHA256SUMS.txt").read_text().splitlines():
            sha, path = line.split("  ", 1)
            assert (src / path).resolve().is_relative_to(src)
            assert digest(src / path) == sha, path
    work.mkdir(parents=True)
    shutil.copytree(src / "07_tables", work / "07_tables")
    result = {"S19": replay_s19(src, work), "S14_rows": replay_s14(src, work)}
    from verify import check
    result.update(check(src))
    if args.figures:
        result["figures"] = figures(src, work)
    (work / "verified.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
