from __future__ import annotations

import re

from alembic import context
from sqlalchemy import create_engine, text

from ads_monitor.config import get_settings

config = context.config
settings = get_settings()

# Allow `alembic -x schema=foo` (tests) to override ADS_MONITOR_DB_SCHEMA.
schema = context.get_x_argument(as_dictionary=True).get("schema", settings.db_schema)
url = context.get_x_argument(as_dictionary=True).get("url", settings.database_url)
if not re.fullmatch(r"[a-z_][a-z0-9_]*", schema):
    raise SystemExit(f"unsafe schema name: {schema!r}")


def run_migrations_online() -> None:
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    with engine.connect() as conn:
        if schema != "public":
            conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
            conn.commit()
        context.configure(connection=conn, version_table_schema=schema)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    context.configure(url=url, literal_binds=True, version_table_schema=schema)
    with context.begin_transaction():
        context.run_migrations()
else:
    run_migrations_online()
