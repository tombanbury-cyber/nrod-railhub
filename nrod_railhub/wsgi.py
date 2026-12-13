"""gunicorn entry point: gunicorn nrod_railhub.wsgi:app

NROD_RAILHUB_CONFIG must name the shared nrod.yaml.
"""

import os

from .cli import load_config_file
from .db_backend import resolve_database_target
from .web import create_app

config_path = os.environ["NROD_RAILHUB_CONFIG"]
_config = {k.replace("-", "_"): v for k, v in load_config_file(config_path).items()}
_db = resolve_database_target(_config.get("db_provider"), _config.get("db_path"), _config.get("db_url"))
if not _db:
    raise RuntimeError("no database configured in NROD_RAILHUB_CONFIG")

app = create_app(_db, config_path)
