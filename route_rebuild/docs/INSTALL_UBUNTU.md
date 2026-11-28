# Install the COMPASS desktop application on Ubuntu

The desktop installation below uses Ubuntu 26.04 amd64 and CPython 3.12. Run the commands from the root of the downloaded COMPASS repository.

## Prepare a Python environment

If you have Python 3.12, create the environment with `python3.12 -m venv .venv`. On a system with a different default Python and an existing installation of uv, you can run `uv python install 3.12` followed by `uv venv --python 3.12 --seed .venv`.

## Install and open COMPASS

```sh
. .venv/bin/activate
python -m pip install './route_rebuild[gui]'
python -m pip check
compass --version
compass
```

The wheel contains the Russian and English Qt catalogs. The build compiles them from the translation sources when the checkout supplies only source catalogs. You can change the interface language using **Язык / Language**.

To explore a synthetic project, run `compass --demo ~/COMPASS-synthetic-demo` from an Ubuntu desktop session. Choose a new directory for the first run. After the images have been generated, reopen it with `compass --project ~/COMPASS-synthetic-demo`.

## Minimal Ubuntu installations

Use a graphical session with an X11 display or a Wayland session with XWayland. These system packages provide Qt's display, font and embedded document libraries on a minimal Ubuntu 26.04 image.

```sh
sudo apt-get update
sudo apt-get install ca-certificates fonts-dejavu-core libegl1 libgl1 \
  libfontconfig1 libglib2.0-0t64 libx11-xcb1 libxkbcommon-x11-0 \
  libxcb-cursor0 libxcb-icccm4 libxcb-keysyms1 libxcb-image0 \
  libxcb-render-util0 libxcb-shape0 libxcb-xinerama0 libxdamage1 libxcomposite1 \
  libxtst6 libgbm1 libnss3 libnspr4 libasound2t64 libcups2t64
```

The optional desktop dependencies include the Qt PDF viewer. You can check the binding in the active environment with `python -c 'from PySide6.QtPdfWidgets import QPdfView'`.

## Run the published tests

```sh
python -m pip install './route_rebuild[gui,test]'
QT_QPA_PLATFORM=offscreen python -m pytest -q route_rebuild/tests
```

To test a wheel installation, launch `compass` from the repository root or another directory outside `route_rebuild`. The `route_rebuild/run.sh` launcher also supports a package installed from that checkout. Research data and trained weights are supplied separately for their respective workflows.

## Automatic checks on GitHub

Pull requests targeting `main` and pushes to `main` start the **Ubuntu desktop** workflow. For a pull request, it verifies the checked-out merge revision before installing COMPASS in a fresh Python environment inside the official Ubuntu 26.04 amd64 image. It runs all published tests and reports failures and skips in the Actions summary.

On a separate virtual X11 display, the workflow starts the installed `compass --demo`, waits for the project window, closes it and reopens the same project with `compass --project`. It checks the project identity and its six synthetic scenes and eighteen channel tasks. The test data are generated inside the job.

The check to select in GitHub branch protection is **Clean install, tests and synthetic GUI**, provided by **GitHub Actions**. A new commit on the pull request starts a new check.
