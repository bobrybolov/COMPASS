"""Verify eight cross-channel TH measurements by direct native pixel overlap and XY dilation rings."""
import csv
import gzip
import json
from pathlib import Path

import numpy as np
from aicspylibczi import CziFile
from scipy.ndimage import binary_dilation

import four_th_in_neun_raw_20261128 as source


def disk(radius, dy, dx, inclusive):
    margin = int(np.ceil(radius / min(dx, dy)))
    y, x = np.ogrid[-margin:margin+1, -margin:margin+1]
    distance = np.hypot(y * dy, x * dx)
    return distance <= radius if inclusive else distance < radius


def overlaps(area, n_native, n_grid):
    grid_index = np.arange(area.start, area.stop)
    low = grid_index * n_native / n_grid
    high = (grid_index + 1) * n_native / n_grid
    native = np.arange(int(np.floor(low.min())), int(np.ceil(high.max())))
    width = np.minimum(high[:, None], native + 1) - np.maximum(low[:, None], native)
    return native, np.maximum(0, width) / (n_native / n_grid)


def native_projection(plane, ys, xs, grid_yx):
    yy, wy = overlaps(ys, plane.shape[0], grid_yx[0])
    xx, wx = overlaps(xs, plane.shape[1], grid_yx[1])
    return wy @ plane[np.ix_(yy, xx)].astype(np.float64) @ wx.T


def check(row, proof):
    animal, field = row["animal"], row["field"]
    assoc = json.loads(source.checked_bytes(source.DEFAULT_ARCHIVE / "association-fields/LOCAL" / animal /
                                            (field+".json"), proof["association_sha"]))
    sub = "extra-biology/LOCAL" if proof["extra"] else "biology"
    content = source.checked_bytes(source.DEFAULT_ARCHIVE / sub / animal / (field+".json.gz"), proof["measurement_sha"])
    grid = json.loads(gzip.decompress(content))["grid"]
    _, dy, dx = grid["spacing_zyx_um"]
    th, neun, dapi = source.masks(source.DEFAULT_ARCHIVE, proof, grid, assoc["mask_sha256"])
    mask = neun == int(row["neun_id"])
    zz, yy, xx = np.nonzero(mask)
    margin = int(np.ceil(3/min(dy, dx))) + 2
    ys = slice(max(0, int(yy.min())-margin), min(mask.shape[1], int(yy.max())+margin+1))
    xs = slice(max(0, int(xx.min())-margin), min(mask.shape[2], int(xx.max())+margin+1))
    folder = source.ORIGINALS / animal if proof["extra"] else source.ORIGINALS / animal / "63x"
    native = folder / proof["source_name"]
    source.verify_native(native, row["czi"])
    czi = CziFile(native)
    somas, rings, rings_neun_dapi = [], [], []
    for index in np.unique(zz):
        plane = czi.read_image(**proof["capture"]["selectors"], C=proof["capture"]["channel_map"]["488_soma"],
                               Z=grid["context_source_z"][index])[0].squeeze()
        photo = native_projection(plane, ys, xs, grid["shape_yx"])
        inside = mask[index, ys, xs]
        somas.extend(photo[inside])
        ring = binary_dilation(inside, structure=disk(3, dy, dx, inclusive=True))
        ring &= ~binary_dilation(inside, structure=disk(1, dy, dx, inclusive=False))
        ring &= (neun[index, ys, xs] == 0) & (dapi[index, ys, xs] == 0)
        rings_neun_dapi.extend(photo[ring])
        rings.extend(photo[ring & (th[index, ys, xs] == 0)])
    counts = {"voxels":len(somas), "background_pixels":len(rings), "background_pixels_neun_dapi":len(rings_neun_dapi)}
    for key, count in counts.items():
        if count != int(row[key]):
            raise ValueError(f"Different {key} for {row['object_key']}")
    measured = {"raw_th_mean": float(np.mean(somas)), "background": float(np.median(rings)),
                "background_neun_dapi": float(np.median(rings_neun_dapi))}
    error = {key:abs(value - float(row[key])) for key, value in measured.items()}
    if max(error.values()) >= .003:
        raise ValueError(f"Different TH measurement for {row['object_key']}: {error}")
    return dict(week=int(row["week"]), animal=animal, czi_sha256=row["czi"], source=str(native), field=field,
                object_key=row["object_key"], neun_id=int(row["neun_id"]), state=row["state"],
                source_z=[grid["context_source_z"][i] for i in np.unique(zz)], native_shape_yx=list(plane.shape),
                mask_sha256=dict(zip(source.TARGETS,assoc["mask_sha256"])), counts=counts, independent_adu=measured,
                absolute_error_adu=error)


def main():
    path = source.OUT / "object.csv"
    with path.open() as f:
        rows = list(csv.DictReader(f))
    tasks = {p["field"]:p for v in source.make_tasks(source.DEFAULT_ARCHIVE).values() for p in v}
    checked = []
    for week in (1, 4, 6, 8):
        for state in ("qualified", "zero"):
            candidates = [r for r in rows if int(r["week"])==week and r["state"]==state]
            selected = min(candidates, key=lambda r:(-tasks[r["field"]]["capture"]["shape_yx"][0],int(r["neun_id"]),
                                                       r["czi"],r["field"],r["object_key"]))
            checked.append(check(selected, tasks[selected["field"]]))
    receipt = dict(method="Explicit float64 native footprint intersections over the bounding tile. Planar rings use "
                   "binary dilation by two physical disks, including both 1 and 3 um boundaries. Source registration, "
                   "mask loaders and object keys shared with the primary analysis. No use of area_resample, "
                   "measure_one or distance transforms in this numeric check.",
                   selection="One qualified and one zero-intersection NeuN soma per animal, largest native image "
                   "height available in the stratum, smallest label id, then CZI/field/key lexical order.",
                   object_table_sha256=source.sha(path.read_bytes()), operator_sha256=source.sha(Path(__file__).read_bytes()),
                   allowable_absolute_error_adu=.003, n_objects=len(checked), counts_match=True,
                   maximum_absolute_error_adu={key:max(obj["absolute_error_adu"][key] for obj in checked)
                                               for key in checked[0]["absolute_error_adu"]},
                   objects=checked)
    destination = source.OUT / "native_spotcheck.json"
    temporary = destination.with_suffix(".tmp")
    temporary.write_text(json.dumps(receipt, indent=2)+"\n")
    temporary.replace(destination)
    print(receipt["maximum_absolute_error_adu"])


if __name__=="__main__":
    main()
