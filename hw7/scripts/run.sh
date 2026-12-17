#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -un) == team29 ]]
umask 077
export PYTHONDONTWRITEBYTECODE=1
unset PYTHONHOME PYTHONPATH
export SUPERSET_HOME="$HOME/superset-hw7"
"$SUPERSET_HOME/venv/bin/python" "$script_dir/superset_api.py" run
