"""Build manuscript tables and figures in an empty directory from a sealed Dataset."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
TABLE = ("four_th_in_neun_compare_20261128", "four_th_neun_radial_compare")
MAIN = ("plot_group_profiles", "plot_group_cells", "plot_four_three_z_20261128", "plot_group_associations",
        "four_th_in_neun_figure_20261128", "plot_group_th_transitions")
SUPPLEMENT = ("plot_results_animals", "plot_group_donor_density", "plot_group_neun_xy_ablation",
              "plot_group_profile_transfer", "plot_group_sampling_design", "plot_group_fluorescence",
              "plot_group_accuracy", "four_th_neun_radial_figure", "plot_results_summary")
DAPI = "four_dapi_three_z_20261128"


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(2**20), b""):
            digest.update(block)
    return digest.hexdigest()


def inside(root, name):
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        raise ValueError(f"Expected a relative file name: {name!r}")
    path = (root / name).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError(f"Path outside the directory: {name}")
    return path


def verify(root, entries):
    for name, digest in entries.items():
        path = inside(root, name)
        if not path.is_file() or sha(path) != digest:
            raise ValueError(f"Missing or changed file: {name}")


def replay(dataset, output, target):
    dataset = dataset.resolve(strict=True)
    output = output.resolve()
    if output.is_relative_to(dataset) or dataset.is_relative_to(output):
        raise ValueError("Choose a separate output tree")
    if output.exists() and any(output.iterdir()):
        raise ValueError("Choose an empty output directory")
    plan = json.loads((dataset / "tables-manifest.json").read_bytes())
    if plan["schema"] != "compass.paper-tables/1":
        raise ValueError("Unsupported Dataset")
    inputs, expected = plan["targets"][target]["inputs"], plan["targets"][target]["outputs"]
    if not expected:
        raise ValueError("No expected results registered")
    verify(dataset, inputs)
    output.mkdir(parents=True, exist_ok=True)
    tool_dir = output / "tools"
    shutil.copytree(HERE/"operators", tool_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in inputs:
        path = Path(name)
        if path.parts[:3] == ("article", "07_tables", "data"):
            destination = inside(output, str(Path(*path.parts[1:])))
            if str(destination.relative_to(output)) in expected:
                raise ValueError("An expected output was supplied as an input")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(inside(dataset, name), destination)
    for name in ("build", "06_figures/export"):
        (output/name).mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, COMPASS_PAPER_DATASET=str(dataset), PYTHONPATH=os.pathsep.join([str(tool_dir), str(tool_dir/"article_compute")]),
               MPLBACKEND="Agg", PYTHONOPTIMIZE="0", PYTHONDONTWRITEBYTECODE="1")
    names = [*TABLE, "four_th_neun_radial_example"]
    if target == "figure5":
        names.append("four_th_in_neun_figure_20261128")
    else:
        names.extend(("reduce_exported", "four_dominance_20261128", "four_measurement_synthesis_20261128", DAPI, *MAIN, *SUPPLEMENT))
    for name in names:
        subprocess.run([sys.executable, str(tool_dir/(name+".py"))], cwd=output, env=env, check=True)
    if target != "figure5":
        subprocess.run([sys.executable, "-c",
                        "from pathlib import Path; from shape_brightness_publish import plot,verified_tables; "
                        "p=Path.cwd(); plot(p,verified_tables(p))"], cwd=output, env=env, check=True)
    if "manuscript-layout.json" in inputs:
        subprocess.run([sys.executable, str(tool_dir/"render_layout.py"), target],
                       cwd=output, env=env, check=True)
    verify(output, expected)
    receipt = dict(schema="compass.paper-replay/1", target=target, manifest_sha256=sha(dataset/"tables-manifest.json"),
                   outputs=expected, operator_sha256={p.relative_to(tool_dir).as_posix():sha(p) for p in sorted(tool_dir.rglob("*.py"))})
    temp = output/".replay.partial"
    temp.write_text(json.dumps(receipt, sort_keys=True, indent=2)+"\n")
    temp.replace(output/"replay.json")
    print(f"Verified {len(expected)} outputs. Receipt: {output / 'replay.json'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--target", choices=("figure5","article"), default="article")
    args = parser.parse_args()
    replay(args.dataset, args.output, args.target)
