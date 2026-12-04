#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
source "$script_dir/load-data.sh"
prepare
inspect_data
"${psql[@]}" -f "$work_dir/settings.sql" -f "$script_dir/analytics.sql"
