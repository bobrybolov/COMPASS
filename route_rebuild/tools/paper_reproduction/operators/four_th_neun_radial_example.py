"""A geometry-selected pair, shown on one acquired AF488 plane with a common display scale."""
from study_inputs import study_value
import csv
import gzip
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy import ndimage as ndi
from aicspylibczi import CziFile
import four_th_in_neun_raw_20261128 as raw

OUT = raw.ROOT / "07_tables/data/four_th_neun_radial"
WEEK = study_value('four_th_neun_radial_example.l19c7')


def external_and_core(mask, dy, dx, width):
    # Distance from a pixel center to the nearest exterior square pixel, in physical units.
    outer = ndi.binary_fill_holes(mask, structure=np.ones((3, 3), dtype=bool))
    ry, rx = int(np.ceil(width / dy + .5)), int(np.ceil(width / dx + .5))
    iy, ix = np.ogrid[-ry:ry+1, -rx:rx+1]
    footprint = ((np.maximum(abs(iy) - .5, 0) * dy)**2 +
                 (np.maximum(abs(ix) - .5, 0) * dx)**2 <= width**2)
    core = mask & ndi.binary_erosion(outer, structure=footprint, border_value=0)
    return outer, core


def choose_pair(tasks):
    by_field = defaultdict(list)
    with (raw.OUT / "object.csv").open() as f:
        for r in csv.DictReader(f):
            if r["animal"] == WEEK and r["acquired_z"] == "3" and r["state"] in {"qualified","zero"}:
                by_field[r["field"]].append(r)
    candidates = []
    candidate_volumes = {}
    for group, entries in tasks.items():
        if group[0] != WEEK:
            continue
        for proof in entries:
            field = proof["field"]
            rows = by_field[field]
            if {r["state"] for r in rows} != {"qualified","zero"}:
                continue
            folder = "extra-biology/LOCAL" if proof["extra"] else "biology"
            bio = raw.DEFAULT_ARCHIVE / folder / WEEK / (field + ".json.gz")
            doc = json.loads(gzip.decompress(raw.checked_bytes(bio,proof["measurement_sha"])))
            obj = {o["key"]: o for o in doc["channels"]["647_soma"]["objects"]}
            for a in (r for r in rows if r['state']=='qualified'):
                for b in (r for r in rows if r['state']=='zero'):
                    aa, bb = obj[a["object_key"]], obj[b["object_key"]]
                    if sorted(aa["z"]) != sorted(bb["z"]):
                        continue
                    va, vb = (float(r["volume_um3"]) for r in (a,b))
                    if max(va, vb)/min(va, vb) > 1.10:
                        continue
                    candidate_volumes[a["object_key"]] = va
                    candidate_volumes[b["object_key"]] = vb
                    candidates.append((a,b,proof,doc))
    median = np.median(list(candidate_volumes.values()))
    def score(pair):
        a,b = pair[:2]
        mismatch = sum(abs(math.log(float(r["volume_um3"])/median)) for r in (a,b))
        return mismatch,a["object_key"],b["object_key"]
    return min(candidates,key=score),len(candidates),len(candidate_volumes),float(median)


def main():
    pair, n, objects, typical_volume = choose_pair(raw.make_tasks(raw.DEFAULT_ARCHIVE))
    a,b,proof,doc = pair
    field=proof["field"];czi=proof["czi"];grid=doc["grid"]
    archive=raw.DEFAULT_ARCHIVE
    assoc=json.loads(raw.checked_bytes(archive/"association-fields/LOCAL"/WEEK/(field+".json"),proof["association_sha"]))
    neun=raw.masks(archive,proof,grid,assoc["mask_sha256"])[1]
    dy,dx=grid["spacing_zyx_um"][1:]
    assert np.isclose(dy,dx)
    cropped_somas=[neun==int(r["neun_id"]) for r in (a,b)]
    areas=np.stack([m.sum(axis=(1,2)) for m in cropped_somas])
    # The same occupied plane, with a large section in both somata.
    index=int(np.argmax((areas/areas.max(axis=1,keepdims=True)).min(axis=0)))
    source_z=grid["context_source_z"][index];capture=proof["capture"]
    source=raw.ORIGINALS/WEEK/("" if proof["extra"] else "63x")/proof["source_name"]
    original=raw.verify_native(source,czi)
    plane, axes=CziFile(source).read_image(**capture["selectors"],C=capture["channel_map"]["488_soma"],Z=source_z)
    assert [ax for ax,size in axes if size>1]==["Y","X"]
    plane=plane.squeeze()
    assert plane.dtype==np.uint16 and list(plane.shape)==capture["shape_yx"]
    low,high=np.percentile(plane,[1,99.5])
    assert high>low
    width=24.0
    OUT.mkdir(parents=True,exist_ok=True)
    document=dict(week=1,animal=WEEK,field=field,czi=czi,source=study_value('four_th_neun_radial_example.archival_source_locator'),source_name=proof["source_name"],
                  selectors=capture["selectors"],source_z=source_z,acquired_z=3,source_z_convention="zero-based native CZI index",
                  display_min_adu=float(low),display_max_adu=float(high),crop_width_um=width,
                  pixel_size_um=float(capture["spacing_xyz_um"][0]),render_pixels=480,
                  selection="One-week animal, one field and same three native Z, volumes within 10 percent. Minimize sum of absolute deviations of log volume from log median volume of distinct eligible somata. No intensity used. Choose shared plane maximizing minimum fractional cross-section.",
                  eligible_pairs=n,eligible_distinct_somas=objects,eligible_median_volume_um3=typical_volume,
                  display="Original native TH plane, common linear 1st to 99.5th percentile of entire field plane. Turquoise outer NeuN outline and dashed amber inner outline at 1 um.",
                  images={})
    ny,nx=neun.shape[1:]
    for row, mask in zip((a,b),cropped_somas):
        sl=mask[index];ys,xs=np.where(sl)
        assert len(xs)>0
        outer,core=external_and_core(sl,dy,dx,1.)
        center=(float(xs.min()+xs.max()+1)/2,float(ys.min()+ys.max()+1)/2)
        w=width/dx;h=width/dy
        x0=float(np.clip(center[0]-w/2,0,nx-w));y0=float(np.clip(center[1]-h/2,0,ny-h))
        assert core.any() and max(xs.max()-xs.min()+1,ys.max()-ys.min()+1)*max(dx,dy)<width
        fig=plt.figure(figsize=(2.4,2.4),dpi=200,facecolor="black");ax=fig.add_axes([0,0,1,1])
        ax.imshow(plane,cmap="gray",vmin=low,vmax=high,extent=(0,nx,ny,0),origin="upper",interpolation="nearest")
        for arr,col,sty in ((outer,"#49d5d0","solid"),(core,"#ffb548","dashed")):
            ax.contour(np.arange(nx)+.5,np.arange(ny)+.5,arr.astype(np.uint8),levels=[.5],colors=[col],
                       linewidths=.78,linestyles=sty)
        ax.set(xlim=(x0,x0+w),ylim=(y0+h,y0));ax.set_axis_off()
        name="example_"+row["state"]+".png"
        fig.savefig(OUT/name,dpi=200,pad_inches=0);plt.close(fig)
        document["images"][row["state"]]=dict(file=name,object_key=row["object_key"],neun_id=int(row["neun_id"]),
              acquired_source_planes=[grid["context_source_z"][i] for i in np.flatnonzero(mask.any(axis=(1,2)))],
              volume_um3=float(row["volume_um3"]),crop_xy_um=[x0*dx,y0*dy],sha256=hashlib.sha256((OUT/name).read_bytes()).hexdigest())
    (OUT/"example.json").write_text(json.dumps(document,indent=2,ensure_ascii=False)+"\n")
    print(WEEK,field,source_z, document["images"])


if __name__=="__main__":
    main()
