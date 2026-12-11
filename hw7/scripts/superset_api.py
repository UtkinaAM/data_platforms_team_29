import fcntl
import getpass
import hashlib
import http.cookiejar
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path

from queries import CHARTS, DATASETS

MARKER = "team29-hw7-user29"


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


class Superset:
    def __init__(self):
        self.url = (os.environ.get("SUPERSET_URL") or input("Адрес Superset: ")).rstrip("/")
        parsed = urllib.parse.urlsplit(self.url)
        require(parsed.scheme in {"http", "https"} and parsed.hostname
                and not parsed.username and not parsed.password and not parsed.query
                and not parsed.fragment, "Некорректный SUPERSET_URL")
        self.timeout = int(os.environ.get("SUPERSET_HTTP_TIMEOUT", "600"))
        require(self.timeout > 0, "SUPERSET_HTTP_TIMEOUT должен быть положительным")
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), NoRedirect())
        self.token = os.environ.pop("SUPERSET_ACCESS_TOKEN", "")
        self.csrf = ""
        if not self.token:
            username = os.environ.get("SUPERSET_USERNAME") or input("Пользователь Superset: ")
            password = os.environ.pop("SUPERSET_PASSWORD", None)
            if password is None:
                password = getpass.getpass("Пароль Superset: ")
            login = self.request("POST", "security/login", {
                "username": username, "password": password,
                "provider": os.environ.get("SUPERSET_AUTH_PROVIDER", "db"), "refresh": False,
            })
            self.token = login["access_token"]
        self.csrf = self.request("GET", "security/csrf_token/")["result"]
        self.user_id = int(self.request("GET", "me/")["result"]["id"])
        database_id = os.environ.get("SUPERSET_DATABASE_ID")
        if not database_id:
            for database in self.list("database"):
                emit({"database_id": database["id"], "database_name": database["database_name"]})
            database_id = input("ID существующего подключения Cloudberry idp: ")
        self.database_id = int(database_id)
        require(self.database_id > 0, "Некорректный SUPERSET_DATABASE_ID")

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
            raise RuntimeError(f"Superset: {method} {path}: HTTP {error.code}") from None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            raise RuntimeError(f"Не удалось получить ответ Superset: {method} {path}") from None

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
            return self.request("GET", f"{resource}/{matches[0]['id']}")["result"]
        return None

    def sql(self, sql):
        result = self.request("POST", "sqllab/execute/", {
            "database_id": self.database_id, "schema": "team29", "sql": sql,
            "runAsync": False, "select_as_cta": False, "expand_data": True,
            "json": True, "queryLimit": 1001, "client_id": uuid.uuid4().hex[:10],
        })
        require(result.get("status") == "success" and isinstance(result.get("data"), list),
                "SQL Lab не вернул успешно выполненный запрос")
        require(not result.get("query", {}).get("errorMessage"), "Ошибка SQL Lab")
        return result["data"]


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


def discover(api):
    dashboard = api.find("dashboard", "slug", "user29")
    title_match = api.find("dashboard", "dashboard_title", "user29")
    require(not title_match or dashboard and title_match["id"] == dashboard["id"],
            "Дашборд user29 уже существует с другим адресом")
    chart_ids = set()
    if dashboard:
        ownership(api, dashboard, "user29")
        require(unpack(dashboard.get("json_metadata") or "{}").get("color_namespace") == MARKER,
                "Дашборд user29 создан не этим скриптом")
        chart_ids = {row["id"] for row in api.request("GET", f"dashboard/{dashboard['id']}/charts")["result"]}
    datasets = {}
    for key, sql in DATASETS.items():
        name = f"user29_hw7_{key}"
        dataset = api.find("dataset", "table_name", name)
        if dataset:
            ownership(api, dataset, name)
            require(dataset["database"]["id"] == api.database_id and dataset.get("schema") == "team29"
                    and dataset.get("sql", "").strip() == sql.strip(),
                    f"Датасет {name} имеет другое определение")
        datasets[key] = dataset
    charts = {}
    for spec in CHARTS:
        name = "user29: " + spec["title"]
        chart = api.find("chart", "slice_name", name)
        if chart:
            ownership(api, chart, name)
            require(chart.get("description") == MARKER, f"График {name} создан не этим скриптом")
            allowed = {dashboard["id"]} if dashboard else set()
            require({row["id"] for row in chart.get("dashboards", [])} <= allowed,
                    f"График {name} используется на другом дашборде")
        charts[spec["key"]] = chart
    require(chart_ids <= {chart["id"] for chart in charts.values() if chart},
            "На дашборде user29 есть посторонние графики")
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
    return {"slice_name": "user29: " + spec["title"], "description": MARKER,
            "viz_type": form["viz_type"], "datasource_id": dataset_id, "datasource_type": "table",
            "params": json.dumps(form, ensure_ascii=False), "query_context": json.dumps(context, ensure_ascii=False)}


def layout(charts):
    positions = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
        "GRID_ID": {"id": "GRID_ID", "type": "GRID", "children": []},
        "HEADER_ID": {"id": "HEADER_ID", "type": "HEADER", "meta": {"text": "user29"}},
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
            "dashboard_title": "user29", "slug": "user29", "owners": [api.user_id],
            "published": False, "json_metadata": json.dumps({"color_namespace": MARKER}),
        })
        dashboard = {"id": result["id"]}
    for key, sql in DATASETS.items():
        if not datasets[key]:
            result = api.request("POST", "dataset/", {
                "database": api.database_id, "schema": "team29", "table_name": f"user29_hw7_{key}",
                "sql": sql, "owners": [api.user_id],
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
        "dashboard_title": "user29", "position_json": json.dumps(layout(charts), ensure_ascii=False),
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
    dashboard, datasets, charts = discover(api)
    require(dashboard and all(datasets.values()) and all(charts.values()), "Не все объекты ДЗ7 созданы")
    require(dashboard.get("published") and dashboard["dashboard_title"] == "user29",
            "Дашборд user29 не опубликован или переименован")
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
                f"Не получены данные графика {spec['title']}")
        actual = results[0]["data"]
        expected = api.sql(spec["sql"])
        compare(actual, expected, spec)
        emit({"chart": chart["slice_name"], "chart_id": chart["id"],
              "sql_match": True, "data": actual})
    emit({"dashboard": "user29", "dashboard_id": dashboard["id"], "charts": 6,
          "url": api.url + "/superset/dashboard/user29/"})


def main():
    require(len(sys.argv) == 2 and sys.argv[1] in {"run", "check"}, "Укажите run или check")
    api = Superset()
    lock_key = hashlib.sha256(api.url.encode()).hexdigest()[:16]
    lock_path = Path(tempfile.gettempdir()) / f"hw7-user29-{lock_key}.lock"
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
