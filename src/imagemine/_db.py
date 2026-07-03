from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from ._styles import STYLES

if TYPE_CHECKING:
    import pathlib

RunUpdateValue = str | float | int | None

RUN_COLUMNS: frozenset[str] = frozenset(
    {
        "input_file_path",
        "resized_file_path",
        "generated_description",
        "description_model_name",
        "desc_temp",
        "output_image_path",
        "image_model_name",
        "img_temp",
        "desc_gen_ms",
        "img_gen_ms",
        "started_at",
        "input_album_photo_id",
        "style",
        "status",
        "error",
        "desc_input_tokens",
        "desc_output_tokens",
    },
)

_RUN_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("status", "TEXT"),
    ("error", "TEXT"),
    ("desc_input_tokens", "INTEGER"),
    ("desc_output_tokens", "INTEGER"),
)


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(row[1] == column for row in rows)


def _migrate_runs_table(conn: sqlite3.Connection) -> None:
    """Add columns introduced after the initial schema to existing databases."""
    for column, column_type in _RUN_MIGRATION_COLUMNS:
        if not _has_column(conn, "runs", column):
            conn.execute(f"ALTER TABLE runs ADD COLUMN {column} {column_type}")


def init_db(db_path: pathlib.Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    # WAL survives overlapping launchd + manual runs; busy_timeout waits for
    # a concurrent writer instead of raising "database is locked".
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            input_file_path TEXT,
            resized_file_path TEXT,
            generated_description TEXT,
            description_model_name TEXT,
            desc_temp REAL,
            output_image_path TEXT,
            image_model_name TEXT,
            img_temp REAL,
            desc_gen_ms INTEGER,
            img_gen_ms INTEGER,
            started_at TEXT,
            input_album_photo_id TEXT,
            style TEXT,
            status TEXT,
            error TEXT,
            desc_input_tokens INTEGER,
            desc_output_tokens INTEGER
        )
    """)
    _migrate_runs_table(conn)
    styles_existed = (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='styles'",
        ).fetchone()
        is not None
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS styles (
            name TEXT PRIMARY KEY,
            description TEXT NOT NULL,
            used_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    if not styles_existed:
        conn.executemany(
            "INSERT OR IGNORE INTO styles (name, description) VALUES (?, ?)",
            STYLES,
        )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS config (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS character_mapping (
            input_name TEXT PRIMARY KEY,
            mapped_name TEXT NOT NULL
        )
    """)
    conn.commit()
    return conn


def get_config(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute(
        "SELECT value FROM config WHERE key = ?",
        (key,),
    ).fetchone()
    return row[0] if row else None


def set_config(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)",
        (key, value),
    )
    conn.commit()


def insert_run(conn: sqlite3.Connection, input_file_path: str) -> int:
    cur = conn.execute(
        "INSERT INTO runs (input_file_path, started_at, status)"
        " VALUES (?, datetime('now'), 'running')",
        (input_file_path,),
    )
    conn.commit()
    if cur.lastrowid is None:
        msg = "INSERT did not return a row ID"
        raise RuntimeError(msg)
    return cur.lastrowid


def update_run(conn: sqlite3.Connection, run_id: int, **kwargs: RunUpdateValue) -> None:
    if not kwargs:
        return
    if unknown := set(kwargs) - RUN_COLUMNS:
        msg = f"Unknown runs column(s): {', '.join(sorted(unknown))}"
        raise ValueError(msg)
    cols = ", ".join(f"{k} = ?" for k in kwargs)
    conn.execute(f"UPDATE runs SET {cols} WHERE id = ?", (*kwargs.values(), run_id))
    conn.commit()


def mark_run_success(conn: sqlite3.Connection, run_id: int) -> None:
    """Record that a run finished successfully."""
    update_run(conn, run_id, status="success")


def mark_run_error(conn: sqlite3.Connection, run_id: int, error: str) -> None:
    """Record that a run failed and why."""
    update_run(conn, run_id, status="error", error=error)


def avg_duration_ms(conn: sqlite3.Connection, column: str) -> float | None:
    row = conn.execute(
        f"SELECT AVG({column}) FROM runs WHERE {column} IS NOT NULL",
    ).fetchone()
    val = row[0] if row else None
    return float(val) if val is not None else None


def lookup_description(
    conn: sqlite3.Connection,
    input_file_path: str,
    model: str,
) -> str | None:
    row = conn.execute(
        "SELECT generated_description FROM runs "
        "WHERE input_file_path = ? "
        "AND description_model_name = ? "
        "AND generated_description IS NOT NULL "
        "ORDER BY id DESC LIMIT 1",
        (input_file_path, model),
    ).fetchone()
    return row[0] if row else None


def get_run_source(
    conn: sqlite3.Connection,
    run_id: int,
) -> tuple[str | None, str | None, str | None] | None:
    """Return (input_file_path, generated_description, model) for a run, or None."""
    row = conn.execute(
        "SELECT input_file_path, generated_description, description_model_name"
        " FROM runs WHERE id = ?",
        (run_id,),
    ).fetchone()
    return (row[0], row[1], row[2]) if row else None


def get_used_album_photo_ids(conn: sqlite3.Connection) -> frozenset[str]:
    """Return the Photos item IDs already used as inputs on previous runs."""
    rows = conn.execute(
        "SELECT DISTINCT input_album_photo_id FROM runs"
        " WHERE input_album_photo_id IS NOT NULL",
    ).fetchall()
    return frozenset(row[0] for row in rows)


def get_used_input_paths(conn: sqlite3.Connection) -> frozenset[str]:
    """Return the input file paths already used on previous runs."""
    rows = conn.execute(
        "SELECT DISTINCT input_file_path FROM runs WHERE input_file_path IS NOT NULL",
    ).fetchall()
    return frozenset(row[0] for row in rows)


def get_all_character_mappings(
    conn: sqlite3.Connection,
) -> list[tuple[str, str]]:
    """Return all (input_name, mapped_name) sorted by input_name."""
    return conn.execute(
        "SELECT input_name, mapped_name FROM character_mapping ORDER BY input_name",
    ).fetchall()


def add_character_mapping(
    conn: sqlite3.Connection,
    input_name: str,
    mapped_name: str,
) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO character_mapping"
        " (input_name, mapped_name) VALUES (?, ?)",
        (input_name, mapped_name),
    )
    conn.commit()


def remove_character_mapping(conn: sqlite3.Connection, input_name: str) -> None:
    conn.execute(
        "DELETE FROM character_mapping WHERE input_name = ?",
        (input_name,),
    )
    conn.commit()


def apply_character_mappings(
    conn: sqlite3.Connection,
    names: list[str],
) -> list[str]:
    """Replace names with mapped_name where a mapping exists."""
    if not names:
        return names
    mappings = dict(get_all_character_mappings(conn))
    return [mappings.get(name, name) for name in names]


def get_recent_runs(
    conn: sqlite3.Connection,
    limit: int = 20,
) -> list[tuple[str | None, ...]]:
    """Return the most recent runs for display, newest first."""
    return conn.execute(
        "SELECT started_at, input_file_path, style,"
        " desc_gen_ms, img_gen_ms, output_image_path,"
        " status, error, description_model_name,"
        " desc_input_tokens, desc_output_tokens"
        " FROM runs ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
