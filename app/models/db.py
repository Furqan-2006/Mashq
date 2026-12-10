"""SQLite storage. JSON columns are encoded and decoded here."""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
  id INTEGER PRIMARY KEY, filename TEXT NOT NULL, file_hash TEXT NOT NULL,
  path TEXT NOT NULL, kind TEXT NOT NULL, page_count INTEGER NOT NULL,
  created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS pages (
  id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
  number INTEGER NOT NULL, image_path TEXT, image_hash TEXT, extracted TEXT,
  status TEXT NOT NULL DEFAULT 'new', error TEXT, UNIQUE(source_id, number));
CREATE TABLE IF NOT EXISTS worksheets (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, mode TEXT NOT NULL, grade INTEGER NOT NULL,
  requested TEXT NOT NULL, content TEXT NOT NULL, estimated_minutes INTEGER NOT NULL DEFAULT 0,
  created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY, worksheet_id INTEGER NOT NULL REFERENCES worksheets(id) ON DELETE CASCADE,
  type TEXT NOT NULL, difficulty TEXT NOT NULL, topic TEXT, text TEXT NOT NULL,
  options TEXT NOT NULL, correct_option INTEGER, pairs TEXT NOT NULL,
  answer TEXT NOT NULL, answer_values TEXT NOT NULL, solution_steps TEXT NOT NULL,
  source_page INTEGER, needs_figure INTEGER NOT NULL DEFAULT 0, marks INTEGER NOT NULL DEFAULT 1,
  check_status TEXT NOT NULL DEFAULT 'unchecked', check_note TEXT NOT NULL DEFAULT '',
  approved INTEGER NOT NULL DEFAULT 0, image_path TEXT);
"""

JSON_COLUMNS = {"extracted", "requested", "content", "options", "pairs", "answer_values", "solution_steps"}
BOOL_COLUMNS = {"needs_figure", "approved"}


def _decode(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    out = dict(row)
    for key, value in out.items():
        if key in JSON_COLUMNS and value is not None:
            out[key] = json.loads(value)
        elif key in BOOL_COLUMNS:
            out[key] = bool(value)
    return out


def _encode(values: dict) -> dict:
    return {k: json.dumps(v) if k in JSON_COLUMNS and v is not None else v for k, v in values.items()}


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self._connect() as con:
            con.executescript(SCHEMA)

    @contextmanager
    def _connect(self):
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        try:
            with con:
                yield con
        finally:
            con.close()

    def all(self, sql: str, *args) -> list[dict]:
        with self._connect() as con:
            return [_decode(r) for r in con.execute(sql, args).fetchall()]

    def one(self, sql: str, *args) -> dict | None:
        with self._connect() as con:
            return _decode(con.execute(sql, args).fetchone())

    # Table and column names below come from code, never from requests.
    def insert(self, table: str, **values) -> int:
        values = _encode(values)
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        with self._connect() as con:
            cur = con.execute(f"INSERT INTO {table} ({columns}) VALUES ({marks})", tuple(values.values()))
            return cur.lastrowid

    def update(self, table: str, row_id: int, **values) -> None:
        if not values:
            return
        values = _encode(values)
        sets = ", ".join(f"{k} = ?" for k in values)
        with self._connect() as con:
            con.execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*values.values(), row_id))

    def delete(self, table: str, row_id: int) -> None:
        with self._connect() as con:
            con.execute(f"DELETE FROM {table} WHERE id = ?", (row_id,))
