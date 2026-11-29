"Study-dependent module description is in the Dataset."
from study_inputs import study_value

import gzip
import json
from functools import lru_cache

import numpy as np
from aicspylibczi import CziFile
from scipy.ndimage import distance_transform_edt

from four_th_in_neun_raw_20261128 import (
    DEFAULT_ARCHIVE,
    ORIGINALS,
    TARGETS,
    checked_bytes,
    make_tasks,
    masks,
    verify_native,
)
from pair_overlap_fields import association, enclosure, intersection
from plot_results_association_examples import qualified

RGB_ORDER = (1, 0, 2)  # Data are read as TH, NeuN, DAPI. Display is R=NeuN, G=TH, B=DAPI.
NAMES = ("TH", "NeuN", "DAPI")


@lru_cache(maxsize=1)
def field_inputs():
    return {p["field"]: p for rows in make_tasks(DEFAULT_ARCHIVE).values() for p in rows}


def specimen(field_id, ids, width_um, native_z=None, verify_czi=True):
    proof = field_inputs()[field_id]
    animal = proof["animal"]
    base = DEFAULT_ARCHIVE / ("extra-biology/LOCAL" if proof["extra"] else "biology")
    measured = json.loads(
        gzip.decompress(checked_bytes(base / animal / (field_id + ".json.gz"), proof["measurement_sha"]))
    )
    archive = json.loads(
        checked_bytes(
            DEFAULT_ARCHIVE / "association-fields/LOCAL" / animal / (field_id + ".json"),
            proof["association_sha"],
        )
    )
    grid = measured["grid"]
    capture = proof["capture"]
    assert (proof["measurement_sha"], field_id, animal, proof["czi"], capture["selectors"]) == (
        archive["measurement_sha256"],
        measured["scene"],
        measured["animal"],
        measured["source_sha256"],
        measured["selectors"],
    )
    labels = masks(DEFAULT_ARCHIVE, proof, grid, archive["mask_sha256"])
    objects = [
        next(o for o in measured["channels"][t]["objects"] if o["id"] == idx) for t, idx in zip(TARGETS, ids)
    ]
    assert all(qualified(o) for o in objects)
    th, neu, nuc = labels
    tid, nid, did = ids
    n_th, n_neu, n_nuc = [np.bincount(arr.ravel()) for arr in labels]
    tn = intersection(th, neu, len(n_th), len(n_neu))
    total = n_th[:, None] + n_neu[None, :] - tn
    iou = np.divide(tn, total, out=np.zeros(tn.shape, dtype=float), where=total > 0)
    assert association(iou[tid], iou, tid) == ("qualified", nid)
    dn = intersection(nuc, neu, len(n_nuc), len(n_neu))
    assert enclosure(dn[did], n_nuc[did], objects[2]["at_anchor"][TARGETS[1]]) == ("qualified", nid)
    dt = intersection(nuc, th, len(n_nuc), len(n_th))
    th_link = enclosure(dt[did], n_nuc[did], objects[2]["at_anchor"][TARGETS[0]])
    regions = [m == idx for m, idx in zip(labels, ids)]
    support = (regions[0] & regions[1] & regions[2]).sum(axis=(1, 2))
    zs = grid["context_source_z"]
    i = int(np.argmax(support)) if native_z is None else zs.index(native_z)
    native_z = zs[i]
    assert support[i] and native_z in grid["core_source_z"]
    raw_pitch = np.array(capture["spacing_xyz_um"][:2])[::-1]
    native_shape = np.array(capture["shape_yx"])
    grid_shape = np.array(grid["shape_yx"])
    grid_pitch = np.array(grid["spacing_zyx_um"][1:])
    assert np.allclose(native_shape * raw_pitch, grid_shape * grid_pitch) and np.isclose(*raw_pitch)
    assert np.allclose(grid["origin_xyz_um"], 0)
    selected = [r[i] for r in regions]
    # Centre the crop on the full two-channel soma cross-section in the native grid.
    yx = np.argwhere(selected[0] | selected[1])
    center = (yx.min(axis=0) + yx.max(axis=0) + 1) / 2 * grid_pitch / raw_pitch
    pixels = int(round(width_um / raw_pitch[1]))
    start = np.clip(np.rint(center - pixels / 2).astype(int), 0, native_shape - pixels)
    indices = [
        np.floor((a + np.arange(pixels) + 0.5) * h / g).astype(int)
        for a, h, g in zip(start, raw_pitch, grid_pitch)
    ]
    roi = np.ix_(*indices)
    mask_images = [r[roi] for r in selected]
    assert all(
        r.any() and not (r[0].any() or r[-1].any() or r[:, 0].any() or r[:, -1].any()) for r in mask_images
    )
    original = (
        ORIGINALS / animal / proof["source_name"]
        if proof["extra"]
        else ORIGINALS / animal / "63x" / proof["source_name"]
    )
    if verify_czi:
        verify_native(original, proof["czi"])
    czi = CziFile(str(original))
    raw = []
    limits = []
    contrasts = []
    for t, mask, occupied in zip(TARGETS, mask_images, labels):
        arr, axes = czi.read_image(**capture["selectors"], C=capture["channel_map"][t], Z=native_z)
        assert [axis for axis, n in axes if n > 1] == ["Y", "X"]
        arr = arr.squeeze()
        assert arr.dtype == np.uint16 and tuple(native_shape) == arr.shape
        y, x = start
        crop = arr[y : y + pixels, x : x + pixels]
        # Common full-plane percentile rule for all example crops and thumbnails.
        lo, hi = np.percentile(arr, (2, 99.7))
        assert hi > lo
        ring_distance = distance_transform_edt(~mask, sampling=raw_pitch)
        ring = (ring_distance >= 1) & (ring_distance <= 3) & (occupied[i][roi] == 0)
        assert ring.any()
        inside = float(np.median(crop[mask]))
        bg = float(np.median(crop[ring]))
        mad = float(np.median(abs(crop[ring].astype(float) - bg)))
        contrasts.append(
            dict(
                median_mask_ADU=inside,
                median_background_ADU=bg,
                robust_CNR=(inside - bg) / max(1, 1.4826 * mad),
                n_mask_pixels=int(mask.sum()),
                n_background_pixels=int(ring.sum()),
                n_uint16_ceiling=int((crop[mask] == study_value('current.graphical_abstract_specimen.l131c52')).sum()),
            )
        )
        raw.append(crop.copy())
        limits.append((lo, hi))
    gray = np.stack([np.clip((a.astype(float) - lo) / (hi - lo), 0, 1) for a, (lo, hi) in zip(raw, limits)])
    rgb = np.moveaxis(gray[list(RGB_ORDER)], 0, -1)
    size_um = pixels * raw_pitch[1]
    meta = dict(
        animal=animal,
        field=field_id,
        file=proof["source_name"],
        source_sha256=proof["czi"],
        measurement_sha256=proof["measurement_sha"],
        selectors=capture["selectors"],
        native_z_zero_based=int(native_z),
        native_yx_start=start.tolist(),
        native_crop_yx=[pixels, pixels],
        native_xy_um=float(raw_pitch[1]),
        width_um=float(size_um),
        limits_adu=np.array(limits).tolist(),
        labels=dict(zip(NAMES, ids)),
        mask_sha256=archive["mask_sha256"],
        display_lut=dict(R="NeuN (AF647)", G="TH (AF488)", B="DAPI"),
        display_limits_full_plane_percentiles=[2, 99.7],
        th_neun_3d_iou=float(iou[tid, nid]),
        fraction_nucleus_in_neun=float(dn[did, nid] / n_nuc[did]),
        fraction_nucleus_in_th=float(dt[did, tid] / n_nuc[did]),
        nucleus_matches_th=bool(th_link == ("qualified", tid)),
        acquired_planes_for_masks=[len(o["z"]) for o in objects],
        raw_plane_quality=dict(zip(NAMES, contrasts)),
    )
    return rgb, gray, mask_images, size_um, meta, np.stack(raw)
