"""Rebuild the revised manuscript's statistical and spatial additions from signed inputs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


HERE = Path(__file__).resolve().parent


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(2**20), b""):
            digest.update(block)
    return digest.hexdigest()


def child(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError(f"Invalid archive member {name}")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True, help="Extracted base Dataset")
    parser.add_argument("--edition", type=Path, required=True, help="Extracted manuscript update")
    parser.add_argument("--output", type=Path, required=True, help="New empty output directory")
    args = parser.parse_args()
    base, edition = (path.resolve(strict=True) for path in (args.dataset, args.edition))
    work = args.output.resolve()
    if any(work.is_relative_to(path) or path.is_relative_to(work) for path in (base, edition)):
        raise ValueError("Keep the replay directory separate from both input packages")
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        raise ValueError("Use a new empty output directory to preserve previous evidence")
    layout = json.loads((edition / "panel-inputs.json").read_bytes())
    roots = {"base": base, "overlay": edition}
    for name, spec in layout["inputs"].items():
        source = child(roots[spec["storage"]], spec["member"])
        if source.stat().st_size != spec["bytes"] or sha256(source) != spec["sha256"]:
            raise ValueError(f"Changed input {name}")
        dest = child(work, name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
    stage = work / "tools"
    stage.mkdir()
    for folder in (HERE / "operators", HERE / "current_operators"):
        for module in folder.glob("*.py"):
            shutil.copyfile(module, stage / module.name)
    (work / "figures").mkdir()
    env = dict(os.environ, COMPASS_PAPER_DATASET=str(base), COMPASS_PAPER_EDITION=str(edition),
               MPLBACKEND="Agg", PYTHONHASHSEED="0", PYTHONDONTWRITEBYTECODE="1")
    for script in ("results_significance_audit", "four_nearest_neighbors", "results_dapi_conditional",
                   "four_nearest_thinning", "render_edition"):
        print(f"Running {script}", flush=True)
        subprocess.run([sys.executable, str(stage / (script + ".py"))], env=env, cwd=work, check=True)
    reference = json.loads((edition / "expected-outputs.json").read_bytes())
    required_figures = {f"figures/Figure-{n}.{ext}" for n in layout["changed"] for ext in ("svg", "pdf")}
    required_tables = {
        "four_nearest_neighbors": ("animal.csv", "group.csv", "distances.csv.gz", "partners.csv",
                                   "retained_anchors.csv", "receipt.json", "shared_fields.csv",
                                   "thinning.csv", "thinning_receipt.json"),
        "results_significance_audit": ("dapi_conditional.csv", "dapi_conditional.json", "marker_omnibus.csv",
                                       "mouse_contrasts.csv", "neun_profile_distances.csv",
                                       "recall_parametric_sensitivity.csv"),
    }
    required = required_figures | {f"07_tables/data/{folder}/{name}" for folder, names in required_tables.items()
                                   for name in names}
    if set(reference) != required or not required_figures:
        raise ValueError("The edition has an incomplete or unexpected output manifest")
    results = {}
    for name, expected in reference.items():
        path = child(work, name)
        digest = sha256(path)
        if name.endswith("/thinning_receipt.json"):
            # The published source and the portable copy have different literal bindings.
            received = json.loads(path.read_bytes())
            registered = child(edition, "reference/" + name)
            if sha256(registered) != expected:
                raise ValueError("Changed reference thinning receipt")
            original = json.loads(registered.read_bytes())
            if received.pop("script_sha256") != sha256(stage / "four_nearest_thinning.py"):
                raise ValueError("Invalid portable thinning provenance")
            original_digest = original.pop("script_sha256")
            versions = json.loads((edition / "operator-provenance.json").read_bytes())
            if original_digest != versions["four_nearest_thinning.py"]["original_sha256"] or received != original:
                raise ValueError("Thinning receipt differs beyond the recorded source translation")
        elif digest != expected:
            raise ValueError(f"Result differs for {name}: {digest} (expected {expected})")
        results[name] = digest
    (work / "replay-verification.json").write_text(json.dumps(results, indent=2) + "\n")
    print(f"Verified {len(results)} edition outputs", flush=True)


if __name__ == "__main__":
    main()
