import fcntl
import getpass
import hashlib
import http.client
import http.cookiejar
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
import warnings
from decimal import Decimal, InvalidOperation
from pathlib import Path

from queries import CHARTS, DATASETS, TABLES

MARKER = "team29-hw7-user29"
DASHBOARD = "team29_user29"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def emit(value):
    print(json.dumps(value, ensure_ascii=False))


def unpack(value):
    return json.loads(value) if isinstance(value, str) else value


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        raise RuntimeError("API перенаправляет запрос. Укажите конечный SUPERSET_URL.")


class APIError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def dataset_uuid(key):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{MARKER}/team29_hw7_{key}"))


class Superset:
    def __init__(self):
        from local_superset import HOME, cloudberry_connection

        self.url = os.environ.get("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
        url = urllib.parse.urlsplit(self.url)
        require(url.scheme in {"http", "https"} and url.hostname and not url.username
                and not url.password and not url.query and not url.fragment, "Некорректный SUPERSET_URL")
        self.timeout = int(os.environ.get("SUPERSET_HTTP_TIMEOUT", "600"))
        require(self.timeout > 0, "SUPERSET_HTTP_TIMEOUT должен быть положительным")
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), NoRedirect())
        self.token = ""
        self.csrf = ""
        if not (HOME / "connection.json").is_file():
            require(not HOME.is_symlink(), "Каталог подключения не должен быть ссылкой")
            HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
            HOME.chmod(0o700)
            cloudberry_connection()
        uri = json.loads((HOME / "connection.json").read_text())["sqlalchemy_uri"]
        self.sqlalchemy_uri = uri
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                password = getpass.getpass("Пароль student в общем Superset: ")
        except (getpass.GetPassWarning, EOFError):
            raise RuntimeError("Для ввода пароля нужен терминал: используйте ssh -t") from None
        require(password, "Пустой пароль Superset")
        self.secrets = {password, uri, os.environ.get("PGPASSWORD", "")}
        login = self.request("POST", "security/login", {
            "username": "student", "password": password, "provider": "db", "refresh": False,
        })
        self.token = login["access_token"]
        self.secrets.add(self.token)
        self.csrf = self.request("GET", "security/csrf_token/")["result"]
        self.secrets.add(self.csrf)
        self.user_id = int(self.request("GET", "me/")["result"]["id"])
        self.database_id = self.database()

    def database(self):
        databases = sorted(self.list("database"), key=lambda row: (
            row["database_name"].lower() != "idp", row["id"]))
        for database in databases:
            if database.get("backend") not in {"postgresql", "greenplum", "cloudberry"}:
                continue
            try:
                result = self.request("GET", f"database/{database['id']}/tables/", query={"schema_name": "team29"})
            except APIError as error:
                if error.status in {403, 404}:
                    continue
                raise
            if {"team29_taxi", "team29_daily"} <= {row["value"] for row in result["result"]}:
                emit({"superset_database": database["database_name"], "database_id": database["id"]})
                return database["id"]
        raise RuntimeError("Не найдено доступное подключение Cloudberry с таблицами team29_taxi и team29_daily")

    def error_reason(self, value, limit=1200):
        fields = ("message", "msg", "error", "errors", "errorMessage")

        def messages(item):
            if isinstance(item, dict):
                keys = [key for key in fields if item.get(key)]
                if keys:
                    return "; ".join(messages(item[key]) for key in keys)
                return "; ".join(f"{key}: {messages(detail)}" for key, detail in item.items()
                                 if not re.search(r"password|passwd|secret|token|authorization|cookie|extra|stacktrace", key, re.I))
            if isinstance(item, list):
                return "; ".join(messages(detail) for detail in item)
            return str(item) if item is not None else ""

        if isinstance(value, dict):
            parts = [messages(value[key]) for key in fields if value.get(key)]
            if isinstance(value.get("query"), dict) and value["query"].get("errorMessage"):
                parts.append(messages(value["query"]["errorMessage"]))
            reason = "; ".join(parts)
        else:
            reason = messages(value)
        for secret in sorted(self.secrets, key=len, reverse=True):
            if secret:
                for variant in (secret, urllib.parse.quote(secret, safe=""),
                                urllib.parse.quote_plus(secret), json.dumps(secret)[1:-1]):
                    reason = reason.replace(variant, "[скрыто]")
        reason = re.sub(r"(?i)([a-z][a-z0-9+.-]*://)[^\s/]+@", r"\1[скрыто]@", reason)
        reason = re.sub(r"(?i)\bBearer\s+[^\s,;\"'<>]+", "Bearer [скрыто]", reason)
        reason = re.sub(r"(?i)([\"']?(?:password|passwd|pwd|secret|(?:access[_-]?|refresh[_-]?|csrf[_-]?)?token|authorization|cookie|api[_-]?key)[\"']?\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\n,;]+)",
                        r"\1[скрыто]", reason)
        reason = re.sub(r"[\x00-\x1f\x7f]", " ", reason).strip()
        reason = reason or "Причина не указана в ответе API"
        return reason if limit is None else reason[:limit]

    def request(self, method, path, payload=None, query=None):
        url = f"{self.url}/api/v1/{path}"
        if query is not None:
            url += "?" + urllib.parse.urlencode({"q": json.dumps(query)})
        headers = {"Accept": "application/json", "Referer": self.url + "/"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if self.csrf:
            headers["X-CSRFToken"] = self.csrf
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode()
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            try:
                detail = json.loads(error.read(65536))
            except (ValueError, OSError):
                detail = error.reason
            reason = self.error_reason(detail)
            raise APIError(error.code, f"Superset: {method} {path}: HTTP {error.code}: {reason}") from None
        except TimeoutError:
            raise RuntimeError(f"Superset: {method} {path}: истекло время ожидания HTTP-ответа") from None
        except (OSError, http.client.HTTPException) as error:
            reason = self.error_reason(str(getattr(error, "reason", error)))
            raise RuntimeError(f"Superset: {method} {path}: {reason}\n"
                               f"Недоступен общий Superset {self.url}; журнал сервиса доступен администратору") from None
        except json.JSONDecodeError:
            raise RuntimeError(f"Superset: {method} {path}: сервер вернул некорректный JSON") from None

    def list(self, resource, filters=None):
        page = 0
        rows = []
        while True:
            response = self.request("GET", resource + "/", query={
                "page": page, "page_size": 100, "filters": filters or [],
            })
            batch = response["result"]
            rows.extend(batch)
            if len(rows) >= response["count"]:
                return rows
            require(batch, f"Неполный список {resource}")
            page += 1

    def find(self, resource, field, value):
        matches = self.list(resource, [{"col": field, "opr": "eq", "value": value}])
        require(len(matches) <= 1, f"Найдено несколько объектов {resource}: {value}")
        if matches:
            result = self.request("GET", f"{resource}/{matches[0]['id']}")["result"]
            return {**matches[0], **result}
        return None

    def sql(self, sql):
        from sqlalchemy import create_engine, text
        from sqlalchemy.exc import SQLAlchemyError

        engine = create_engine(self.sqlalchemy_uri, hide_parameters=True)
        try:
            with engine.connect() as connection:
                connection = connection.execution_options(postgresql_readonly=True)
                with connection.begin():
                    return [dict(row) for row in connection.execute(text(sql)).mappings()]
        except SQLAlchemyError as error:
            raise RuntimeError("Cloudberry: " + self.error_reason(str(error))) from None
        finally:
            engine.dispose()


def source_check(api):
    identity = api.sql("SELECT current_user AS db_user, current_database() AS database, version() AS version")
    require(len(identity) == 1 and identity[0]["database"] == "idp"
            and "cloudberry" in identity[0]["version"].lower(),
            "Выбрано другое подключение: требуется Apache Cloudberry, база idp")
    emit(identity[0])
    required = {
        ("team29", "team29_taxi"): {"pickup_at", "pickup_zone_id", "amount_cents", "trip_distance"},
        ("team29", "team29_daily"): {"trip_date", "trips", "revenue", "average_distance"},
        ("public", "taxi_zones"): {"location_id", "zone"},
    }
    columns = api.sql("""SELECT table_schema, table_name, column_name
FROM information_schema.columns
WHERE (table_schema = 'team29' AND table_name IN ('team29_taxi', 'team29_daily'))
   OR (table_schema = 'public' AND table_name = 'taxi_zones')""")
    for (schema, table), names in required.items():
        present = {row["column_name"] for row in columns
                   if row["table_schema"] == schema and row["table_name"] == table}
        require(names <= present, f"Не найдены столбцы {schema}.{table}: {sorted(names - present)}")


def ownership(api, item, name):
    require({int(owner["id"]) for owner in item.get("owners", [])} == {api.user_id},
            f"Другой владелец объекта {name}; изменения остановлены")


def table_report(api):
    segment_ids = [int(row["segment_id"]) for row in api.sql("""SELECT content AS segment_id
FROM pg_catalog.gp_segment_configuration WHERE role = 'p' AND content >= 0 ORDER BY content""")]
    require(segment_ids, "Не найдены сегменты Cloudberry")
    sizes = api.sql("""SELECT s.sotdschemaname AS schema_name, s.sotdtablename AS table_name,
       s.sotdsize + s.sotdtoastsize + s.sotdadditionalsize AS bytes,
       pg_size_pretty(s.sotdsize + s.sotdtoastsize + s.sotdadditionalsize) AS size,
       p.policytype, p.numsegments
FROM gp_toolkit.gp_size_of_table_disk AS s
JOIN pg_catalog.gp_distribution_policy AS p ON p.localoid = s.sotdoid
WHERE (s.sotdschemaname = 'team29' AND s.sotdtablename IN ('team29_taxi', 'team29_daily'))
   OR (s.sotdschemaname = 'public' AND s.sotdtablename = 'taxi_zones')""")
    total_bytes = 0
    for schema, table in TABLES:
        name = f"{schema}.{table}"
        metadata = [row for row in sizes if row["schema_name"] == schema and row["table_name"] == table]
        require(len(metadata) == 1, f"Не получены размер и политика распределения {name}")
        metadata = metadata[0]
        rows = int(api.sql(f"SELECT count(*) AS rows FROM {name}")[0]["rows"])
        require(metadata["policytype"] in {"p", "r"}, f"Неизвестная политика распределения {name}")
        if metadata["policytype"] == "r":
            require(int(metadata["numsegments"]) == len(segment_ids), f"Неожиданное число реплик {name}")
            distribution = [{"segment_id": segment_id, "rows": rows} for segment_id in segment_ids]
            basis = "replicated_policy: полная копия на каждом сегменте"
        else:
            counts = api.sql(f"""SELECT gp_segment_id AS segment_id, count(*) AS rows
FROM {name} GROUP BY gp_segment_id ORDER BY gp_segment_id""")
            counts = {int(row["segment_id"]): int(row["rows"]) for row in counts}
            require(set(counts) <= set(segment_ids) and all(count >= 0 for count in counts.values())
                    and sum(counts.values()) == rows,
                    f"Количество строк по сегментам не совпало с COUNT(*) для {name}")
            distribution = [{"segment_id": segment_id, "rows": counts.get(segment_id, 0)} for segment_id in segment_ids]
            basis = "gp_segment_id"
        size_bytes = int(metadata["bytes"])
        require(rows >= 0 and size_bytes >= 0, f"Некорректная статистика {name}")
        total_bytes += size_bytes
        emit({"table": name, "rows": rows, "distribution": distribution,
              "distribution_basis": basis, "bytes": size_bytes, "size": metadata["size"]})
    emit({"cloudberry_tables": len(TABLES), "total_bytes": total_bytes})


def discover(api):
    dashboard = api.find("dashboard", "slug", DASHBOARD)
    title_match = api.find("dashboard", "dashboard_title", DASHBOARD)
    require(not title_match or dashboard and title_match["id"] == dashboard["id"],
            f"Дашборд {DASHBOARD} уже существует с другим адресом")
    chart_ids = set()
    if dashboard:
        ownership(api, dashboard, DASHBOARD)
        require(unpack(dashboard.get("json_metadata") or "{}").get("color_namespace") == MARKER,
                f"Дашборд {DASHBOARD} создан не этим скриптом")
        chart_ids = {row["id"] for row in api.request("GET", f"dashboard/{dashboard['id']}/charts")["result"]}
    datasets = {}
    for key, sql in DATASETS.items():
        name = f"team29_hw7_{key}"
        dataset = api.find("dataset", "table_name", name)
        if dataset:
            ownership(api, dataset, name)
            require(dataset.get("uuid") == dataset_uuid(key), f"Датасет {name} создан не этим скриптом")
            require(dataset["database"]["id"] == api.database_id and dataset.get("schema") == "team29"
                    and dataset.get("sql", "").strip() == sql.strip(),
                    f"Датасет {name} имеет другое определение")
        datasets[key] = dataset
    charts = {}
    for spec in CHARTS:
        name = "team29: " + spec["title"]
        chart = api.find("chart", "slice_name", name)
        if chart:
            ownership(api, chart, name)
            require(chart.get("description") == MARKER, f"График {name} создан не этим скриптом")
            allowed = {dashboard["id"]} if dashboard else set()
            require({row["id"] for row in chart.get("dashboards", [])} <= allowed,
                    f"График {name} используется на другом дашборде")
        charts[spec["key"]] = chart
    require(chart_ids <= {chart["id"] for chart in charts.values() if chart},
            f"На дашборде {DASHBOARD} есть посторонние графики")
    return dashboard, datasets, charts


def chart_definition(spec, dataset_id, chart_id=None):
    form = {
        "datasource": f"{dataset_id}__table", "time_range": "No filter",
        "adhoc_filters": [], "row_limit": spec.get("limit", 1),
        "show_legend": False, "y_axis_format": spec.get("format", ",d"),
    }
    query = {
        "time_range": "No filter", "filters": [], "extras": {"where": "", "having": ""},
        "columns": [], "metrics": [], "row_limit": spec.get("limit", 1),
        "orderby": [], "is_timeseries": False, "post_processing": [],
    }
    if "metric" in spec:
        expression, label = spec["metric"]
        metric = {"expressionType": "SQL", "sqlExpression": expression, "label": label,
                  "hasCustomLabel": True, "optionName": "metric_" + spec["key"]}
        query["metrics"] = [metric]
        if "dimension" in spec:
            dimension = spec["dimension"]
            form.update({
                "viz_type": "echarts_timeseries_bar", "x_axis": dimension, "groupby": [],
                "metrics": [metric], "orientation": "horizontal" if spec["key"] == "zones" else "vertical",
                "x_axis_sort_series": "sum" if spec["key"] == "zones" else "name",
                "x_axis_sort_series_ascending": spec["key"] != "zones",
                "order_desc": spec["key"] == "zones", "show_value": True, "rich_tooltip": True,
            })
            query["columns"] = [dimension]
            query["orderby"] = [[metric, False], [dimension, True]] if spec["key"] == "zones" else [[dimension, True]]
            query["post_processing"] = [
                {"operation": "pivot", "options": {"index": [dimension], "columns": [],
                 "aggregates": {label: {"operator": "mean"}}, "drop_missing_columns": False}},
                {"operation": "flatten"},
            ]
        else:
            form.update({"viz_type": "big_number_total", "metric": metric,
                         "subheader": spec["title"], "header_font_size": 0.4})
    else:
        form.update({
            "viz_type": "table", "query_mode": "raw", "all_columns": spec["columns"],
            "include_time": False, "server_pagination": False, "page_length": 50,
            "order_by_cols": [json.dumps(["trip_date", True])],
            "column_config": {"revenue": {"d3NumberFormat": "$,.2f"},
                              "average_distance": {"d3NumberFormat": ",.2f"}},
        })
        query["columns"] = spec["columns"]
        query["metrics"] = None
        query["orderby"] = [["trip_date", True]]
    if chart_id is not None:
        form["slice_id"] = chart_id
    context = {"datasource": {"id": dataset_id, "type": "table"}, "queries": [query],
               "form_data": form, "result_format": "json", "result_type": "full"}
    return {"slice_name": "team29: " + spec["title"], "description": MARKER,
            "viz_type": form["viz_type"], "datasource_id": dataset_id, "datasource_type": "table",
            "params": json.dumps(form, ensure_ascii=False), "query_context": json.dumps(context, ensure_ascii=False)}


def layout(charts):
    positions = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
        "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": []},
        "HEADER_ID": {"id": "HEADER_ID", "type": "HEADER", "meta": {"text": DASHBOARD}},
    }
    for number, (keys, width, height) in enumerate([
        (["trips", "revenue", "distance"], 4, 24),
        (["hours", "zones"], 6, 50),
        (["daily"], 12, 44),
    ]):
        row_id = f"ROW-{number}"
        positions["GRID_ID"]["children"].append(row_id)
        positions[row_id] = {"id": row_id, "type": "ROW", "children": [],
                             "parents": ["ROOT_ID", "GRID_ID"], "meta": {"background": "BACKGROUND_TRANSPARENT"}}
        for key in keys:
            chart_id = charts[key]["id"]
            component_id = f"CHART-{chart_id}"
            positions[row_id]["children"].append(component_id)
            positions[component_id] = {
                "id": component_id, "type": "CHART", "children": [],
                "parents": ["ROOT_ID", "GRID_ID", row_id],
                "meta": {"chartId": chart_id, "width": width, "height": height,
                         "sliceName": charts[key]["slice_name"]},
            }
    return positions


def create(api, dashboard, datasets, charts):
    if not dashboard:
        result = api.request("POST", "dashboard/", {
            "dashboard_title": DASHBOARD, "slug": DASHBOARD, "owners": [api.user_id],
            "published": False, "json_metadata": json.dumps({"color_namespace": MARKER}),
        })
        dashboard = {"id": result["id"]}
    for key, sql in DATASETS.items():
        if not datasets[key]:
            result = api.request("POST", "dataset/", {
                "database": api.database_id, "schema": "team29", "table_name": f"team29_hw7_{key}",
                "sql": sql, "owners": [api.user_id], "uuid": dataset_uuid(key),
            })
            datasets[key] = {"id": result["id"]}
    for spec in CHARTS:
        chart = charts[spec["key"]]
        payload = chart_definition(spec, datasets[spec["dataset"]]["id"], chart["id"] if chart else None)
        payload.update({"owners": [api.user_id], "dashboards": [dashboard["id"]]})
        if chart:
            api.request("PUT", f"chart/{chart['id']}", payload)
        else:
            result = api.request("POST", "chart/", payload)
            charts[spec["key"]] = {"id": result["id"], "slice_name": payload["slice_name"]}
    api.request("PUT", f"dashboard/{dashboard['id']}", {
        "dashboard_title": DASHBOARD, "position_json": json.dumps(layout(charts), ensure_ascii=False),
        "published": True,
        "json_metadata": json.dumps({"color_namespace": MARKER, "color_scheme": "supersetColors",
                                     "refresh_frequency": 0, "native_filter_configuration": []}),
    })


def compare(actual, expected, spec):
    dimension = spec.get("dimension")
    order = lambda row: str(row.get(dimension)) if dimension else ""
    require(len(actual) == len(expected) and bool(expected), f"Неверное число строк: {spec['title']}")
    numbers = {"trips", "pickup_hour", "revenue", "average_distance"}
    for left, right in zip(sorted(actual, key=order), sorted(expected, key=order)):
        require(left.keys() == right.keys(), f"Неверные столбцы: {spec['title']}")
        for name, value in right.items():
            received = left[name]
            if name in numbers and value is not None and received is not None:
                first, second = Decimal(str(received)), Decimal(str(value))
                tolerance = Decimal(0) if name in {"trips", "pickup_hour"} else Decimal("0.000001")
                equal = first.is_finite() and second.is_finite() and abs(first - second) <= tolerance
            else:
                equal = received == value
            require(equal, f"SQL и график расходятся: {spec['title']}, {name}")


def check(api):
    table_report(api)
    dashboard, datasets, charts = discover(api)
    require(dashboard and all(datasets.values()) and all(charts.values()), "Не все объекты ДЗ7 созданы")
    require(dashboard.get("published") and dashboard["dashboard_title"] == DASHBOARD,
            f"Дашборд {DASHBOARD} не опубликован или переименован")
    positions = unpack(dashboard["position_json"])
    require(positions.get("DASHBOARD_VERSION_KEY") == "v2", "Неизвестный формат размещения графиков")
    pending = ["ROOT_ID"]
    visited = set()
    placed = []
    while pending:
        node_id = pending.pop()
        require(node_id not in visited and isinstance(positions.get(node_id), dict),
                "Повреждено размещение графиков")
        visited.add(node_id)
        node = positions[node_id]
        pending.extend(node.get("children", []))
        if node.get("type") == "CHART":
            placed.append(node["meta"]["chartId"])
    ids = {chart["id"] for chart in charts.values()}
    attached = {row["id"] for row in api.request("GET", f"dashboard/{dashboard['id']}/charts")["result"]}
    require(len(placed) == 6 and set(placed) == ids == attached, "На дашборде должны быть ровно шесть графиков")
    for spec in CHARTS:
        chart = charts[spec["key"]]
        definition = chart_definition(spec, datasets[spec["dataset"]]["id"], chart["id"])
        form = unpack(chart["params"])
        expected_form = unpack(definition["params"])
        for name, value in expected_form.items():
            if name != "slice_id":
                require(form.get(name) == value, f"Изменены настройки графика {spec['title']}: {name}")
        context = unpack(chart.get("query_context") or "{}")
        wanted = unpack(definition["query_context"])
        require(context.get("datasource") == wanted["datasource"]
                and context.get("queries") == wanted["queries"]
                and chart["viz_type"] == definition["viz_type"],
                f"Изменен запрос графика {spec['title']}")
        response = api.request("GET", f"chart/{chart['id']}/data/?force=true&type=results&format=json")
        results = response.get("result", [])
        require(len(results) == 1 and results[0].get("status", "success") == "success"
                and not results[0].get("error") and isinstance(results[0].get("data"), list),
                f"Не получены данные графика {spec['title']}: "
                + api.error_reason(results[0] if len(results) == 1 else response))
        actual = results[0]["data"]
        expected = api.sql(spec["sql"])
        compare(actual, expected, spec)
        emit({"chart": chart["slice_name"], "chart_id": chart["id"],
              "sql_match": True, "data": actual})
    emit({"dashboard": DASHBOARD, "dashboard_id": dashboard["id"], "charts": 6,
          "url": api.url + f"/superset/dashboard/{DASHBOARD}/"})


def main():
    require(len(sys.argv) == 2 and sys.argv[1] in {"run", "check"}, "Укажите run или check")
    api = Superset()
    lock_key = hashlib.sha256(api.url.encode()).hexdigest()[:16]
    lock_path = Path(tempfile.gettempdir()) / f"hw7-team29-{lock_key}.lock"
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        source_check(api)
        if sys.argv[1] == "run":
            create(api, *discover(api))
        check(api)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, KeyError, OSError, InvalidOperation) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
