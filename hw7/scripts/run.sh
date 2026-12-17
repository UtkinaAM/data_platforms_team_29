#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
[[ $(id -un) == team29 ]]
umask 077
export PYTHONDONTWRITEBYTECODE=1
export SPT_NOENV=1
unset PYTHONHOME PYTHONPATH
export SUPERSET_HOME="$HOME/superset-hw7"
export SUPERSET_CONFIG_PATH="$script_dir/superset_config.py"
export FLASK_APP=superset
[[ ! -L $SUPERSET_HOME ]]
mkdir -p "$SUPERSET_HOME"
chmod 700 "$SUPERSET_HOME"
exec 9> "$SUPERSET_HOME/deploy.lock"
flock -n 9
python=''
for candidate in python3.12 python3.11 python3.10 python3; do
  if command -v "$candidate" >/dev/null && "$candidate" -c 'import sys; sys.exit(not ((3, 10) <= sys.version_info[:2] <= (3, 12)))'; then
    python=$candidate
    break
  fi
done
[[ -n $python ]]
"$python" "$script_dir/local_superset.py" stop
venv="$SUPERSET_HOME/venv"
if [[ ! -x $venv/bin/python ]] || ! "$venv/bin/python" -m pip --version >/dev/null 2>&1; then
  if ! "$python" -m venv "$venv"; then
    "$python" - "$SUPERSET_HOME" <<'PY'
from pathlib import Path
import subprocess
import sys
import urllib.request

home = Path(sys.argv[1])
archive = home / "virtualenv.pyz"
try:
    urllib.request.urlretrieve("https://bootstrap.pypa.io/virtualenv.pyz", archive)
    subprocess.run([sys.executable, str(archive), "--no-periodic-update", str(home / "venv")], check=True)
finally:
    archive.unlink(missing_ok=True)
PY
  fi
fi
if ! "$venv/bin/python" - <<'PY'
from importlib.metadata import PackageNotFoundError, version

packages = {"apache-superset": "6.1.0", "apache-superset-core": "0.1.0",
            "psycopg2-binary": "2.9.9", "gunicorn": "23.0.0", "numpy": "1.26.4", "rich": "13.9.4",
            "Flask": "2.3.3", "Flask-SQLAlchemy": "2.5.1", "Flask-AppBuilder": "5.0.2", "Flask-Caching": "2.3.1",
            "cachetools": "6.2.1"}
try:
    raise SystemExit(any(version(name) != expected for name, expected in packages.items()))
except PackageNotFoundError:
    raise SystemExit(1)
PY
then
  "$venv/bin/python" -m pip install --disable-pip-version-check \
    'apache-superset==6.1.0' 'apache-superset-core==0.1.0' \
    'psycopg2-binary==2.9.9' 'gunicorn==23.0.0' 'numpy==1.26.4' 'rich==13.9.4' \
    'Flask==2.3.3' 'Flask-SQLAlchemy==2.5.1' 'Flask-AppBuilder==5.0.2' 'Flask-Caching==2.3.1' 'cachetools==6.2.1'
fi
"$venv/bin/python" "$script_dir/local_superset.py" setup
"$venv/bin/python" "$script_dir/superset_api.py" run
