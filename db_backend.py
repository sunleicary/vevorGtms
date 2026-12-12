"""Database backend for staged PostgreSQL migration."""
import os
import re
import sqlite3
from functools import lru_cache
from threading import Lock
from time import perf_counter

_stats_lock = Lock()
_stats = {'checkouts': 0, 'sql_calls': 0, 'sql_seconds': 0.0}
def resource_stats():
    with _stats_lock:
        return dict(_stats)
def _record(key, amount=1):
    with _stats_lock:
        _stats[key] += amount

from psycopg_pool import ConnectionPool

def database_url():
    return os.environ.get("DATABASE_URL", "").strip()

def is_neon():
    return True

class Row(dict):
    def __init__(self, keys, values):
        super().__init__(zip(keys, values))
        self._values = tuple(values)
    def __getitem__(self, key):
        return self._values[key] if isinstance(key, int) else super().__getitem__(key)

def _row_factory(cursor):
    names = [c.name for c in cursor.description]
    def make(values):
        return Row(names, values)
    return make

def _translate(query):
    # All application queries use ? for parameters and contain no literal '?'.
    return query.replace("?", "%s")

class PgCursor:
    def __init__(self, cursor):
        self._cursor = cursor
    def execute(self, query, params=None):
        start = perf_counter()
        try:
            self._cursor.execute(_translate(query), params)
        finally:
            _record('sql_calls')
            _record('sql_seconds', perf_counter()-start)
        return self
    def executemany(self, query, params):
        start = perf_counter()
        try:
            self._cursor.executemany(_translate(query), params)
        finally:
            _record('sql_calls')
            _record('sql_seconds', perf_counter()-start)
        return self
    def _wrap(self, values):
        if values is None:
            return None
        names = [c.name for c in self._cursor.description]
        return Row(names, values)
    def fetchone(self):
        return self._wrap(self._cursor.fetchone())
    def fetchall(self):
        return [self._wrap(values) for values in self._cursor.fetchall()]
    @property
    def description(self):
        return self._cursor.description
    @property
    def rowcount(self):
        return self._cursor.rowcount
    def close(self):
        self._cursor.close()
    def __iter__(self):
        for values in self._cursor:
            yield self._wrap(values)
    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc, tb):
        self.close()

@lru_cache(maxsize=1)
def _pool(url):
    return ConnectionPool(conninfo=url, min_size=0, max_size=5, timeout=20,
                          max_idle=30, max_lifetime=1800, open=True,
                          kwargs={'connect_timeout': 15}, check=ConnectionPool.check_connection)

class PgConnection:
    def __init__(self, conn, pool):
        self._conn = conn
        self._pool = pool
        self._closed = False
    def cursor(self):
        return PgCursor(self._conn.cursor())
    def execute(self, query, params=None):
        return self.cursor().execute(query, params)
    def executemany(self, query, params):
        return self.cursor().executemany(query, params)
    def commit(self):
        self._conn.commit()
    def rollback(self):
        self._conn.rollback()
    def close(self):
        if not self._closed:
            self._closed = True
            self._pool.putconn(self._conn)
    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type:
                self.rollback()
            else:
                self.commit()
        finally:
            self.close()

def connect(sqlite_path, timeout=30):
    url = database_url()
    if url:
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
        if not conninfo_to_dict(url).get("host", "").endswith(".neon.tech"):
            raise ValueError("Expected Neon database endpoint")
        pool = _pool(url)
        conn = pool.getconn(timeout=20)
        _record('checkouts')
        return PgConnection(conn, pool)
    raise RuntimeError("DATABASE_URL is required for VevorGTMS 5.3; SQLite fallback disabled")

def read_sql(query, conn, params=None):
    import pandas as pd
    if is_neon():
        with conn.cursor() as cur:
            cur.execute(_translate(query), params)
            rows = cur.fetchall()
            columns = [c.name for c in cur.description]
        return pd.DataFrame([tuple(row[i] for i in range(len(columns))) for row in rows], columns=columns)
    return pd.read_sql_query(query, conn, params=params)
