# Measurement conventions

Each project represents one biological specimen. Each CZI scene has an acquired Z range and physical voxel geometry. The application tracks native RAW, the prepared model input W and the display image independently. Fluorescence measurements use native RAW and its acquisition mode.

## Segmentation and evaluation

Image preparation and role selection are recorded before fitting. TRAIN supplies labels for fitting and method selection. CHECK measures a frozen combination of model, preprocessing, mask assembly and evaluation region. Among the reported quantities are the object matching scores at IoU 0.50 and 0.75, signed count error, split/merge events and the error of the final physical measurement. Processing choices and scores have separate provenance.

## Densities and support

For a count of anchors N in a measured support V expressed in cubic micrometres, density in objects per cubic millimetre is `10^9 × N / V`. The pooled density is `10^9 × sum(N) / sum(V)` over the same eligible fields. Each mask-overlap fraction has an explicit direction and denominator. Observed counts and modelled values projected to a 40 µm section have separate labels and assumptions. Unknown support and a measured empty field have distinct states.

## Photometry, clusters and comparisons

Record the native acquisition mode with each intensity. Comparing absolute amplitudes across specimens requires calibration. A cluster summary exposes the number assigned, its fraction of assigned and eligible objects, and its density on measured support. Comparisons identify donor, recipient, marker, selection and scientific eligibility. Fields and cells are nested observations within a specimen.

The implementation and machine-readable method definitions are in [the application package](../route_rebuild/czi_route/) and [the protocol directory](../route_rebuild/czi_route/spec/). [Synthetic geometry tests](../route_rebuild/tests/test_article_domains.py) construct labels and volumes in memory.

