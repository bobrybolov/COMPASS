# Reproducing the COMPASS manuscript

The Software contains the operators used for the manuscript and a verifier for the paired Dataset. The Dataset supplies anonymization-independent specimen identifiers, scalar bindings, morphology and photometry records, archived predictions, acquisition information, and the example image and weights. Keep the two packages separate. Each private release passport records the exact Software commit, hashes, and the required Dataset revision.

## Tables and panels

Use the plotting environment separately from the desktop/GPU installation. From the root of this checkout, install the pinned analysis packages in Python 3.10 (reference interpreter 3.10.11). Original export figures use Matplotlib’s bundled DejaVu fonts. The approved manuscript layouts use Arial and DejaVu. The Dataset records the exact font checksums and font-engine version. Provide a licensed installation of those Arial faces for byte-exact rendering. The print exporter embeds the registered font families in a fixed order across installation directories.

```sh
python3.10 -m venv .venv-paper
.venv-paper/bin/python -m pip install -r route_rebuild/requirements-paper-figures.lock
.venv-paper/bin/python route_rebuild/tools/paper_reproduction/replay.py \
  --dataset /path/to/Dataset --output /path/to/new-figure5 --target figure5
.venv-paper/bin/python route_rebuild/tools/paper_reproduction/replay.py \
  --dataset /path/to/Dataset --output /path/to/new-report --target article
```

Use a new output directory for each invocation. The first command reconstructs the whole-soma and radial TH summaries from the NeuN object tables. Comparisons pair objects at identical acquired Z depth within a field, then weight depths, fields within each CZI, and CZIs within each animal equally. The image operator selects the example pair by shared acquired planes and volume, reads the original CZI and masks, and renders both crops on a common field intensity scale. The descriptive locator in the example record preserves the historical source name. Input verification uses its content digest at the current location.

Both commands export the approved manuscript plates to `06_figures/style_a` and their print PDFs to `build/style_a`. The article command also reconstructs paired CHECK counts and signal strata from matched objects and per-field records, recomputes profile representation from object assignments, physical morphology from per-field object records, and the DAPI shape/brightness comparison. Renderers cross-check registered field and object denominators before drawing the six main figures and the supplementary figures. The private manuscript manifest identifies measured inputs, regenerated outputs, and the source of each supporting table. Stage output includes figures under `06_figures/export`, PDFs under `build`, tables under `07_tables/data` and a verified `replay.json`. The verifier checks literal output digests. For a different OS, font engine or numerical environment, a drawing mismatch must be investigated before claiming exact replay.

## One acquired scene

Use the historical COMPASS numerical distribution identified by the Dataset passport, the corresponding GPU environment lock, the pinned Cellpose base weights, the selected channel weights and an independently qualified GPU execution profile. The portable source release has a distinct identity. The verifier checks the numerical runtime identity and the inference protocol against the archive. On a new host run the standard base and acquired-XY COMPASS preflights with the machine's actual GPU UUID, driver, runtime lock and local paths. The qualification applies to the current machine boot. For the prescribed profile the environment uses Ubuntu 26.04, Python 3.12, NVIDIA A10, float32, one tile per batch, and deterministic CUDA execution.

```sh
python -m czi_route.server.preflight --workspace "$QUALIFICATION" --profile "$PROFILE_ID" \
  --checkpoint "$BASE_WEIGHTS" --qualify
python -m czi_route.server.xy_preflight --workspace "$QUALIFICATION" --profile "$PROFILE_JSON" \
  --checkpoint "$BASE_WEIGHTS"
python route_rebuild/tools/paper_reproduction/replay_scene.py \
  --descriptor "$DATASET/scene/scene.json" --profile "$PROFILE_JSON" \
  --qualification "$QUALIFICATION" --output /path/to/new-scene
```

The first preflight reads `profiles.json` in the qualification directory. Set the profile's Python and lock paths to the local qualified installation. The Dataset includes the example configuration and reference output. The scene verifier reads the requested CZI series, channel and acquired planes, checks the normalized array, runs new XY inference and G0 assembly, and compares every voxel and ID to the registered masks. It checks per-label native-signal sums, common-frame counts, physical volume and archived CHECK metrics. Inspect `native-objects.csv`, `masks.npz` and `result.json`. Signal is in native detector ADU and volume in cubic micrometres. The specimen in the photometry micrograph and the verification scene have separate scene selectors.

## Interpretation and access

The Dataset passport preserves per-channel model/build history, including the historical project measurements and the later paired comparisons. The software release version identifies this reproduction toolkit. It does not assign a new desktop version to archived results. The historical CHECK references are model-assisted. Independent accuracy requires the separate blinded V03 protocol and its adjudicated reference.

The source is licensed under MIT. The owner makes separate access decisions for the Dataset and research weights. See the [component notices](THIRD_PARTY_PAPER.md) and [citation metadata](../../CITATION.cff).
