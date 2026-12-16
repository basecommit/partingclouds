from __future__ import annotations

import argparse
from pathlib import Path

from . import __version__, config, db
from .providers import ProviderError, provider_by_name, provider_for_ref
from .sync import sync_album


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="partingclouds", description=__doc__,
        epilog="Run with no command to start PartingClouds and open it in your browser.")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--library", type=Path, default=None,
                        help="folder holding library.db and media/ (default: the folder chosen on the "
                             "setup page, else ~/Pictures/PartingClouds)")
    sub = parser.add_subparsers(dest="command")

    start = sub.add_parser("start", help="start PartingClouds and open it in your browser (the default)")
    start.add_argument("--port", type=int, default=8765)

    sync = sub.add_parser("sync", help="pull album(s) into the library")
    sync.add_argument("refs", nargs="*",
                      help="share URL or token; omit to re-sync every album already in the library")

    sub.add_parser("list", help="show albums in the library")

    probe = sub.add_parser("probe", help="check a share link's raw response against the adapter (no media download)")
    probe.add_argument("ref", help="share URL or token")
    probe.add_argument("--out", type=Path, default=None,
                       help="also write the full raw JSON here (contains signed URLs; keep private)")

    serve = sub.add_parser("serve", help="run the viewer and bridge without opening a browser")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    return parser


def cmd_sync(library: Path, refs: list[str]) -> int:
    conn = db.connect(library)
    try:
        targets = []
        if refs:
            for ref in refs:
                provider = provider_for_ref(ref)
                targets.append((provider, provider.normalize_ref(ref)))
        else:
            bookmark_only = 0
            for row in db.list_sources(conn):
                try:
                    provider = provider_by_name(row["provider"])
                except ProviderError:
                    bookmark_only += 1  # saved through the browser bridge; no command-line sync
                    continue
                targets.append((provider, row["external_id"]))
            if bookmark_only:
                print(f"Skipping {bookmark_only} album(s) saved through the iCloud bookmark: "
                      "to update those, click the bookmark again.")
                if not targets:
                    return 0
        if not targets:
            print("No albums in the library yet. Pass a share URL, e.g. "
                  "partingclouds sync https://www.icloud.com/sharedalbum/#<token>")
            return 1

        failures = 0
        for provider, external_id in targets:
            try:
                report = sync_album(conn, library, provider, external_id)
            except Exception as exc:  # one dead album must not stop the others
                failures += 1
                print(f"✗ {external_id}: {exc}")
                continue
            print(f"{'✓' if report.status == 'ok' else '!'} {report.title}: "
                  f"{report.seen} items, {report.downloaded} new files, "
                  f"{report.comments_new} new comments, {report.removed} newly removed upstream")
            for error in report.errors:
                print(f"    - {error}")
            if report.status != "ok":
                failures += 1
        return 1 if failures else 0
    finally:
        conn.close()


def cmd_list(library: Path) -> int:
    conn = db.connect(library)
    try:
        albums = db.list_albums(conn)
        if not albums:
            print("(empty library)")
            return 0
        for a in albums:
            print(f"{a['title']}  [{a['provider']}:{a['external_id']}]")
            print(f"    {a['asset_count']} items, {a['comment_count']} comments, "
                  f"{a['removed_count']} removed upstream, last synced {a['last_synced_at'] or 'never'}")
        return 0
    finally:
        conn.close()


def cmd_probe(ref: str, out: Path | None) -> int:
    import json
    import os

    from .probe import describe

    try:
        provider = provider_for_ref(ref)
        raw = provider.probe(provider.normalize_ref(ref))
    except Exception as exc:
        print(f"✗ probe failed: {exc}")
        return 1
    print("\n".join(describe(raw)))
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(raw, fh, indent=2, ensure_ascii=False)
        print(f"\nraw response written to {out} (private: contains signed URLs)")
    return 0


def cmd_serve(library: Path, host: str, port: int, *, open_browser: bool, switchable: bool) -> int:
    from .web import serve

    library.mkdir(parents=True, exist_ok=True)
    db.connect(library).close()  # create the library if it does not exist yet
    open_page = None
    if open_browser:
        conn = db.connect(library)
        try:
            empty = not db.list_sources(conn)
        finally:
            conn.close()
        open_page = "/bridge" if empty else "/"
    return serve(library, host, port, open_page=open_page, switchable=switchable)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.library is None and args.command != "probe":
        # Never create a fresh, empty library in place of one on an unplugged drive.
        missing = config.missing_remembered_library()
        if missing is not None:
            if args.command in (None, "start", "serve"):
                if not config.wait_for_library(missing):
                    return 1
            else:
                print(config.missing_library_message(missing, waiting=False))
                return 1
    library = config.resolve_library(args.library)
    if args.command in (None, "start"):
        # With --library, this run uses that folder and the setup page can't change it.
        return cmd_serve(library, "127.0.0.1", getattr(args, "port", 8765),
                         open_browser=True, switchable=args.library is None)
    if args.command == "sync":
        return cmd_sync(library, args.refs)
    if args.command == "list":
        return cmd_list(library)
    if args.command == "probe":
        return cmd_probe(args.ref, args.out)
    if args.command == "serve":
        return cmd_serve(library, args.host, args.port, open_browser=False, switchable=args.library is None)
    return 2
