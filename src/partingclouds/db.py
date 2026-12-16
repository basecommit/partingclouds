"""SQLite store. Nothing is hard-deleted: items that vanish upstream are flagged, not dropped."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import RemoteAsset, RemoteComment

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id              INTEGER PRIMARY KEY,
    provider        TEXT NOT NULL,
    external_id     TEXT NOT NULL,
    title           TEXT,
    url             TEXT,
    last_synced_at  TEXT,
    UNIQUE (provider, external_id)
);

CREATE TABLE IF NOT EXISTS assets (
    id                INTEGER PRIMARY KEY,
    source_id         INTEGER NOT NULL REFERENCES sources(id),
    provider_asset_id TEXT NOT NULL,
    kind              TEXT NOT NULL,
    filename          TEXT,
    media_path        TEXT,              -- relative to library dir; NULL until downloaded
    sha256            TEXT,
    size              INTEGER,
    width             INTEGER,
    height            INTEGER,
    taken_at          TEXT,
    contributor       TEXT,
    caption           TEXT,
    raw_json          TEXT,
    first_seen_at     TEXT NOT NULL,
    last_seen_at      TEXT NOT NULL,
    removed_upstream  INTEGER NOT NULL DEFAULT 0,
    UNIQUE (source_id, provider_asset_id)
);

CREATE TABLE IF NOT EXISTS comments (
    id                  INTEGER PRIMARY KEY,
    asset_id            INTEGER NOT NULL REFERENCES assets(id),
    provider_comment_id TEXT NOT NULL,
    author              TEXT,
    text                TEXT,
    created_at          TEXT,
    raw_json            TEXT,
    first_seen_at       TEXT NOT NULL,
    last_seen_at        TEXT NOT NULL,
    removed_upstream    INTEGER NOT NULL DEFAULT 0,
    UNIQUE (asset_id, provider_comment_id)
);

CREATE TABLE IF NOT EXISTS sync_runs (
    id                INTEGER PRIMARY KEY,
    source_id         INTEGER NOT NULL REFERENCES sources(id),
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    status            TEXT NOT NULL,     -- running | ok | partial
    assets_seen       INTEGER NOT NULL DEFAULT 0,
    assets_downloaded INTEGER NOT NULL DEFAULT 0,
    comments_new      INTEGER NOT NULL DEFAULT 0,
    errors            TEXT
);

CREATE INDEX IF NOT EXISTS idx_assets_source ON assets(source_id);
CREATE INDEX IF NOT EXISTS idx_comments_asset ON comments(asset_id);
"""

ASSET_SUMMARY_COLUMNS = """
    a.id, a.source_id, a.filename, a.kind, a.width, a.height, a.taken_at,
    a.contributor, a.caption, a.removed_upstream,
    (a.media_path IS NOT NULL) AS has_media,
    (SELECT COUNT(*) FROM comments c
      WHERE c.asset_id = a.id AND c.removed_upstream = 0 AND c.kind = 'comment') AS comment_count,
    (SELECT COUNT(*) FROM comments c
      WHERE c.asset_id = a.id AND c.removed_upstream = 0 AND c.kind = 'like') AS like_count
"""


# Columns added after the first schema. Existing libraries gain them on connect; nothing is
# ever dropped or rewritten, so an older library opens unchanged apart from the new columns.
COLUMN_MIGRATIONS: dict[str, dict[str, str]] = {
    "sources": {
        "sharing_type": "TEXT",            # owned | subscribed | …
        "remote_ctag": "TEXT",             # provider change tag last seen
        "synced_ctag": "TEXT",             # change tag of the last complete, error-free sync
        "migration_state": "TEXT",         # Apple's shared-collection migration state
        "migration_expunge_at": "TEXT",    # when Apple says the old album will be deleted
        "requires_minimum_os": "INTEGER NOT NULL DEFAULT 0",
        "skip_reason": "TEXT",             # why the bridge did not sync it, if it did not
    },
    "assets": {
        "contributor_id": "TEXT",
        "batch_id": "TEXT",
        "comments_checked_at": "TEXT",     # run time of the last run that read its comments
    },
    "comments": {
        "kind": "TEXT NOT NULL DEFAULT 'comment'",  # comment | caption | like
        "author_id": "TEXT",
    },
}

SOURCE_META_COLUMNS = set(COLUMN_MIGRATIONS["sources"])


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _json(obj: dict) -> str:
    return json.dumps(obj, sort_keys=True, default=str)


def connect(library: Path, *, check_same_thread: bool = True) -> sqlite3.Connection:
    library.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(library / "library.db", check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in COLUMN_MIGRATIONS.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for column, declaration in columns.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")
    conn.commit()


# --- sources and runs -------------------------------------------------------

def upsert_source(conn: sqlite3.Connection, provider: str, external_id: str,
                  title: str, url: str) -> int:
    conn.execute(
        """
        INSERT INTO sources (provider, external_id, title, url) VALUES (?, ?, ?, ?)
        ON CONFLICT (provider, external_id) DO UPDATE SET title = excluded.title,
                                                          url = excluded.url
        """,
        (provider, external_id, title, url),
    )
    row = conn.execute(
        "SELECT id FROM sources WHERE provider = ? AND external_id = ?",
        (provider, external_id),
    ).fetchone()
    return row["id"]


def list_sources(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM sources ORDER BY title, id").fetchall()


def get_source(conn: sqlite3.Connection, provider: str, external_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM sources WHERE provider = ? AND external_id = ?", (provider, external_id)
    ).fetchone()


def update_source_meta(conn: sqlite3.Connection, source_id: int, **fields) -> None:
    unknown = set(fields) - SOURCE_META_COLUMNS
    if unknown:
        raise ValueError(f"not source metadata columns: {sorted(unknown)}")
    if not fields:
        return
    assignments = ", ".join(f"{name} = ?" for name in fields)
    conn.execute(f"UPDATE sources SET {assignments} WHERE id = ?", (*fields.values(), source_id))


def pending_media_count(conn: sqlite3.Connection, source_id: int) -> int:
    """Items still listed upstream whose media has not been downloaded yet."""
    return conn.execute(
        "SELECT COUNT(*) FROM assets WHERE source_id = ? AND media_path IS NULL AND removed_upstream = 0",
        (source_id,),
    ).fetchone()[0]


def mark_synced(conn: sqlite3.Connection, source_id: int, run_ts: str) -> None:
    conn.execute("UPDATE sources SET last_synced_at = ? WHERE id = ?", (run_ts, source_id))


def start_run(conn: sqlite3.Connection, source_id: int, started_at: str) -> int:
    cur = conn.execute(
        "INSERT INTO sync_runs (source_id, started_at, status) VALUES (?, ?, 'running')",
        (source_id, started_at),
    )
    return cur.lastrowid


def finish_run(conn: sqlite3.Connection, run_id: int, status: str, *, seen: int,
               downloaded: int, comments_new: int, errors: list[str]) -> None:
    conn.execute(
        """
        UPDATE sync_runs SET finished_at = ?, status = ?, assets_seen = ?,
               assets_downloaded = ?, comments_new = ?, errors = ?
        WHERE id = ?
        """,
        (utcnow(), status, seen, downloaded, comments_new, "\n".join(errors) or None, run_id),
    )


# --- assets and comments ----------------------------------------------------

def upsert_asset(conn: sqlite3.Connection, source_id: int, asset: RemoteAsset,
                 run_ts: str) -> tuple[int, str | None]:
    """Store metadata for an asset. Returns (asset row id, existing media_path or None).

    When the comments were reused rather than re-read, the stored caption is kept, since a
    caption can come from the comments.
    """
    keep_caption = asset.comments_status == "reused"
    conn.execute(
        """
        INSERT INTO assets (source_id, provider_asset_id, kind, filename, width, height,
                            taken_at, contributor, contributor_id, batch_id, caption, raw_json,
                            first_seen_at, last_seen_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (source_id, provider_asset_id) DO UPDATE SET
            kind = excluded.kind, filename = excluded.filename,
            width = excluded.width, height = excluded.height,
            taken_at = excluded.taken_at, contributor = excluded.contributor,
            contributor_id = excluded.contributor_id, batch_id = excluded.batch_id,
            caption = CASE WHEN ? THEN COALESCE(assets.caption, excluded.caption)
                           ELSE excluded.caption END,
            raw_json = excluded.raw_json,
            last_seen_at = excluded.last_seen_at, removed_upstream = 0
        """,
        (source_id, asset.id, asset.kind, asset.filename, asset.width, asset.height,
         asset.taken_at, asset.contributor, asset.contributor_id, asset.batch_id, asset.caption,
         _json(asset.raw), run_ts, run_ts, keep_caption),
    )
    row = conn.execute(
        "SELECT id, media_path FROM assets WHERE source_id = ? AND provider_asset_id = ?",
        (source_id, asset.id),
    ).fetchone()
    return row["id"], row["media_path"]


def set_media(conn: sqlite3.Connection, asset_id: int, media_path: str, sha256: str,
              size: int) -> None:
    conn.execute(
        "UPDATE assets SET media_path = ?, sha256 = ?, size = ? WHERE id = ?",
        (media_path, sha256, size, asset_id),
    )


def upsert_comment(conn: sqlite3.Connection, asset_id: int, comment: RemoteComment,
                   run_ts: str) -> bool:
    """Store a comment. Returns True if it was new to the library."""
    existed = conn.execute(
        "SELECT 1 FROM comments WHERE asset_id = ? AND provider_comment_id = ?",
        (asset_id, comment.id),
    ).fetchone() is not None
    conn.execute(
        """
        INSERT INTO comments (asset_id, provider_comment_id, author, author_id, kind, text,
                              created_at, raw_json, first_seen_at, last_seen_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (asset_id, provider_comment_id) DO UPDATE SET
            author = excluded.author, author_id = excluded.author_id, kind = excluded.kind,
            text = excluded.text, created_at = excluded.created_at,
            raw_json = excluded.raw_json, last_seen_at = excluded.last_seen_at,
            removed_upstream = 0
        """,
        (asset_id, comment.id, comment.author, comment.author_id, comment.kind, comment.text,
         comment.created_at, _json(comment.raw), run_ts, run_ts),
    )
    return not existed


def mark_comments_checked(conn: sqlite3.Connection, asset_id: int, run_ts: str) -> None:
    conn.execute("UPDATE assets SET comments_checked_at = ? WHERE id = ?", (run_ts, asset_id))


def keep_comments(conn: sqlite3.Connection, asset_id: int, run_ts: str) -> None:
    """Count an asset's stored comments as seen in this run, without re-reading them."""
    conn.execute(
        "UPDATE comments SET last_seen_at = ? WHERE asset_id = ? AND removed_upstream = 0",
        (run_ts, asset_id),
    )


RESUME_WINDOW = timedelta(hours=24)


def recently_checked_assets(conn: sqlite3.Connection, source_id: int,
                            now: datetime | None = None) -> list[str]:
    """Items whose comments an interrupted run read recently, so a resumed run can skip them.

    Only after an interrupted run: if the last finished run was complete, the album is being
    synced because it changed, and every item's comments are read again. Items read by the last
    complete run, or more than RESUME_WINDOW ago, are never reused.
    """
    last = conn.execute(
        "SELECT status FROM sync_runs WHERE source_id = ? AND finished_at IS NOT NULL "
        "ORDER BY id DESC LIMIT 1",
        (source_id,),
    ).fetchone()
    if last is None or last["status"] == "ok":
        return []
    cutoff = ((now or datetime.now(timezone.utc)) - RESUME_WINDOW).isoformat(timespec="microseconds")
    last_ok = conn.execute(
        "SELECT MAX(started_at) FROM sync_runs WHERE source_id = ? AND status = 'ok'",
        (source_id,),
    ).fetchone()[0]
    if last_ok and last_ok > cutoff:
        cutoff = last_ok
    rows = conn.execute(
        "SELECT provider_asset_id FROM assets WHERE source_id = ? AND removed_upstream = 0 "
        "AND comments_checked_at > ?",
        (source_id, cutoff),
    )
    return [row[0] for row in rows]


def mark_removed(conn: sqlite3.Connection, source_id: int, run_ts: str) -> int:
    """Flag assets and comments that were not seen in this run. Call only after a complete listing."""
    cur = conn.execute(
        """
        UPDATE assets SET removed_upstream = 1
        WHERE source_id = ? AND last_seen_at < ? AND removed_upstream = 0
        """,
        (source_id, run_ts),
    )
    conn.execute(
        """
        UPDATE comments SET removed_upstream = 1
        WHERE last_seen_at < ? AND removed_upstream = 0
          AND asset_id IN (SELECT id FROM assets WHERE source_id = ?)
        """,
        (run_ts, source_id),
    )
    return cur.rowcount


# --- queries for the viewer and CLI ----------------------------------------

def list_albums(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT s.id, s.provider, s.external_id, s.title, s.url, s.last_synced_at,
               s.sharing_type, s.migration_state, s.migration_expunge_at, s.skip_reason,
               (SELECT COUNT(*) FROM assets a WHERE a.source_id = s.id AND a.removed_upstream = 0)
                   AS asset_count,
               (SELECT COUNT(*) FROM assets a WHERE a.source_id = s.id AND a.removed_upstream = 1)
                   AS removed_count,
               (SELECT COUNT(*) FROM comments c JOIN assets a ON a.id = c.asset_id
                 WHERE a.source_id = s.id AND c.removed_upstream = 0 AND c.kind = 'comment')
                   AS comment_count,
               (SELECT COUNT(*) FROM comments c JOIN assets a ON a.id = c.asset_id
                 WHERE a.source_id = s.id AND c.removed_upstream = 0 AND c.kind = 'like')
                   AS like_count
        FROM sources s
        ORDER BY s.title, s.id
        """
    ).fetchall()


def list_assets(conn: sqlite3.Connection, source_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        f"""
        SELECT {ASSET_SUMMARY_COLUMNS}
        FROM assets a
        WHERE a.source_id = ?
        ORDER BY COALESCE(a.taken_at, a.first_seen_at), a.id
        """,
        (source_id,),
    ).fetchall()


def search_assets(conn: sqlite3.Connection, query: str, limit: int = 500) -> list[sqlite3.Row]:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    return conn.execute(
        f"""
        SELECT DISTINCT {ASSET_SUMMARY_COLUMNS}
        FROM assets a
        LEFT JOIN comments c ON c.asset_id = a.id AND c.removed_upstream = 0
        WHERE a.caption LIKE :p ESCAPE '\\' OR a.contributor LIKE :p ESCAPE '\\'
           OR c.text LIKE :p ESCAPE '\\' OR c.author LIKE :p ESCAPE '\\'
        ORDER BY COALESCE(a.taken_at, a.first_seen_at), a.id
        LIMIT :limit
        """,
        {"p": pattern, "limit": limit},
    ).fetchall()


def get_asset(conn: sqlite3.Connection, asset_id: int) -> sqlite3.Row | None:
    return conn.execute(
        f"SELECT {ASSET_SUMMARY_COLUMNS}, a.media_path, a.sha256, a.size FROM assets a WHERE a.id = ?",
        (asset_id,),
    ).fetchone()


def comments_for(conn: sqlite3.Connection, asset_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id, kind, author, author_id, text, created_at, removed_upstream FROM comments
        WHERE asset_id = ? ORDER BY COALESCE(created_at, first_seen_at), id
        """,
        (asset_id,),
    ).fetchall()
