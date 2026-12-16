import json
import logging
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from superset_api import Superset, require

HOME = Path(os.environ.get("SUPERSET_HOME", Path.home() / "superset-hw7"))
SCRIPT_DIR = Path(__file__).resolve().parent


def settings():
    state = json.loads((HOME / "instance.json").read_text())
    port = int(state["port"])
    require(1024 <= port <= 65535 and port != 8088, "Некорректный порт своего Superset")
    return state


def redacted(message, limit=2400):
    api = Superset.__new__(Superset)
    api.secrets = {os.environ.get("PGPASSWORD", "")}
    for name in ("secret.key", "user29.password", "connection.json"):
        path = HOME / name
        if path.is_file():
            value = path.read_text().strip()
            if name == "connection.json":
                value = json.loads(value)["sqlalchemy_uri"]
            api.secrets.add(value)
    reason = api.error_reason(message, limit=None)
    return reason if limit is None else reason[-limit:]


class SecretFilter(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        if record.exc_info:
            message += "\n" + logging.Formatter().formatException(record.exc_info)
        record.msg = redacted(message, limit=None)
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        return True


def gunicorn_logger(config):
    from gunicorn.glogging import Logger

    logger = Logger(config)
    for handler in logger.error_log.handlers:
        handler.addFilter(SecretFilter())
    root = logging.getLogger()
    root.handlers = list(logger.error_log.handlers)
    root.setLevel(logger.loglevel)
    return logger


def startup_error(message, offset):
    path = HOME / "gunicorn-error.log"
    with path.open() as file:
        file.seek(offset)
        detail = file.read()
    return RuntimeError(f"{message}. Лог: {path}. {redacted(detail) if detail.strip() else 'В логе нет сообщений'}")


def private_file(name, value):
    path = HOME / name
    temporary = path.with_name(name + ".tmp")
    temporary.write_text(value + "\n")
    temporary.chmod(0o600)
    temporary.replace(path)


def secret_file(name):
    path = HOME / name
    if not path.exists():
        private_file(name, secrets.token_urlsafe(48))
    path.chmod(0o600)
    require(path.read_text().strip(), f"Пустой файл {path}")


def process_stamp(pid):
    text = Path(f"/proc/{pid}/stat").read_text()
    return text.rsplit(")", 1)[1].split()[19]


def own_process(state):
    pid = int(state["pid"])
    try:
        folder = Path(f"/proc/{pid}")
        return (folder.stat().st_uid == os.getuid()
                and process_stamp(pid) == state["start_time"]
                and f"SUPERSET_HOME={HOME}".encode() in (folder / "environ").read_bytes().split(b"\0")
                and b"gunicorn" in (folder / "cmdline").read_bytes())
    except (OSError, ValueError, IndexError):
        return False


def stop():
    if not (HOME / "instance.json").exists():
        return
    state = settings()
    if own_process(state):
        os.kill(state["pid"], signal.SIGTERM)
        for _ in range(30):
            if not own_process(state):
                return
            time.sleep(1)
        require(not own_process(state), "Свой Superset не остановился после SIGTERM")


def cloudberry_connection():
    import psycopg2
    from sqlalchemy.engine import URL

    last_error = ""
    for options in ({}, {"host": "team-05-nn"}):
        try:
            connection = psycopg2.connect(user="team29", dbname="idp", connect_timeout=10, **options)
        except psycopg2.OperationalError as error:
            last_error = redacted(str(error))
            continue
        try:
            connection.set_session(readonly=True)
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_user, current_database(), version()")
                user, database, version = cursor.fetchone()
            require(user == "team29" and database == "idp" and "cloudberry" in version.lower(),
                    "Требуется подключение team29 к Cloudberry idp")
            params = connection.get_dsn_parameters()
            query = {"connect_timeout": "10", "sslmode": params.get("sslmode", "prefer")}
            if os.environ.get("PGPASSFILE"):
                query["passfile"] = str(Path(os.environ["PGPASSFILE"]).expanduser().resolve())
            uri = URL.create("postgresql+psycopg2", username="team29", database="idp",
                             host=params.get("host") or None, port=int(params["port"]),
                             password=os.environ.get("PGPASSWORD"), query=query)
            private_file("connection.json", json.dumps({"sqlalchemy_uri": uri.render_as_string(hide_password=False)}))
            return
        finally:
            connection.close()
    raise RuntimeError("Cloudberry: " + last_error)


def command(arguments):
    result = subprocess.run(arguments, cwd=HOME, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(redacted(result.stderr or result.stdout))


def admin():
    from superset.app import create_app
    from werkzeug.security import check_password_hash

    app = create_app()
    with app.app_context():
        manager = app.appbuilder.sm
        password = (HOME / "user29.password").read_text().strip()
        user = manager.find_user(username="user29")
        if user:
            require(check_password_hash(user.password, password), "Пароль user29 не совпадает с защищенным файлом")
        else:
            require(manager.add_user(username="user29", first_name="Team", last_name="29",
                                     email="user29@example.local", role=manager.find_role("Admin"), password=password),
                    "Не удалось создать user29")


def start():
    log_path = HOME / "gunicorn-error.log"
    log_path.touch(mode=0o600, exist_ok=True)
    log_path.chmod(0o600)
    log_offset = log_path.stat().st_size
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(SCRIPT_DIR)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        require(port != 8088, "Порт 8088 зарезервирован для общего Superset")
        listener.listen(128)
        process = subprocess.Popen([
            str(HOME / "venv/bin/gunicorn"), "--bind", f"fd://{listener.fileno()}",
            "--workers", "1", "--threads", "2", "--worker-class", "gthread", "--timeout", "600",
            "--graceful-timeout", "20",
            "--access-logfile", "/dev/null", "--error-logfile", str(log_path),
            "--logger-class", "local_superset.gunicorn_logger", "superset.app:create_app()",
        ], cwd=HOME, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True, pass_fds=(listener.fileno(),), env=environment)
        try:
            state = {"pid": process.pid, "start_time": process_stamp(process.pid), "port": port}
        except OSError:
            raise startup_error("Gunicorn завершился при запуске", log_offset) from None
        private_file("instance.json", json.dumps(state))
        private_file("port", str(port))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(90):
        if process.poll() is not None:
            raise startup_error("Свой Superset завершился при запуске", log_offset)
        try:
            with opener.open(f"http://127.0.0.1:{port}/health", timeout=3) as response:
                if response.status == 200 and response.read().strip() == b"OK":
                    return
        except OSError:
            pass
        time.sleep(1)
    stop()
    raise startup_error("Свой Superset не ответил на /health", log_offset)


def setup():
    require(not HOME.is_symlink(), "Каталог своего Superset не должен быть ссылкой")
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    HOME.chmod(0o700)
    for name in ("secret.key", "user29.password"):
        secret_file(name)
    cloudberry_connection()
    command([str(HOME / "venv/bin/superset"), "db", "upgrade"])
    command([str(HOME / "venv/bin/superset"), "init"])
    command([sys.executable, str(SCRIPT_DIR / "local_superset.py"), "admin"])
    start()


if __name__ == "__main__":
    try:
        os.umask(0o077)
        require(len(sys.argv) == 2 and sys.argv[1] in {"stop", "setup", "admin"}, "Укажите stop, setup или admin")
        {"stop": stop, "setup": setup, "admin": admin}[sys.argv[1]]()
    except (RuntimeError, ValueError, KeyError, OSError) as error:
        print(redacted(str(error)), file=sys.stderr)
        raise SystemExit(1)
