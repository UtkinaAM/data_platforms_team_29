import os
from pathlib import Path

from superset.utils.log import AbstractEventLogger

home = Path(os.environ["SUPERSET_HOME"])
SECRET_KEY = (home / "secret.key").read_text().strip()
SQLALCHEMY_DATABASE_URI = "sqlite:///" + str(home / "metadata.db")
SQLALCHEMY_ENGINE_OPTIONS = {"connect_args": {"timeout": 30}}
TALISMAN_ENABLED = False
SESSION_COOKIE_SECURE = False
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
WTF_CSRF_ENABLED = True
PREVENT_UNSAFE_DB_CONNECTIONS = False
FEATURE_FLAGS = {"GLOBAL_ASYNC_QUERIES": False}
CACHE_CONFIG = {"CACHE_TYPE": "SimpleCache", "CACHE_DEFAULT_TIMEOUT": 300}
DATA_CACHE_CONFIG = CACHE_CONFIG.copy()
SUPERSET_WEBSERVER_TIMEOUT = 600
SQLLAB_TIMEOUT = 600


class LocalEventLogger(AbstractEventLogger):
    def log(self, user_id, action, *args, **kwargs):
        return None


EVENT_LOGGER = LocalEventLogger()
