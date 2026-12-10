# COMPASS → MARIA: anatomical scene selection transfer (AQ03)

Implementation of the COMPASS writer and local readback in anatomical scene
QC roadmap 1.1, §§3, 4.1(5), 5.1 and 8.2. This document is the handoff
contract for the independent MARIA importer (AQ04). It does not mark that
importer, an anatomical selection, geometry or science as accepted.

## User route

Open **Experiment → Projects → QC and project summary → Anatomical scene
QC**, restore a confirmed revision, and choose **Transfer to MARIA**.
The same dialog is available from a committed Analysis report, where the
ordinary /1 export remains selectable. The choice is explicit; the current
report is not silently edited or replaced.

Choose the full package or a compact scene revision; select a new ZIP path
and budget, and check the basis and size. The preview shows the full roster,
the original membership, decision, effective membership, reason, geometry
request, source report, estimate, and available disk. Compact export also
requires the exact previously accepted full ZIP and the operator's explicit
declaration about its acceptance. A missing base is `WAIT_BASE_PACKAGE`.
A missing original committed numerical report is `WAIT_BASELINE_REPORT`;
the operator may create it from the already accepted Analysis measurements
without a new segmentation run. The output is a local ZIP; export does not
send it or modify any MARIA project. A saved ZIP can be opened for verification
without project data; a compact revision needs its exact base for final
verification. RU/EN presentation does not alter the archive identifiers.

## Envelopes and entry points

| Format | Manifest | Commit marker | Interpretation |
|---|---|---|---|
| `compass.maria-package/1` | `maria-package.json` | `maria-package-commit.json` (schema `compass.maria-package-commit/1`) | Previous writer, same data and QC semantics. No anatomical overlay. |
| `compass.maria-package/2` | `maria-package.json` | `maria-package-commit.json` (schema `compass.maria-package-commit/2`) | Exact committed Analysis/mask data closure plus versioned anatomical overlay. |
| `compass.maria-scene-selection/1` | `maria-scene-selection.json` | `maria-scene-selection-commit.json` (schema `compass.maria-scene-selection-commit/1`) | New overlay only, bound to the exact previously accepted /1 or /2 archive. No repeat of masks, RAW or numerical report. |

The manifest's sealed ID uses the existing Analysis canonical JSON identity
(without the ID field). Every listed member has a SHA-256, size in bytes and
role; new formats also have an explicit media type. The commit marker binds
the SHA-256 of the **exact manifest bytes**. No unlisted or missing members
are allowed. The ZIP's own SHA-256 is returned in the readback receipt.
Archive validation uses portable relative paths, member/byte limits, rejects
nonregular members and closes the manifest. The writer publishes only after
streamed verification and fresh source checks, without overwriting an
existing destination. No extraction is necessary.

Reference implementation `czi_route.analysis_maria_transfer`:
`catalogue(root=…, report_path=…)`, `preflight(root, selection_id, …)`,
`create_baseline_report(root, selection_id)`,
`export_transfer(root, selection_id, destination, …)`, and
`verify_transfer(path, base_path=…)`. The legacy API
`analysis_maria_package.export_package/verify_package` is retained.
An old /1 reader must reject the /2 schema; it must not silently ignore the
overlay.

## Data and membership invariants

The original Analysis report and commit (in `analysis/`) retain their exact
bytes, including historical source metadata. The full package retains
the complete selected generation's accepted masks, including any excluded
scenes, their original IDs, grid, support, mask unit/index commits,
preparation and release references; no image-processing parameters or
segmentation are changed. Other generations in the original report remain
labelled as such. The reader verifies the original report's sealed plan,
ledger, technical cohort, coverage and exact mask sources. Real sources
require an unambiguous CZI SHA and complete native scene selector; no
fabricated correspondence is used for a missing address.

Let R be the expected scene roster; B the pinned original cohort, A the
new explicitly confirmed exclusions. The selection contains the complete
row roster and uses
`R_sel = B \ A`, `E_eff = (R \ B) ∪ A`. A keep decision cannot reverse an
exclusion in B. The selected diagnostic channel is **not** the affected
channel: whole-scene membership applies to all available channels; the
scientific summary conserves per-channel anchor count and observed CORE
volume independently. The existing `analysis_included` on units remains
the original technical cohort; `anatomical_included` is separate.
`qc_comparison` in /2, when applicable, is the separately typed technical
`compass.analysis-qc-comparison/2`, retaining AF488 priority, original
technical decisions and both committed reports. An anatomical NeuN or DAPI
revision is never written into that field.

`anatomical_selection` is a sealed
`compass.maria-anatomical-overlay/1`: it pins the original source selection,
profile, scope, queue, baseline, evidence IDs, the portable documents,
crosswalk, and typed bindings. It includes the complete effective membership,
geometry-request subset, approval state, target and explicit
`ANATOMY_UNVERIFIED`. It is not a qualified anatomical boundary.
Each referenced `compass.maria-anatomical-document/1` stores the original
source schema, ID, SHA and encoding, and a **separately sealed portable value**.
This distinction is required: removing a local binding path changes the
canonical ID. Never substitute a portable ID for the origin selection ID, or
treat source IDs without validation as a trusted result. The portable queue
and accounting, evidence, decision/view proofs, and full selection/summary
are rechecked and recomposed by the local verifier. A verified original
report that was missing at selection time is attached using
`compass.maria-anatomical-baseline-report/1`, with the exact same plan,
cohort and unit-ledger revision; the original selection is not overwritten.

The sealed `compass.maria-scene-crosswalk/1` pins the project, generation,
roster, exact source revision, and data closure. For each scene it contains
its source identity, each unit's target, original source unit key, exact
mask/commit/support and physical grid/release provenance. It deliberately
has `WAIT_MARIA_MAPPING` — mapping to a brain UUID or MARIA geometry
(e.g. G) is not established here. Synthetic addresses are labelled synthetic.
For the admitted base the verifier rereads the mask/support geometries,
retains source IDs, checks original intersection counts and observation
volume, and independently reconciles the per-channel anchor counts/volume
and diagnostic object geometry with the accountant. An external RAW
reference is not new access to RAW or a new photometry measurement.

## Typed evidence and compact base

The sealed `compass.maria-anatomical-bindings/1` registry stores entries
keyed by the identity of role, SHA-256, byte count and media type. Portable
file bindings use `binding/<id>`, rather than absolute external paths.

* `PACKAGE_MEMBER`: exact member path/hash/size, or the canonical embedded
  `source_plan` or `cohort` in the exact report.
* `BASE_PACKAGE_REFERENCE`: same reference in the exact base; deferred
  while the base is unavailable.
* `EXTERNAL_REFERENCE`: SHA/size/role/type only, no file path and
  `recheck=NOT_AVAILABLE`. This is not a failed zero or a re-evaluation.

Existing members are reused by type, role and content; per-unit membership
is still independently checked. Only explicitly typed path-free diagnostic
JSON may be added as evidence. New /2 does not add RAW, W, GT, logits or weights through a misleading
evidence filename. Previously committed Analysis P16 fields, if already
embedded, retain their exact `qc_diagnostics/<unit>/cellprob.npy` bytes
and typed role. Each is bound to its original diagnostic manifest,
commit and unit; no extra logits are packaged as evidence. Original CZI bytes can
be included only with the explicit RAW option and exact registered original
CZI reference. Compact transfer never includes image or mask payloads.
The historical writer/reader /1 contract is preserved, including its
legacy evidence convention; it is not the new typed /2 policy.

A delta contains `compass.maria-accepted-base-reference/1`: exact archive
size and SHA-256, schema, manifest ID, data-closure ID, project/plan IDs,
report ID and SHA, original cohort and source revision. The delta has its
generation/roster and crosswalk separately. Both a changed ZIP containing
otherwise identical data and a different mask generation are rejected.
Local verification without the base checks the delta structure but
returns `WAIT_BASE_PACKAGE`, not a full success. With the exact base it
returns `VERIFIED_DELTA_BASE_MATCHED`; the full /2 result is `VERIFIED_FULL`.
The operator declaration is **not** proof of prior MARIA acceptance.

## Consumer boundary

New local checks report `WAIT_CONSUMER_AQ04`. MARIA must verify the
complete source roster and exact accepted base, record immutable upstream
decisions, reconcile every scene with its own registration, reject
ambiguous/missing mandatory mappings, and keep unmapped/outside scenes
visible. It must not activate geometry on import. A geometry request is
a proposed subset of whole-scene exclusions, not a geometry operation or
automatic removal. Calculation-only and explicit geometry modes, their
denominators and reconstruction, are the next roadmap stages. Existing
legacy AF488 cohort meaning, old Analysis reports and experiment bindings
are not changed by AQ03.

Engineering validation and independent scientific/anatomical qualification
remain distinct. Public examples and tests use only synthetic data.
