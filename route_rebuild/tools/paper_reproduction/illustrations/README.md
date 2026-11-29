# Reproducing the manuscript illustrations

This companion extends the frozen numerical reproduction release with the graphical abstract and the Methods workflow diagram. Extract the illustration source ZIP alongside the primary COMPASS source ZIP so that this directory sits next to `operators/` and `current_operators/`. Install the dependencies from `route_rebuild/requirements-paper-edition.lock` and the recorded licensed fonts.

Extract the base Dataset, current manuscript update and author artwork archive. Place the named native CZI and the study mask ZIP in the deposits directory. The artwork package identifies the acquisition, scene, selectors, three mask hashes, display transform and exact measurement table rows for the example.

```sh
python route_rebuild/tools/paper_reproduction/illustrations/replay_illustrations.py \
  --dataset /path/to/Dataset --edition /path/to/current-manuscript \
  --artwork /path/to/author-materials --deposits /path/to/downloads \
  --output /path/to/new-illustration-replay
```

The replay verifies the complete CZI, registered field records, support and three instance masks. It checks every pixel of the native three-channel crop and recalculates the graphical abstract in both languages. SVG and PDF comparisons ignore only their export timestamps. The PNG comparison checks every rendered pixel. The two workflow SVGs must be byte-identical. The author package contains the original print PDFs and PNGs of the diagram and the signed gallery catalogue. The programme writes its verification receipt after the comparisons have succeeded.
