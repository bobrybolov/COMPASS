# Reproducing COMPASS manuscript revision 24

The study covers four injection-control mice, with one animal sampled at each of four time points. There were 714 image fields from 57 CZI files. The model comparison uses 16 held-out CHECK fields. Each mouse contributes four CHECK fields. The biological unit is the animal.

[Software archive](https://doi.org/10.5281/zenodo.25136521) · [Derived data and original P8 archives](https://doi.org/10.5281/zenodo.25136524) · [Primary study data](https://doi.org/10.5281/zenodo.24648512)

## Start here

The source is public. The Zenodo records provide public metadata with restricted files. With authorized access, obtain **COMPASS-rev24-analysis.zip** and its SHA-256 file from the derived data record. The single archive supplies the measured inputs needed for the commands below. Earlier P8 archives remain available separately for reconstruction from segmentation masks.

Run from the root of this tagged source tree with Python 3.10 or 3.11 in a separate environment. Use the same major and minor versions of the numerical libraries for comparisons. The replay uses the CPU and reads the saved measurements.

```sh
python -m pip install -r route_rebuild/tools/paper_reproduction/p8/requirements-replay.txt
# Run in the directory containing the downloaded files
shasum -a 256 -c COMPASS-rev24-analysis.sha256
unzip COMPASS-rev24-analysis.zip
# Provide full paths if the downloaded files are outside the repository
python route_rebuild/tools/paper_reproduction/r24/replay.py COMPASS-R24 --out checked-r24 --figures
```

Choose a new output directory. Running without `--figures` verifies the numerical tables and skips image rendering. Keep Python assertions enabled. The script writes `verified.json` after verification. Figure generation also checks the underlying panel tables byte for byte and reports pixel equality separately. Font libraries can affect rendering. Treat the derived output as restricted research material.

## Identify the result

| Manuscript item | Source in COMPASS-R24 | Unit and interpretation |
|---|---|---|
| Fig. 1a–b | figures/Fig1/data, including passport.json | The illustration is from M4. Optical planes and RGB display provenance are recorded in the passport. Training used two stacks per mouse and channel. |
| Fig. 1c–e and Table S17 | tables_S17_S18.xlsx and figures/Fig1/data | AP pools TP, FP and FN across four CHECK fields per mouse and channel. The signed error is 100 × (sum of predicted counts − sum of manual counts) / sum of manual counts. Panel e uses the full nine planes before UNION_4. |
| Selection of Z linking | assembly and checks/train_provenance.json | Individual profiles were chosen using BASE/W XY masks and 3D reference labels on two TRAIN sites per mouse and channel. Selected versus default linking was checked with identical LOCAL/W XY masks at 48 site-channel combinations. A separate pooled G0 per channel was selected on eight TRAIN sites for the three-weight comparison. |
| Fig. 6 and Table S16A5 | figures/Fig6/data, table_S16.xlsx | Panels a–d remove 60 fields from the 714 while holding the UNION_4 mask rule fixed. Panel e varies the mask rule with all 714 fields retained. Densities divide detections by observed geometric volume, including zero-count fields. |
| Table S14 | 07_tables/data/four_th_neun_radial and data/S14.csv | Compare 1 and 2 µm rims in the same eligible objects. Saturation is assessed separately. The comparison group has zero qualified or candidate TH matches under the stored zero-state definition. |
| Tables S18D–E | tables_S17_S18.xlsx | COMMON denotes FIXED100. For TH conditional density in P10, divide TH anchors inside the union of NeuN masks by the volume of that union inside P10 before UNION_4. The per-mouse percentage errors against manual labels are averaged with equal weights after taking absolute values. |
| Table S19A | data/profiles.csv | Compare masks with classification=BASE. The empirical BASE reference, scaling, PCA, limits and posterior threshold remain fixed. Rows with classification=LOCAL describe the separate stored LOCAL fit. |
| Table S19B | data/partners.csv and data/partner_fields.csv | At exactly three occupied NeuN planes, compare C0 and C1 within each segmentation. The 85 shared fields are paired by image location. Individual masks are not matched across segmentations. Average fields within CZI, then CZI within mouse. |

## Boundaries of the reproduction

Table S19 is distinct from supplementary **Figure S19**, which belongs to the [earlier P8 workflow](../p8/README.md). Historical panel maps, manifests and renderers in the P8 package describe that earlier version. Use the revision 24 renderers for Figures 1 and 6. The S16 HTML report records the field-sensitivity study at its original stage of figure numbering. An anatomical explanation of the field effect remains a hypothesis.

The S19 operator is the archived 0.54.5rc3 implementation in `source/experiment_cluster_model.py`. The launcher supplies it with the unchanged supporting modules in this tag. It leaves the desktop application intact. The portable copy of `compare.py` requires explicit environment paths on lines 14–15. The original driver and exact checksums are deposited in the restricted data archive. The archived scope note in checks/S19.json describes the time of manuscript preparation, before this release.

S14 starts at measured object-level intensities. S19 starts at recorded per-field features and previously fitted classifiers. The TRAIN checks read back the reported candidate scores, admission decisions and selected methods. Reproduction here does not train models, run inference, remeasure fluorescence from CZI, or validate biological effects. LOCAL was already used for the biological series when FIXED100 was evaluated. The comparison is retrospective. The four sampling times do not form a replicated time series.
