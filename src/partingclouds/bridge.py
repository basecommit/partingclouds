"""Server side of the browser bridge.

The bridge script runs in the user's signed-in icloud.com tab and calls these methods
(through the local /bridge page) one step at a time:

  hello -> plan -> (album_begin -> album_items* -> album_end)* -> done

Apple credentials never reach this process: only album metadata, item records with
short-lived signed download URLs, comments, and member display names do. Media is
downloaded here, directly from Apple's content servers, while those URLs are fresh.
"""

from __future__ import annotations

import threading
import unicodedata
from pathlib import Path

from . import __version__, db
from .keepawake import KeepAwake
from .net import download as http_download
from .providers import icloud_account as ica
from .sync import AlbumRun, Downloader

PROTOCOL_VERSION = 4  # 2: no eval; 3: webgetassets limit is a range end; 4: renamed to PartingClouds
MIN_OS_SKIP_REASON = "needs Apple's newer shared-album protocol (clientOrgKey); not supported yet"

# Apple keyboards type curly quotes, people often type straight ones: match either.
_QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'", "\u2032": "'",
                         "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2033": '"'})


def _fold(text: str) -> str:
    """Album name in a form for loose matching: quotes, case, width and spacing ignored."""
    text = unicodedata.normalize("NFKC", text).translate(_QUOTES).casefold()
    return " ".join(text.split())


class BridgeError(Exception):
    pass


class BridgeService:
    def __init__(self, library: Path, downloader: Downloader = http_download, echo=print,
                 keep_awake: KeepAwake | None = None) -> None:
        self.library = library
        self.keep_awake = keep_awake
        self.downloader = downloader
        self.echo = echo
        self.conn = db.connect(library, check_same_thread=False)
        # Bridge runs live only in this process, so any still "running" were cut off by a restart.
        self.conn.execute(
            """UPDATE sync_runs SET status = 'interrupted', finished_at = ?
               WHERE status = 'running'
                 AND source_id IN (SELECT id FROM sources WHERE provider = ?)""",
            (db.utcnow(), ica.PROVIDER_NAME),
        )
        self.conn.commit()
        self.lock = threading.Lock()
        self.runs: dict[str, AlbumRun] = {}
        self.people: dict[str, dict[str, str]] = {}
        self.reusable: dict[str, frozenset[str]] = {}  # per album: items offered as "recent"
        self.caller: dict | None = None

    @property
    def busy(self) -> bool:
        return bool(self.runs)

    def close(self) -> None:
        try:
            self._finish_dangling()  # stopped mid-album: record the run as incomplete
        except Exception:
            pass
        if self.keep_awake:
            self.keep_awake.stop()
        self.conn.close()

    def handle(self, method: str, params: dict) -> dict:
        handler = {
            "hello": self.hello,
            "log": self.log,
            "plan": self.plan,
            "album_begin": self.album_begin,
            "album_items": self.album_items,
            "album_end": self.album_end,
            "done": self.done,
        }.get(method)
        if handler is None:
            raise BridgeError(f"unknown method {method!r}")
        if not isinstance(params, dict):
            raise BridgeError("params must be an object")
        if self.keep_awake:
            # A sleeping screen makes browsers pause the iCloud tab, so hold it awake while syncing.
            if method == "hello":
                self.keep_awake.start()
            elif method == "done":
                self.keep_awake.stop()
            else:
                self.keep_awake.poke()
        with self.lock:  # one bridge step at a time; the viewer reads concurrently via WAL
            return handler(params)

    # --- steps ---------------------------------------------------------------

    def hello(self, params: dict) -> dict:
        if params.get("protocol") != PROTOCOL_VERSION:
            raise BridgeError(
                f"bridge script speaks protocol {params.get('protocol')!r}, server speaks "
                f"{PROTOCOL_VERSION}; open the PartingClouds /bridge page and drag the new bookmark to your bar, replacing the old one"
            )
        self._finish_dangling()  # an earlier run's tab stopped without saying so
        return {"server": __version__, "protocol": PROTOCOL_VERSION}

    def log(self, params: dict) -> dict:
        message = str(params.get("msg", ""))[:500]
        if message:
            self.echo(f"[bridge] {message}")
        return {}

    def plan(self, params: dict) -> dict:
        self.caller = params.get("caller") if isinstance(params.get("caller"), dict) else None
        full = bool(params.get("full"))
        name_filter = _fold(str(params.get("filter") or ""))
        sync, skipped, unchanged, not_selected = [], [], 0, 0

        for meta in params.get("albums") or []:
            guid = meta.get("albumguid")
            if not guid:
                continue
            title = meta.get("name") or "Untitled shared album"
            if name_filter and name_filter not in _fold(title):
                not_selected += 1  # filtered-out albums are not recorded at all
                continue
            source_id = db.upsert_source(self.conn, ica.PROVIDER_NAME, guid, title, ica.ALBUM_URL)
            requires_min_os = bool(meta.get("requiresminimumos"))
            db.update_source_meta(
                self.conn, source_id,
                sharing_type=meta.get("sharingtype"),
                remote_ctag=meta.get("albumctag"),
                migration_state=None if meta.get("migrationState") is None else str(meta["migrationState"]),
                migration_expunge_at=ica.epoch_ms_to_iso(meta.get("migrationExpungeDate")),
                requires_minimum_os=1 if requires_min_os else 0,
                skip_reason=MIN_OS_SKIP_REASON if requires_min_os else None,
            )
            if requires_min_os:
                skipped.append({"albumguid": guid, "title": title, "reason": MIN_OS_SKIP_REASON})
                continue
            row = db.get_source(self.conn, ica.PROVIDER_NAME, guid)
            changed = row["synced_ctag"] != meta.get("albumctag")
            if full or changed or db.pending_media_count(self.conn, source_id) > 0:
                sync.append({"albumguid": guid, "title": title})
            else:
                unchanged += 1
        self.conn.commit()
        self.echo(f"[bridge] plan: {len(sync)} to sync, {unchanged} unchanged, "
                  f"{len(skipped)} skipped, {not_selected} filtered out")
        return {"sync": sync, "skipped": skipped, "unchanged": unchanged, "not_selected": not_selected}

    def album_begin(self, params: dict) -> dict:
        guid = self._guid(params)
        row = db.get_source(self.conn, ica.PROVIDER_NAME, guid)
        if row is None:
            raise BridgeError("album_begin for an album that was not in the plan")
        if guid in self.runs:  # a previous attempt never finished
            self.runs.pop(guid).finish(listing_complete=False)
        self.people[guid] = ica.people_map(params.get("people"), self.caller)
        run = AlbumRun(self.conn, self.library, ica.PROVIDER_NAME, guid, row["title"], row["url"],
                       self.downloader)
        # After an interrupted run, the browser need not re-read comments it read hours ago.
        # Asked before this run starts, so the run's own items never count.
        recent = db.recently_checked_assets(self.conn, row["id"])
        self.runs[guid] = run
        self.reusable[guid] = frozenset(recent)
        return {"run": run.run_id, "recent": recent}

    def album_items(self, params: dict) -> dict:
        guid = self._guid(params)
        run = self._run(guid)
        records = params.get("records") or []
        comments = params.get("comments") or {}
        if not isinstance(records, list) or not isinstance(comments, dict):
            raise BridgeError("records must be a list and comments an object")
        reused = params.get("reused") or []
        if not isinstance(reused, list):
            raise BridgeError("reused must be a list")
        # Only items this server offered may skip their comments.
        reused = self.reusable.get(guid, frozenset()).intersection(r for r in reused if isinstance(r, str))
        assets, problems = ica.parse_items(records, comments, self.people.get(guid, {}), reused)
        before_downloaded, before_errors = run.report.downloaded, len(run.report.errors)
        for problem in problems:
            run.note_incomplete(problem)
        run.ingest(assets)
        return {
            "items": len(assets),
            "downloaded": run.report.downloaded - before_downloaded,
            "errors": run.report.errors[before_errors:][:20],
        }

    def album_end(self, params: dict) -> dict:
        guid = self._guid(params)
        run = self.runs.pop(guid, None)
        if run is None:
            raise BridgeError("album_end without album_begin")
        if params.get("error"):
            run.report.errors.append(f"bridge: {str(params['error'])[:300]}")
        complete = bool(params.get("complete")) and not params.get("error")
        report = run.finish(listing_complete=complete)
        if complete and report.status == "ok":
            db.update_source_meta(self.conn, run.source_id, synced_ctag=params.get("ctag"))
            self.conn.commit()
        self.people.pop(guid, None)
        self.reusable.pop(guid, None)
        self.echo(f"[bridge] {report.title}: {report.status}, {report.seen} items, "
                  f"{report.downloaded} downloaded, {report.comments_new} new comments/likes, "
                  f"{report.removed} newly removed upstream")
        return {
            "title": report.title, "status": report.status, "seen": report.seen,
            "downloaded": report.downloaded, "comments_new": report.comments_new,
            "removed": report.removed, "errors": report.errors[:20],
        }

    def done(self, params: dict) -> dict:
        self._finish_dangling()  # the script stopped mid-album
        if params.get("error"):
            self.echo(f"[bridge] stopped with error: {str(params['error'])[:300]}")
        return {}

    # --- helpers -------------------------------------------------------------

    def _finish_dangling(self) -> None:
        for guid in list(self.runs):
            run = self.runs.pop(guid)
            run.note_incomplete("bridge: the browser stopped before the album finished")
            run.finish(listing_complete=False)
            self.people.pop(guid, None)
            self.reusable.pop(guid, None)

    @staticmethod
    def _guid(params: dict) -> str:
        guid = params.get("albumguid")
        if not isinstance(guid, str) or not guid:
            raise BridgeError("albumguid is required")
        return guid

    def _run(self, guid: str) -> AlbumRun:
        run = self.runs.get(guid)
        if run is None:
            raise BridgeError("album_items without album_begin")
        return run
