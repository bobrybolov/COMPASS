#!/usr/bin/env bash
set -euo pipefail
route_directory="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [[ -x "$route_directory/.venv/bin/python" ]]; then
  route_python="$route_directory/.venv/bin/python"
elif [[ -x "$route_directory/.venv-macos/bin/python" ]]; then
  route_python="$route_directory/.venv-macos/bin/python"
else
  route_python="${CZI_ROUTE_PYTHON:-python3.12}"
fi
export PYTHONPATH="$route_directory"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
exec "$route_python" -B -m czi_route "$@"
