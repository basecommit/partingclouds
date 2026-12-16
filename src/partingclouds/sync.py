"""Sync one album into the library: metadata, media files (deduplicated by hash), comments."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import db
from .models import RemoteAsset
from .net import download as http_download
from .providers.base import Provider

Downloader = Callable[[str, Path, "int | None"], tuple[str, int]]


@dataclass
class SyncReport:
    provider: str
    external_id: str
    title: str = ""
    status: str = "ok"
    seen: int = 0
    downloaded: int = 0
    comments_new: int = 0
    removed: int = 0
    errors: list[str] = field(default_factory=list)


def media_relpath(sha256: str, filename: str) -> str:
    suffix = Path(filename).suffix.lower() or ".bin"
    return f"media/{sha256[:2]}/{sha256}{suffix}"


def sync_album(conn: sqlite3.Connection, library: Path, provider: Provider,
               external_id: str, downloader: Downloader = http_download) -> SyncReport:
    """Mirror one album. Raises if the album listing itself fails (nothing is changed then).

    Per-asset failures are recorded in the report and the run continues. Items missing from
    a complete listing are flagged removed_upstream, never deleted.
    """
    album = provider.fetch_album(external_id)
    run = AlbumRun(conn, library, provider.name, external_id, album.title, album.url, downloader)
    run.ingest(album.assets)
    return run.finish(listing_complete=True)


class AlbumRun:
    """One sync run of one album, fed items in one or more batches.

    Pull providers hand over the whole listing at once; the browser bridge pushes pages as
    it fetches them. Either way, removal marking happens only in finish(), and only if the
    caller says the listing was complete and every item was recorded.
    """

    def __init__(self, conn: sqlite3.Connection, library: Path, provider_name: str,
                 external_id: str, title: str, url: str,
                 downloader: Downloader = http_download) -> None:
        self.conn = conn
        self.library = library
        self.downloader = downloader
        self.report = SyncReport(provider=provider_name, external_id=external_id, title=title)
        self.run_ts = db.utcnow()
        self.source_id = db.upsert_source(conn, provider_name, external_id, title, url)
        self.run_id = db.start_run(conn, self.source_id, self.run_ts)
        self._metadata_complete = True
        conn.commit()

    def note_incomplete(self, reason: str) -> None:
        """Record that some upstream data could not be read, so removals must not be inferred."""
        self.report.errors.append(reason)
        self._metadata_complete = False

    def ingest(self, assets: list[RemoteAsset]) -> None:
        for asset in assets:
            self._ingest_one(asset)

    def _ingest_one(self, asset: RemoteAsset) -> None:
        conn, report = self.conn, self.report
        report.seen += 1
        asset_id = None
        try:
            asset_id, media_path = db.upsert_asset(conn, self.source_id, asset, self.run_ts)
            conn.commit()
            if not _local_copy_exists(self.library, media_path):
                if asset.url is None:
                    raise RuntimeError("provider returned no download URL")
                sha, size, rel = _fetch_media(self.library, asset, self.downloader)
                db.set_media(conn, asset_id, rel, sha, size)
                report.downloaded += 1
            conn.commit()
        except Exception as exc:
            conn.rollback()
            report.errors.append(f"{asset.id}: {exc}")
            if asset_id is None:
                self._metadata_complete = False

        if asset_id is None:
            return
        if asset.comments_status == "reused":
            db.keep_comments(conn, asset_id, self.run_ts)
            conn.commit()
            return
        all_stored = True
        for comment in asset.comments:
            try:
                if db.upsert_comment(conn, asset_id, comment, self.run_ts):
                    report.comments_new += 1
                conn.commit()
            except Exception as exc:
                conn.rollback()
                all_stored = False
                report.errors.append(f"comment {comment.id} on {asset.id}: {exc}")
                self._metadata_complete = False
        if all_stored and asset.comments_status == "fetched":
            db.mark_comments_checked(conn, asset_id, self.run_ts)
            conn.commit()

    def finish(self, listing_complete: bool) -> SyncReport:
        conn, report = self.conn, self.report
        # Only trust "missing" if the listing was complete and every item was recorded.
        if not listing_complete:
            report.errors.append("listing incomplete; removal check skipped")
        elif not self._metadata_complete:
            report.errors.append("removal check skipped because some items failed to record")
        else:
            report.removed = db.mark_removed(conn, self.source_id, self.run_ts)

        report.status = "partial" if report.errors else "ok"
        db.finish_run(conn, self.run_id, report.status, seen=report.seen,
                      downloaded=report.downloaded, comments_new=report.comments_new,
                      errors=report.errors)
        db.mark_synced(conn, self.source_id, self.run_ts)
        conn.commit()
        return report


def _local_copy_exists(library: Path, media_path: str | None) -> bool:
    return bool(media_path) and (library / media_path).is_file()


def _fetch_media(library: Path, asset: RemoteAsset, downloader: Downloader) -> tuple[str, int, str]:
    tmp_dir = library / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", asset.id)
    tmp = tmp_dir / f"{safe_id}.part"
    sha, size = downloader(asset.url, tmp, asset.expected_size)
    rel = media_relpath(sha, asset.filename)
    final = library / rel
    final.parent.mkdir(parents=True, exist_ok=True)
    if final.exists():
        tmp.unlink(missing_ok=True)  # identical content already stored
    else:
        tmp.replace(final)
    return sha, size, rel
