"""Independent compartment check on the eight previously selected native CZI examples."""
from study_inputs import study_value
import csv
import gzip
import json
import hashlib
import numpy as np
from aicspylibczi import CziFile
from scipy.ndimage import find_objects
from four_th_neun_radial_example import external_and_core, OUT
from four_th_in_neun_native_spotcheck import native_projection
import four_th_in_neun_raw_20261128 as raw


def main():
    saved = json.loads((raw.OUT / "native_spotcheck.json").read_bytes())
    refs = next(v for v in saved.values() if isinstance(v,list) and len(v)==study_value('four_th_neun_radial_check.l16c76'))
    selected = {r["object_key"] for r in refs}
    with (OUT/"object.csv").open() as f:
        rows = { (r["object_key"],int(r["rim_width_um"])): r for r in csv.DictReader(f) if r["object_key"] in selected }
    tasks={p["field"]:p for cases in raw.make_tasks(raw.DEFAULT_ARCHIVE).values() for p in cases}
    results=[]
    for old in refs:
        key=old["object_key"];row=rows[key,1];animal=row["animal"];field=row["field"];proof=tasks[field]
        assoc=json.loads(raw.checked_bytes(raw.DEFAULT_ARCHIVE/"association-fields/LOCAL"/animal/(field+".json"),proof["association_sha"]))
        base="extra-biology/LOCAL" if proof["extra"] else "biology"
        grid=json.loads(gzip.decompress(raw.checked_bytes(raw.DEFAULT_ARCHIVE/base/animal/(field+".json.gz"),proof["measurement_sha"])))["grid"]
        neun=raw.masks(raw.DEFAULT_ARCHIVE,proof,grid,assoc["mask_sha256"])[1]
        mask=neun==int(row["neun_id"]); box=find_objects(mask.astype("uint8"))[0]
        # Keep the full outline in the tile, with a real background border.
        ys,xs=[slice(max(0,a.start-2),min(n,a.stop+2)) for a,n in zip(box[1:],mask.shape[1:])]
        original=raw.ORIGINALS/animal/("" if proof["extra"] else "63x")/proof["source_name"]
        raw.verify_native(original,row["czi"]);source=CziFile(original);pool={(w,s):[] for w in (1,2) for s in ("core","rim")}
        for iz in range(box[0].start,box[0].stop):
            sl=mask[iz,ys,xs]
            if not sl.any(): continue
            native=source.read_image(**proof["capture"]["selectors"], C=proof["capture"]["channel_map"]["488_soma"],
                                     Z=grid["context_source_z"][iz])[0].squeeze()
            tile=native_projection(native,ys,xs,grid["shape_yx"])
            for w in (1,2):
                _,core=external_and_core(sl,*grid['spacing_zyx_um'][1:],w)
                pool[w,"core"].append(tile[core]);pool[w,"rim"].append(tile[sl&~core])
        for (w,s),pp in pool.items():
            vals=np.concatenate(pp);r=rows[key,w]
            assert len(vals)==int(r[s+"_voxels"])
            if len(vals):
                err1=abs(np.mean(vals)-float(r[s+"_raw_mean"]))
                err2=abs(np.median(vals)-float(r[s+"_raw_median"]))
                assert max(err1,err2)<.004,(key,err1,err2)
            else:
                assert not r[s+"_raw_mean"] and not r[s+"_raw_median"]
                err1=err2=None
            results.append(dict(week=row["week"],group=row["state"],object_key=key,width_um=w,region=s,n=len(vals),
                                abs_mean_error_adu=err1,abs_median_error_adu=err2))
    rec=dict(n_objects=len(selected),n_compartments=len(results),formula="Independent direct native pixel area overlaps and erosion on full exterior footprint with physical distance to exterior rectangular grid pixel; both widths.",
             max_abs_error_adu=max(v for r in results for k,v in r.items() if k.startswith("abs_") and v is not None),
             previous_examples_sha256=hashlib.sha256((raw.OUT/"native_spotcheck.json").read_bytes()).hexdigest(),
             object_sha256=hashlib.sha256((OUT/"object.csv").read_bytes()).hexdigest(),zones=results)
    (OUT/"native_check.json").write_text(json.dumps(rec,indent=2)+"\n")
    print(rec["n_compartments"],rec["max_abs_error_adu"])


if __name__=="__main__":
    main()
