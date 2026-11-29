# Third-party components

The MIT license at the repository root covers original COMPASS software. Each external distribution retains its own license and notices. The source archive contains the vendored Plotly.js asset and its [MIT notice](../czi_route/assets/PLOTLY_LICENSE.txt).

| Component | Use and license information |
| --- | --- |
| NumPy and SciPy | Numerical computation. Each ships BSD terms and notices for bundled libraries. |
| pandas | Tabular calculations for the manuscript update. The distribution includes its BSD licence and dependency notices. |
| Arial | The approved manuscript layout uses faces from a separately licensed operating-system installation. Only font identifiers and checksums are in the Dataset. |
| pypdf, ReportLab and scikit-learn | Optional editorial PDF assembly and historical Gaussian-mixture analysis. Consult the installed distributions for BSD terms and associated component notices. |
| Matplotlib and DejaVu fonts | Plot rendering. Preserve the Matplotlib license and the font notices in its distribution. |
| Pillow and tifffile | Image serialization. The pinned distributions declare MIT-CMU and BSD respectively. |
| aicspylibczi and libCZI | Reading acquired images. The Python distribution declares GPL-3.0-or-later. Retain the upstream notices for any binary redistribution. |
| PySide6 / Qt | Desktop GUI. Use the applicable LGPL, GPL or commercial terms for the Qt components in the installation. |
| PyTorch and Cellpose | CPU/GPU numerical runtime. Keep the distributions' license files and dependency notices with redistributed binaries. Model files have separate provenance and access conditions. |
| NVIDIA CUDA, driver and cuDNN | Installed runtime components governed by their NVIDIA distribution terms. |

The source distribution does not bundle the GPU runtime, CZI reader binaries or model weights. The Dataset catalog tracks the base and adapted weights by checksum. The archived historical desktop wheel is a separate research input.
