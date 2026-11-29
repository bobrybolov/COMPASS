"""Verify the two manuscript illustrations against the original acquisition and archived masks."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sys
import zipfile

import numpy as np
from PIL import Image
import tifffile


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def same(condition, name):
    if not condition:
        raise ValueError(f"Illustration check failed: {name}")


def no_timestamp(body, ext):
    if ext == "svg":
        return re.sub(rb"<dc:date>[^<>]*</dc:date>", b"<dc:date/>", body)
    return re.sub(rb"/CreationDate \(D:[^()]*\)", b"/CreationDate ()", body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("dataset", "edition", "artwork", "deposits", "output"):
        parser.add_argument("--" + option, required=True, type=Path)
    args = parser.parse_args()
    base, edition, artwork, deposits = (path.resolve(strict=True) for path in
                                        (args.dataset, args.edition, args.artwork, args.deposits))
    work = args.output.resolve()
    if any(work.is_relative_to(path) or path.is_relative_to(work) for path in (base, edition, artwork, deposits)):
        raise ValueError("Use an output directory separate from the inputs")
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        raise ValueError("The output directory must be empty")
    inputs = sorted(json.loads((artwork / "author-manifest.json").read_bytes())["graphical_abstract"]["data_rows"].items())
    for name, spec in inputs:
        dest = (work / "07_tables/data" / name).resolve()
        same(dest.is_relative_to(work / "07_tables/data"), "study table path")
        src = (artwork / "measures" / name).resolve()
        same(src.is_relative_to(artwork / "measures") and digest(src) == spec["sha256"], name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
    here = Path(__file__).resolve().parent
    for folder in (here.parent / "operators", here.parent / "current_operators", here):
        for module in folder.glob("*.py"):
            dest = work / "tools" / module.name
            dest.parent.mkdir(exist_ok=True)
            shutil.copyfile(module, dest)
    bindings = json.loads((edition / "current-study-values.json").read_bytes())
    extra = json.loads((artwork / "illustration-values.json").read_bytes())
    same(not bindings.keys() & extra.keys(), "study binding keys")
    (work / "current-study-values.json").write_text(json.dumps({**bindings, **extra}))
    os.environ.update(COMPASS_PAPER_DATASET=str(base), COMPASS_PAPER_EDITION=str(work), MPLBACKEND="Agg")
    sys.path.insert(0, str(work / "tools"))
    import build_graphical_abstract as graphical
    import build_compass_workflow as diagram
    import four_th_in_neun_raw_20261128 as raw
    import graphical_abstract_specimen as specimen

    ref = artwork / "artwork" / "graphical_abstract"
    metadata = json.loads((ref / "field.json").read_bytes())
    proof = specimen.field_inputs()[metadata["field"]]
    same(proof["labels"] == metadata["mask_sha256"] and not proof["extra"], "registered LOCAL label identities")
    same(proof["czi"] == metadata["source_sha256"] and proof["source_name"] == metadata["file"], "CZI registry")
    image_path = deposits / proof["source_name"]
    same(image_path.is_file() and image_path.name == Path(proof["source_name"]).name, "native file")
    specimen.ORIGINALS = work / "originals"
    native = specimen.ORIGINALS / proof["animal"] / "63x" / image_path.name
    native.parent.mkdir(parents=True)
    native.symlink_to(image_path)
    mask_dir = work / "mask-blobs"
    mask_dir.mkdir()
    archives = sorted(deposits.glob("COMPASS-study-masks-*.zip"))
    same(len(archives) == 1, "study mask archive")
    with zipfile.ZipFile(archives[0]) as z:
        for expected in [*proof["labels"], proof["support"]]:
            same(re.fullmatch("[a-f0-9]{64}", expected), "mask identifier")
            body = z.read(f"objects/{expected}.tif")
            same(sha256(body).hexdigest() == expected, "mask content")
            (mask_dir / (expected + ".tif")).write_bytes(body)
    raw.LABEL_DIRS = [mask_dir]
    specimen.DEFAULT_ARCHIVE = artwork / "registered-field"
    graphical.OUT.parent.mkdir(parents=True, exist_ok=True)
    graphical.main()
    same(json.loads((graphical.OUT / "field.json").read_bytes()) == metadata, "field geometry, labels and RAW statistics")
    same(np.array_equal(tifffile.imread(ref / "GA01_native_crop.ome.tif"),
                        tifffile.imread(graphical.OUT / "GA01_native_crop.ome.tif")), "three native channels")
    diagram.OUT.mkdir(parents=True, exist_ok=True)
    workflow_ref = artwork / "artwork" / "workflow"
    shutil.copyfile(workflow_ref / "compass-logo.svg", diagram.OUT / "compass-logo.svg")
    report = {}
    for lang in ("en", "ru"):
        name = f"WF01_{lang}.svg"
        vector = diagram.diagram(lang).encode()
        same(vector == (workflow_ref / name).read_bytes(), name)
        (diagram.OUT / name).write_bytes(vector)
        report[name] = "byte-identical SVG"
        for ext in ("svg", "pdf", "png"):
            name = f"GA01_{lang}.{ext}"
            received, reference = graphical.OUT / name, ref / name
            if ext == "png":
                with Image.open(received) as left, Image.open(reference) as right:
                    same(np.array_equal(np.asarray(left), np.asarray(right)), name)
                report[name] = "all rendered pixels match"
            else:
                same(no_timestamp(received.read_bytes(), ext) == no_timestamp(reference.read_bytes(), ext), name)
                report[name] = "all bytes match after excluding the export timestamp"
    receipt = dict(artwork=report, native_pixels="identical in all three channels",
                   source_sha256=proof["czi"], mask_sha256=proof["labels"], field_evidence="identical")
    (work / "illustrations-verification.json").write_text(json.dumps(receipt, indent=2) + "\n")
    print("Verified the source field, both graphical abstracts and both workflow SVGs")


if __name__ == "__main__":
    main()

