#!/usr/bin/env bash
set -euo pipefail
route_directory="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ -x "$route_directory/.venv/bin/python" ]]; then
  route_python="$route_directory/.venv/bin/python"
elif [[ -x "$route_directory/.venv-macos/bin/python" ]]; then
  route_python="$route_directory/.venv-macos/bin/python"
elif [[ -x "$route_directory/../.venv/bin/python" ]]; then
  route_python="$route_directory/../.venv/bin/python"
elif [[ -z "${CZI_ROUTE_PYTHON:-}" && -n "${VIRTUAL_ENV:-}" && -x "$VIRTUAL_ENV/bin/python" ]]; then
  route_python="$VIRTUAL_ENV/bin/python"
else
  route_python="${CZI_ROUTE_PYTHON:-python3.12}"
fi
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
if [[ ! -f "$route_directory/czi_route/translations/compass_en.qm" || ! -f "$route_directory/czi_route/translations/compass_ru.qm" ]]; then
  # An ordinary source install keeps generated catalogs in the installed wheel.
  # Match that installation to this checkout before starting it.
  unset PYTHONPATH
  if ! "$route_python" -P - "$route_directory" <<'PY'
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from urllib.parse import unquote, urlsplit
import json
import sys

try:
    installed = distribution("czi-route-rebuild")
except PackageNotFoundError:
    sys.exit(1)
origin = json.loads(installed.read_text("direct_url.json") or "{}")
url = urlsplit(origin.get("url", ""))
catalogs = installed.locate_file("czi_route/translations")
matches = ("dir_info" in origin and url.scheme == "file" and not url.netloc
           and Path(unquote(url.path)).resolve() == Path(sys.argv[1]).resolve())
sys.exit(0 if matches and all((catalogs / f"compass_{lang}.qm").is_file() for lang in ("ru", "en")) else 1)
PY
  then
    printf 'Install this checkout in the active environment first:\n  "%s" -m pip install "%s[gui]"\n' "$route_python" "$route_directory" >&2
    exit 1
  fi
  exec "$route_python" -P -B -m czi_route "$@"
fi
export PYTHONPATH="$route_directory"
exec "$route_python" -B -m czi_route "$@"
