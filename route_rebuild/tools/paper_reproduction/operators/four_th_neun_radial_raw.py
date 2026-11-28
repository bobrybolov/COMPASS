"""Measure native TH in the XY centre and peripheral band of each published strict P10 NeuN soma."""
from study_inputs import study_value
import argparse
import csv
import gzip
import io
import json
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from aicspylibczi import CziFile
from scipy.ndimage import binary_fill_holes, distance_transform_edt, find_objects

import four_th_in_neun_raw_20261128 as previous

OUT = previous.ROOT / "07_tables/data/four_th_neun_radial"
WIDTHS = (1, 2)
IDENTITY_COLUMNS = ("week","animal","field","czi","object_key","neun_id","acquired_z","state","th_id","best_iou",
                    "volume_um3","voxels","raw_th_mean","background","net_th","saturated_grid_pixels",
                    "background_pixels","background_neun_dapi","net_th_neun_dapi","background_pixels_neun_dapi")
METRICS = ("raw_mean", "raw_median", "net_mean", "net_median")


def distance_to_outer_contour(section, spacing_yx):
    """Distance from pixel centres to the physical edges of the closed outer footprint."""
    padded = np.pad(section, 1, constant_values=False)
    filled = binary_fill_holes(padded, structure=np.ones((3,3), dtype=bool))
    ny, nx = filled.shape
    exterior = np.zeros((2*ny+1, 2*nx+1), dtype=bool)
    # The nearest point is an edge midpoint/orthogonal projection or a corner.
    # All such points for pixel-centre queries occur on the half-pitch grid.
    for iy in range(3):
        for ix in range(3):
            exterior[iy:iy+2*ny:2, ix:ix+2*nx:2] |= ~filled
    distance = distance_transform_edt(~exterior, sampling=np.asarray(spacing_yx)/2)
    return distance[1::2,1::2][1:-1,1:-1], int(np.count_nonzero(filled & ~padded))


def zone_summary(values, background):
    if len(values) == 0:
        return {key:None for key in METRICS}
    raw_mean = float(np.mean(values, dtype=np.float64))
    raw_median = float(np.median(values.astype(np.float64)))
    return dict(raw_mean=raw_mean, raw_median=raw_median,
                net_mean=raw_mean-background, net_median=raw_median-background)


def measurements(row, mask, signal, clipped, spacing):
    heights, widths = spacing[1:]
    distances = np.zeros(mask.shape, dtype=np.float64)
    holes = 0
    for plane, section in enumerate(mask):
        if section.any():
            distances[plane], n_hole = distance_to_outer_contour(section, (heights,widths))
            holes += n_hole
    values = signal[mask]
    d = distances[mask]
    saturation = clipped[mask]
    total = int(row["voxels"])
    reference = float(row["raw_th_mean"])
    actual = float(np.mean(values, dtype=np.float64))
    previous.require(len(values)==total and np.all(d>0) and np.isclose(actual,reference,rtol=0,atol=1e-8)
                     and int(np.count_nonzero(saturation))==int(row["saturated_grid_pixels"])
                     and np.isclose(total*np.prod(spacing),float(row["volume_um3"]),rtol=1e-10),row["object_key"])
    result = []
    for band in WIDTHS:
        center = d > band
        core = values[center]
        rim = values[~center]
        count_core, count_rim = len(core), len(rim)
        prev = sum(q * np.mean(v, dtype=np.float64) for q,v in ((count_core,core),(count_rim,rim)) if q) / total
        error = abs(float(prev)-reference)
        previous.require(count_core+count_rim==total and error<1e-8,row["object_key"])
        item = {k:row[k] for k in IDENTITY_COLUMNS}
        item.update(rim_width_um=band, core_voxels=count_core, rim_voxels=count_rim,
                    core_volume_um3=count_core*float(np.prod(spacing)), rim_volume_um3=count_rim*float(np.prod(spacing)),
                    core_state="OBSERVED" if count_core else "NO_CENTER_AT_THIS_WIDTH",
                    rim_state="OBSERVED" if count_rim else "NO_RIM_AT_THIS_WIDTH",
                    core_saturated_grid_pixels=int(saturation[center].sum()),
                    rim_saturated_grid_pixels=int(saturation[~center].sum()),
                    xy_enclosed_hole_voxels_excluded=holes, whole_minus_weighted_abs_error_adu=error)
        for name, v in (("core",core),("rim",rim)):
            item.update({f"{name}_{k}":val for k,val in zone_summary(v,float(row["background"])).items()})
        result.append(item)
    previous.require(result[1]["core_voxels"]<=result[0]["core_voxels"] and result[1]["rim_voxels"]>=result[0]["rim_voxels"],row["object_key"])
    return result


def run_czi(job):
    run, compass, group, proofs, rows_by_field, operator, cachedir = job
    sys.path.insert(0,str(compass))
    animal, name, czi = group
    original = previous.ORIGINALS / animal / name if proofs[0]["extra"] else previous.ORIGINALS / animal / "63x" / name
    fingerprint = previous.verify_native(original,czi)
    checkpoint = cachedir / (czi+".json")
    if checkpoint.is_file():
        data = json.loads(checkpoint.read_bytes())
        if data["fingerprint"]==fingerprint and data["operator"]==operator:
            return str(checkpoint)
    answer = []
    source = CziFile(original)
    for proof in proofs:
        field = proof["field"]
        objects = rows_by_field[field]
        a = run/"association-fields/LOCAL"/animal/(field+".json")
        assoc = json.loads(previous.checked_bytes(a,proof["association_sha"]))
        sub = "extra-biology/LOCAL" if proof["extra"] else "biology"
        packed = previous.checked_bytes(run/sub/animal/(field+".json.gz"),proof["measurement_sha"])
        observed = json.loads(gzip.decompress(packed))
        grid = observed["grid"]
        previous.require(observed["source_sha256"]==czi and observed["scene"]==field and
                         observed["selectors"]==proof["capture"]["selectors"] and assoc["measurement_sha256"]==proof["measurement_sha"],field)
        anchors = {o["id"]:o for o in observed["channels"]["647_soma"]["objects"] if previous.keep_anchor(o)}
        previous.require(set(anchors)=={int(r["neun_id"]) for r in objects},field)
        if not objects:
            continue
        if proof["extra"]:
            path = run / "extra-units/LOCAL" / field / "647_soma/masks.npz"
            with np.load(io.BytesIO(previous.checked_bytes(path,assoc["mask_sha256"][1]))) as archive:
                previous.require(list(archive["source_Z"])==grid["context_source_z"] and list(archive["core_Z"])==grid["core_source_z"],field)
                labels = archive["labels3D"]
        else:
            previous.require(proof["labels"]==assoc["mask_sha256"] and grid==proof["catalog_grid"],field)
            labels = previous.tiff(proof["labels"][1])
        previous.require(labels.shape==(study_value('four_th_neun_radial_raw.l127c40'),*grid["shape_yx"]),field)
        zs = grid["context_source_z"]
        occupied = {z for o in anchors.values() for z in o["z"]}
        sig,clip = previous.photos(source,proof["capture"],grid,occupied)
        boxes = find_objects(labels)
        for row in objects:
            idx = int(row["neun_id"])
            box = boxes[idx-1]
            mask = labels[box]==idx
            z = set(np.asarray(zs)[box[0]][mask.any(axis=(1,2))])
            previous.require(z==set(anchors[idx]["z"]) and len(z)==int(row["acquired_z"])
                             and anchors[idx]["key"]==row["object_key"] and row["czi"]==czi, row["object_key"])
            answer.extend(measurements(row, mask, sig[box], clip[box], grid["spacing_zyx_um"]))
    previous.require(previous.identity(original,czi)==fingerprint,str(original))
    record = dict(operator=operator, fingerprint=fingerprint, fields=len(proofs), rows=answer)
    tmp=checkpoint.with_suffix(".tmp")
    tmp.write_text(json.dumps(record,allow_nan=False));tmp.replace(checkpoint)
    print(animal,name,len(answer)//2,flush=True)
    return str(checkpoint)


def geometry_checks():
    # Independent brute-force distances to filled pixel rectangles, including a hole,
    # a disjoint island, a diagonal edge and anisotropic pitches.
    test = np.zeros((11,13),dtype=bool)
    test[1:study_value('four_th_neun_radial_raw.l152c11'),1:study_value('four_th_neun_radial_raw.l152c15')] = True
    test[3,study_value('four_th_neun_radial_raw.l153c11')] = False
    test[study_value('four_th_neun_radial_raw.l154c9'),study_value('four_th_neun_radial_raw.l154c11'):study_value('four_th_neun_radial_raw.l154c13')] = True
    test[1:3,1] = False
    sy,sx = .32,.21
    computed,n = distance_to_outer_contour(test,(sy,sx))
    filled=np.pad(test,1);filled[study_value('four_th_neun_radial_raw.l158c33'),study_value('four_th_neun_radial_raw.l158c35')]=True
    yy,xx=np.where(~filled)
    for y,x in np.argwhere(test):
        delta_y=np.maximum(abs(yy-(y+1))-.5,0)*sy
        delta_x=np.maximum(abs(xx-(x+1))-.5,0)*sx
        expected=np.min(np.hypot(delta_y,delta_x))
        previous.require(abs(computed[y,x]-expected)<1e-12,"External contour distance")
    previous.require(n==1,"Hole handling")


def main(args):
    geometry_checks()
    old = json.loads((previous.OUT/"receipt_raw.json").read_bytes())
    content = previous.checked_bytes(previous.OUT/"object.csv",old["outputs"]["object.csv"])
    fields = previous.checked_bytes(previous.OUT/"fields.csv",old["outputs"]["fields.csv"])
    roster = {(r["animal"],r["field"]) for r in csv.DictReader(io.StringIO(fields.decode()))}
    rows = list(csv.DictReader(io.StringIO(content.decode())))
    task = previous.make_tasks(args.archive)
    with_rows = defaultdict(list)
    for r in rows:
        with_rows[r["animal"],r["field"]].append(r)
    previous.require(roster=={(p["animal"],p["field"]) for ps in task.values() for p in ps}
                     and len(rows)==len({r["object_key"] for r in rows})==study_value('four_th_neun_radial_raw.l180c74'),"Input scope")
    digest = previous.sha(Path(__file__).read_bytes())
    scientific_inputs = {str(p):previous.sha(p.read_bytes()) for p in (
        Path(previous.__file__), previous.OUT/"receipt_raw.json", previous.OUT/"view-cache-index.json",
        previous.OUT/"object.csv",previous.OUT/"fields.csv",args.compass/"czi_route/geometry.py")}
    key = previous.sha((digest+json.dumps(scientific_inputs,sort_keys=True)).encode())
    cache = previous.CACHE / "radial-checkpoints" / key[:study_value('four_th_neun_radial_raw.l186c57')]
    cache.mkdir(exist_ok=True,parents=True)
    jobs = [(args.archive,args.compass,k,ps,{p["field"]:with_rows[p["animal"],p["field"]] for p in ps},
             key,cache) for k,ps in sorted(task.items())]
    with ProcessPoolExecutor(args.workers) as pool:
        finished=list(pool.map(run_czi,jobs))
    result = []
    total_fields = 0
    for path in finished:
        part=json.loads(Path(path).read_bytes())
        result.extend(part["rows"])
        total_fields+=part["fields"]
    result.sort(key=lambda r:(int(r["week"]),r["czi"],r["field"],int(r["neun_id"]),r["rim_width_um"]))
    previous.require(len(result) == len({(r["object_key"],r["rim_width_um"]) for r in result}) == study_value('four_th_neun_radial_raw.l199c98') and total_fields==study_value('four_th_neun_radial_raw.l199c121'), "Incomplete radial measurements")
    OUT.mkdir(exist_ok=True,parents=True)
    tmp=OUT/"objects.tmp";previous.write_csv(tmp,result);tmp.replace(OUT/"object.csv")
    receipt = dict(schema="article.th-neun-xy-radial/1", operator_sha256=digest, input_sha256=scientific_inputs,
                   outputs={"object.csv":previous.sha((OUT/"object.csv").read_bytes())},
                   sources="Full input receipt four_th_in_neun_20261128/receipt_raw.json including 57 verified native CZI. Same original NeuN masks and object IDs.",
                   population=study_value('four_th_neun_radial_raw.l205c30'),
                   method="At each occupied acquired Z calculate the Euclidean distance (um) from a segmentation-grid pixel centre to the external boundary of the union of closed physical XY pixel rectangles. "
                          "Enclosed 2D holes are filled with 8-connected exterior for defining the outer contour only and never contribute intensity or volume. "
                          "Split original mask voxels at d<=w (rim) vs d>w (centre), widths 1 and 2 um. Combine all occupied planes without Z interpolation, giving each registered grid voxel equal weight.",
                   photometry="AF488 raw ADU registered by physical pixel-footprint averaging. Arithmetic mean and median of grid-voxel signals in each compartment; subtract the same previously measured local shell median from both. "
                              "A missing compartment has zero volume and null intensities. Digital high-rail counts reflect any native 65535 contribution. Labels and soma geometric centres are independent of the TH segmentation.",
                   geometry_control="Point-to-rectangle brute-force reference on anisotropic grid with a hole, island and clipped corner, tolerance 1e-12 um",
                   animals=len({r["animal"] for r in rows}),n_czi=len(finished),fields=total_fields,fields_with_somas=len(with_rows)-sum(not v for v in with_rows.values()),
                   objects=len(rows),rows=len(result),n_somas_with_enclosed_holes=sum(r["xy_enclosed_hole_voxels_excluded"]>0 for r in result if r["rim_width_um"]==1),
                   empty_centers={str(w):sum(r["core_voxels"]==0 for r in result if r["rim_width_um"]==w) for w in WIDTHS},
                   max_abs_difference_voxel_weighted_compartments_vs_stored_whole_adu=max(r["whole_minus_weighted_abs_error_adu"] for r in result))
    tmp=OUT/"receipt_raw.tmp";tmp.write_text(json.dumps(receipt,indent=2)+"\n");tmp.replace(OUT/"receipt_raw.json")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive",type=Path,default=previous.DEFAULT_ARCHIVE)
    parser.add_argument("--compass",type=Path,default=previous.STAGING/"rc3")
    parser.add_argument("--workers",type=int,default=5)
    main(parser.parse_args())
