# COMPASS P8. Reproducing revision 18

Four injection-control animals contributed two TRAIN stacks per channel and four separate CHECK sites per animal. The new comparison uses one frozen G0 parameter set per channel. Segmentation was performed on 13 acquired planes and scored on nine manually labelled planes. The three FIXED100 models started from CPSAM v2. Eleven LOCAL models used adaptive epoch selection. The M2 NeuN LOCAL comparator ran for 100 fixed epochs. The joint adaptive search returned NO_INNER_GAIN for all three channels. Its CHECK scores are undefined.

## Data preparation

Obtain the four ZIP files and the member manifest for this revision from the associated study data package. Verify the SHA256SUMS at the data-record level. Extract the four archives into the same empty directory, preserving relative paths. Those paths are the interface between data and code. Release metadata and researcher access are specified by the authors. Use the existing dataset reserved DOI 10.5281/zenodo.24648512 for the 57 original CZI and the previously archived LOCAL weights identified in EXTERNAL_INPUTS.tsv. A separate derived P8 data record is staged; its DOI will be assigned by Zenodo. The new code lives under route_rebuild/tools/paper_reproduction/p8.

## A. Rebuild figures and the workbook from numerical data

On Python 3.10 install the requirements in this directory. The Matplotlib DejaVu Sans fonts distributed with the pinned wheel are used to rebuild the plots. Run all commands below from this directory. In the examples DATA is the path after extraction. Output directories must be new.

```sh
python -m pip install -r requirements-replay.txt
python test_replay.py
python replay.py figures "$DATA" --out ./figures-rebuilt
```

This returns print PDFs and PNGs for Fig. 1, S4f, S19 and S20, the editable Fig. 1 SVG, and the 29-tab S17/S18 workbook. All cells and sheet names are compared with the reference. The program identifies exact raster matches separately from the quantitative check. The supplied 28 CSVs include the 27 S17/S18 source tables and the historical data for S4f. The first workbook tab provides a guide.

## B. Rebuild numerical results from segmentations and annotations

```sh
python check_masks.py "$DATA" --out ./recomputed/matching.csv
python replay.py biology "$DATA" --out ./biology-rebuilt
python rebuild_supplement.py "$DATA" --biology ./biology-rebuilt/biology --out ./supplement-rebuilt
```

The first command reconstructs G0 from archived per-plane labels for BASE, LOCAL and FIXED100. It checks 3D AP50/AP75 match counts (TP, FP, FN), GT counts and predicted counts in all 144 site/channel/model rows. It also checks the voxel labels of the 96 LOCAL and FIXED100 3D masks against their frozen volumes. For a shorter verification supply `--case 1w-P20`. AP is TP/(TP+FP+FN) under one-to-one matching at a specified IoU cutoff.

The biological replay processes the 16 volumes in the original acquired coordinates and verifies the reported object geometry, mask counts/volumes, cross-channel associations and denominators. For quantities using assigned objects or fitted surfaces it combines the archived field descriptors with the mask-level verification. It regenerates and compares the 15 CSV exports of this analysis. Floating-point comparisons use relative tolerance 1e-9 and absolute tolerance 1e-8; ID and count comparisons are exact. The third command combines those 15 tables with the field-level and TRAIN records to reconstruct all 28 numerical Supplement inputs. Each mouse has equal weight in the reported group estimates; the four sites of a mouse are nested observations. S4f is from the earlier G0 calculation. The site-removal comparison 714/654 and biological analyses of the 714 fields belong to the previous study dataset and use their own declared masks and rules.

## C. Repeat a fixed-weight prediction from one W input

Use the public source checkout accompanying this code or the archived research-build wheel with the exact digest in the environment manifest. The G0, matching and inference kernel source files used in this replay are byte-identical across the two runtimes (environment/kernel-hashes.json). The GPU profile was CPython 3.12.15, Linux x86_64, NVIDIA A10, PyTorch 2.14.0+cu132, Cellpose 4.2.1.1. environment/gpu.lock and backend.lock identify package filenames through distribution versions and wheel hashes. The CUDA resolver must use the cu132 wheel index for the torch packages. The historical wheel identity is retained in the software metadata. The public source checkout provides the checked inference kernels for this route. The package source, Python dependencies and data have separate licenses.

```sh
python predict_fixed.py "$DATA" --case 1w-P20 --channel 488_soma --verify-inputs
# In the qualified GPU runtime, set CUDA_VISIBLE_DEVICES to one local GPU UUID:
export CUBLAS_WORKSPACE_CONFIG=:4096:8
python predict_fixed.py "$DATA" --case 1w-P20 --channel 488_soma --out ./predictions/TH.npz
```

This route uses the pinned COMPASS/Cellpose loader and inference profile. It verifies the input and final weight hashes, the 13 acquired planes, the runtime and bitwise equality of the resulting XY label IDs to the archived prediction. To apply a different channel use 647_soma or DAPI_nucleus and the same CHECK ID. The original controller scripts in operators/ record how workers fit models and performed the full production run. Clinical or in-vivo outcomes, human annotation time and GPU inference speed are outside the scope of the replay. No active server is required for routes A or B.

The release candidate is prepared for local review. See PANEL_SOURCES.csv and environment/inference.json for provenance. Archive integrity is documented in the dataset receipt.
