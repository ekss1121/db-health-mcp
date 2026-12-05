"""Database access layer with engine dispatch.

The connection-string scheme selects the backend:

- ``postgresql://`` / ``postgres://`` -> PostgreSQL via psycopg 3
- ``mysql://``                        -> MySQL 8 via PyMySQL (pure Python)

Both backends are hidden behind the same `Connection` wrapper (row-dict
results, `fetch_all` / `fetch_one`), so the tools, the per-engine query
modules, and the analysis code never deal with driver differences.

Safety posture (both engines):

- Sessions are opened read-only, so the server rejects writes.
- A statement timeout keeps a health check from hanging on a busy database.
- Every query the server runs is a SELECT against catalog/statistics views.
"""

from __future__ import annotations

import os
from decimal import Decimal
from urllib.parse import unquote, urlparse


def _normalize_value(value):
    """Make driver values safe for the analysis layer.

    - ``Decimal`` (e.g. MySQL information_schema BIGINT UNSIGNED flowing
      through COALESCE) becomes int when integral, else float, so plain
      float arithmetic never raises ``float * Decimal``.
    - Everything else passes through unchanged.
    """
    if isinstance(value, Decimal):
        return int(value) if value == int(value) else float(value)
    return value


def _normalize_row(row: dict) -> dict:
    """Normalize one result row: keys lowercased, values normalized.

    Drivers do not agree on key casing: information_schema columns arrive
    as ``TABLE_NAME`` (uppercase) from MySQL, while the queries and the
    analysis code use lowercase aliases. Lowercasing here keeps every
    query module and analysis function driver-agnostic.
    """
    return {str(k).lower(): _normalize_value(v) for k, v in row.items()}

POSTGRES = "postgres"
MYSQL = "mysql"

_POSTGRES_SCHEMES = {"postgresql", "postgres"}
_MYSQL_SCHEMES = {"mysql"}


def resolve_database_url(database_url: str | None) -> str:
    """Tool argument wins, then the DATABASE_URL env var."""
    url = database_url or os.environ.get("DATABASE_URL")
    if not url:
        raise ValueError(
            "No database connection configured. Pass a database_url argument "
            "or set the DATABASE_URL environment variable, e.g. "
            "mysql://user:pass@localhost:3306/mydb or "
            "postgresql://user:pass@localhost:5432/mydb"
        )
    return url


def detect_engine(url: str) -> str:
    """Return the engine name for a connection string, by URL scheme."""
    scheme = urlparse(url).scheme.lower()
    if scheme in _POSTGRES_SCHEMES:
        return POSTGRES
    if scheme in _MYSQL_SCHEMES:
        return MYSQL
    raise ValueError(
        f"Unsupported database URL scheme {scheme!r}. "
        "Use mysql:// for MySQL or postgresql:// for PostgreSQL."
    )


class Connection:
    """A read-only connection to either engine, with dict rows."""

    def __init__(self, raw, engine: str):
        self._raw = raw
        self.engine = engine

    # -- context manager --------------------------------------------------
    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        try:
            self._raw.close()
        except Exception:
            pass

    def rollback(self) -> None:
        """Clear a failed transaction so later queries can still run.

        psycopg opens a transaction implicitly; after a failed statement
        every following query errors until it is rolled back. PyMySQL runs
        in autocommit mode, where this is a harmless no-op.
        """
        try:
            self._raw.rollback()
        except Exception:
            pass

    # -- queries ------------------------------------------------------------
    def fetch_all(self, sql: str, params: dict | None = None) -> list[dict]:
        cur = self._cursor()
        try:
            cur.execute(sql, params or {})
            return [_normalize_row(dict(row)) for row in cur.fetchall()]
        finally:
            cur.close()

    def fetch_one(self, sql: str, params: dict | None = None) -> dict | None:
        cur = self._cursor()
        try:
            cur.execute(sql, params or {})
            row = cur.fetchone()
            return _normalize_row(dict(row)) if row is not None else None
        finally:
            cur.close()

    def _cursor(self):
        if self.engine == MYSQL:
            import pymysql.cursors

            return self._raw.cursor(pymysql.cursors.DictCursor)
        return self._raw.cursor()


def connect(database_url: str | None = None) -> Connection:
    """Open a read-only connection to the engine named by the URL scheme."""
    url = resolve_database_url(database_url)
    engine = detect_engine(url)
    if engine == POSTGRES:
        return Connection(_connect_postgres(url), engine)
    return Connection(_connect_mysql(url), engine)


def _connect_postgres(url: str):
    import psycopg
    from psycopg.rows import dict_row

    conn = psycopg.connect(
        url,
        row_factory=dict_row,
        connect_timeout=10,
        options="-c default_transaction_read_only=on -c statement_timeout=15000",
    )
    conn.read_only = True
    return conn


def _connect_mysql(url: str):
    import pymysql

    parts = urlparse(url)
    database = parts.path.lstrip("/") or None
    conn = pymysql.connect(
        host=parts.hostname or "localhost",
        port=parts.port or 3306,
        user=unquote(parts.username) if parts.username else None,
        password=unquote(parts.password) if parts.password else None,
        database=database,
        connect_timeout=10,
        read_timeout=30,
        write_timeout=10,
        autocommit=True,
    )
    # Read-only session + a 15s cap on SELECT execution (MySQL 8 honours
    # max_execution_time for read-only SELECTs; the hint form is used in the
    # queries themselves where a session variable is not enough).
    cur = conn.cursor()
    try:
        cur.execute("SET SESSION TRANSACTION READ ONLY")
        try:
            cur.execute("SET SESSION max_execution_time = 15000")
        except Exception:
            # Older MySQL / MariaDB may not support the variable; the
            # read-only session above is the load-bearing safety control.
            pass
    finally:
        cur.close()
    return conn
