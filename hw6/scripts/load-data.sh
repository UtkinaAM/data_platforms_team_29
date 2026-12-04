#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
source_csv=/srv/gpfdist/taxi_small.csv
team_dir=/srv/gpfdist/team29
team_csv=$team_dir/taxi_small.csv

prepare() {
  [[ $(id -un) == team29 ]]
  export PGCONNECT_TIMEOUT=10
  psql=(psql -X -U team29 -d idp -v ON_ERROR_STOP=1 -P pager=off)
  if ! command -v psql >/dev/null || ! "${psql[@]}" -w -c 'SELECT 1;' >/dev/null 2>&1; then
    set +u
    source /usr/cloudberry-db/cloudberry-env.sh
    set -u
    psql=(psql -X -h team-05-nn -U team29 -d idp -v ON_ERROR_STOP=1 -P pager=off)
  fi
  "${psql[@]}" <<'SQL'
SELECT current_user, current_database(), version();
SELECT current_user = 'team29' AND current_database() = 'idp'
       AND has_schema_privilege(current_user, 'team29', 'USAGE')
       AND has_schema_privilege(current_user, 'team29', 'CREATE') AS connection_ok \gset
\if :connection_ok
\else
  SELECT 1 / 0;
\endif
SQL
  [[ -r $source_csv && ! -L $team_dir && ! -L $team_csv ]]
  mkdir -p -m 755 "$team_dir"
  exec 9< "$team_dir"
  flock -n 9
  work_dir=$(mktemp -d)
  trap 'rm -rf -- "$work_dir"' EXIT
}

inspect_data() {
  "${psql[@]}" -At -c "SELECT COALESCE(json_agg(column_name ORDER BY ordinal_position), '[]'::json) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'taxi_zones';" > "$work_dir/zones.json"
  python3 - "$source_csv" "$work_dir/zones.json" "$work_dir/settings.sql" <<'PY'
import csv
import json
import re
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

source, zones_path, settings_path = map(Path, sys.argv[1:])
zones = json.loads(zones_path.read_text())

def normalized(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())

def choose(columns, aliases, label):
    matches = [name for name in columns if normalized(name) in aliases]
    if len(matches) != 1:
        raise SystemExit(f"Не найден однозначный столбец {label}: {columns}")
    return matches[0]

def identifier(name):
    return '"' + name.replace('"', '""') + '"'

with source.open(encoding="utf-8-sig", newline="") as file:
    dialect = csv.Sniffer().sniff(file.read(65536), delimiters=",;\t|")
    file.seek(0)
    if dialect.quotechar != '"' or dialect.escapechar is not None:
        raise SystemExit("Ожидается CSV с двойными кавычками")
    reader = csv.reader(file, dialect, strict=True)
    columns = next(reader)
    if any(not name or len(name.encode()) > 63 or any(c in name for c in "\r\n\\") for name in columns):
        raise SystemExit("Некорректный заголовок CSV")
    if len(set(columns)) != len(columns) or "team29_trip_id" in columns:
        raise SystemExit("Повторяющиеся или занятые имена столбцов CSV")
    pickup = choose(columns, {"tpeppickupdatetime", "lpeppickupdatetime", "pickupdatetime", "pickuptimestamp", "pickupdate", "pickupat"}, "даты поездки")
    location = choose(columns, {"pulocationid", "pickuplocationid", "pickupzoneid"}, "района посадки")
    distance = choose(columns, {"tripdistance", "distance"}, "дистанции")
    amount = choose(columns, {"totalamount", "totalfare", "totalcost", "amountcents"}, "полной стоимости")
    zone_id = choose(zones, {"locationid", "zoneid", "id"}, "ID из public.taxi_zones")
    zone_name = choose(zones, {"zone", "zonename", "taxizone", "name"}, "названия из public.taxi_zones")
    positions = {name: columns.index(name) for name in (pickup, location, distance, amount)}
    rows = 0
    for row in reader:
        if not row:
            continue
        rows += 1
        if len(row) != len(columns):
            raise SystemExit(f"Неверное число полей в записи {rows}")
        datetime.fromisoformat(row[positions[pickup]].strip())
        for name in (location, distance, amount):
            value = row[positions[name]].strip()
            if not value:
                continue
            number = Decimal(value)
            if not number.is_finite():
                raise SystemExit(f"Некорректное число в записи {rows}: {name}")
            if name == location and (number != number.to_integral_value() or not -2147483648 <= number <= 2147483647):
                raise SystemExit(f"Некорректный ID района в записи {rows}")
    if rows != 100000:
        raise SystemExit(f"Ожидалось 100000 записей CSV, получено {rows}")

types = {pickup: "timestamp", location: "numeric::integer", distance: "numeric", amount: "numeric"}
expressions = []
for name in columns:
    column = identifier(name)
    value = f"NULLIF(btrim({column}), '')::{types[name]}" if name in types else column
    expressions.append(f"{value} AS {column}")
settings = {
    "external_columns": ", ".join(f"{identifier(name)} text" for name in columns),
    "taxi_columns": ", ".join(expressions),
    "delimiter": dialect.delimiter,
    "expected_rows": str(rows),
    "source_bytes": str(source.stat().st_size),
    "pickup_column": pickup,
    "location_column": location,
    "distance_column": distance,
    "amount_column": amount,
    "amount_divisor": "100" if normalized(amount) == "amountcents" else "1",
    "zone_id": zone_id,
    "zone_name": zone_name,
}
with settings_path.open("w") as file:
    for name, value in settings.items():
        value = value.replace("\\", "\\\\").replace("'", "\\'").replace("\t", "\\t")
        file.write(f"\\set {name} '{value}'\n")
print(json.dumps({"csv_columns": columns, "csv_rows": rows, "csv_bytes": source.stat().st_size,
                  "taxi_zones_columns": zones, "selected_columns": dict(pickup=pickup, location=location,
                  distance=distance, amount=amount, zone_id=zone_id, zone_name=zone_name)}, ensure_ascii=False, indent=2))
PY
}

load_data() {
  prepare
  inspect_data
  trap 'rm -f -- "$team_csv"; rm -rf -- "$work_dir"' EXIT
  cp -- "$source_csv" "$team_csv"
  chmod 644 "$team_csv"
  cmp -- "$source_csv" "$team_csv"
  "${psql[@]}" -v 'gpfdist_url=gpfdist://team-05-en:8081/team29/taxi_small.csv' \
    -f "$work_dir/settings.sql" -f "$script_dir/load.sql"
  rm -f -- "$team_csv"
  [[ ! -e $team_csv && ! -L $team_csv && -r $source_csv ]]
  "${psql[@]}" <<'SQL'
SELECT to_regclass('team29.team29_ext') IS NULL AS external_table_removed \gset
\if :external_table_removed
\else
  SELECT 1 / 0;
\endif
SELECT :'external_table_removed'::boolean AS external_table_removed;
SQL
  python3 - "$team_csv" "$source_csv" <<'PY'
import json
import sys
from pathlib import Path

print(json.dumps({"team_csv_removed": not Path(sys.argv[1]).exists(),
                  "source_csv_exists": Path(sys.argv[2]).is_file()}))
PY
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
  load_data
fi
