# PartingClouds

[![Tests](https://github.com/basecommit/partingclouds/actions/workflows/tests.yml/badge.svg)](https://github.com/basecommit/partingclouds/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Take your memories back from the cloud.** PartingClouds keeps a local, queryable copy of your shared cloud albums, comments and likes included, on a drive you own, before a company decides to delete them.

MVP scope: **iCloud shared albums** (Apple Photos → Shared Albums). The core is written so other services can be added as adapters later.

> **Not affiliated with Apple.** PartingClouds is an independent open source project. It is not made, endorsed or supported by Apple Inc. iCloud and Apple Photos are trademarks of Apple Inc. PartingClouds uses the same unofficial web endpoints icloud.com uses. Apple can change them at any time, and PartingClouds may stop working without notice. Use it at your own risk. Check what it saved against the Photos app before you delete or leave anything.

## Is it safe?

- **Your password never touches PartingClouds.** You sign in to icloud.com yourself, in your own browser. PartingClouds never sees your Apple ID, password, two-factor codes or iCloud cookies.
- **Read-only.** The script that runs in your iCloud tab can only call five read-only operations. It refuses anything else, so it can't post, delete, unsubscribe or change sharing.
- **Local only.** Your photos, comments and database stay on your computer, or on the drive you choose. The viewer listens only on `127.0.0.1`. There is no PartingClouds server, account or telemetry.
- **Minimal personal data.** Member emails and phone numbers are dropped in the browser before anything is sent. Only names are stored.
- **Your own data.** PartingClouds can only read what your account can already see. Only keep copies of albums you have a right to keep.

The details are under [The iCloud bridge](#the-icloud-bridge).

## What it does

1. **Sync** pulls every item in every shared album you own or subscribe to, as the original file Apple stores, plus contributors, captions, comments and likes.
2. **Store** keeps metadata in a single SQLite file (`library/library.db`) and media in `library/media/`, named by SHA-256 so identical files are stored once.
3. **Track** records every sync run. Items or comments that disappear upstream are flagged `removed_upstream`, never deleted. Their local copies stay.
4. **View** a local web page (`partingclouds serve`) that lists albums, shows the grid, opens a lightbox with comments, and searches captions, contributors and comments.

Nothing leaves your machine except the requests to iCloud during a sync. The viewer binds to `127.0.0.1`.

## Two ways to sync

| | **iCloud bridge** (recommended) | **Public link** (`partingclouds sync <url>`) |
|---|---|---|
| Albums | every album you own or subscribe to | only albums with "Public Website" on |
| Comments and likes | yes | no: Apple's public feed doesn't include them |
| Files | the largest copy the album holds (see [limits](#known-limits-and-risks-read-before-relying-on-this)) | the largest copy the public feed offers |
| Needs | a browser signed in to icloud.com | the share link |
| Unattended | no: you start it from the browser | yes (cron/launchd) |

### The iCloud bridge

Apple has no API for shared albums that PartingClouds can sign in to without handling your Apple ID password. The bridge avoids that. A small script runs inside your own signed-in icloud.com tab, makes the same **read-only** requests the Photos web app makes, and passes the results to PartingClouds on your computer. Your password and iCloud cookies never leave the browser. PartingClouds receives album and item records, comments, member names, and short-lived download links, and then downloads the files itself.

Run `partingclouds`. It opens a setup page in your browser that walks you through it:

1. Choose where to save (an external drive is fine). The choice is remembered.
2. Show your bookmarks bar.
3. Drag the **PartingClouds sync** button onto it. If you can't drag it, the page has a **Copy** button for the bookmark's address.
4. Open `https://www.icloud.com/photos/`, sign in, and click the bookmark. Allow the pop-up if your browser asks.
5. In the PartingClouds window, optionally filter albums by name, then press **Start**. Keep both windows open until it says it has finished.

While a sync runs, PartingClouds keeps the computer and screen awake (macOS `caffeinate`, or `systemd-inhibit` on Linux). Browsers pause background tabs when the screen turns off, which would stop the sync. If the iCloud tab goes quiet for 10 minutes anyway, the PartingClouds window says how to pick up where it stopped. When PartingClouds is updated, the setup page tells you to replace the bookmark.

The first sync of a large library takes a while: Apple needs about a minute just to list albums, and each item's comments are a separate request. Later runs skip albums whose change tag hasn't moved since the last complete sync. Tick "Re-check albums that look unchanged" to force a full pass.

How it works and why it is safe to run:

- The bridge window is the only page allowed to post to PartingClouds. It carries a random per-process token, and the server checks the token, the `Origin`, and the `Host` header. Other websites can't write into your library.
- The in-tab script refuses any operation that isn't on its read-only allow-list (`webgetalbumslist`, `webgetsharinginfos`, `webgetassetcount`, `webgetassets`, `getcomments`).
- Member emails and phone numbers are dropped in the tab before anything is sent. Only names are stored.
- Media is downloaded while each page's links are fresh. If a sync is interrupted, for example because the laptop lid was closed, run it again. Files already saved are not downloaded again. Comments and likes read in the last 24 hours are not read again either. The album list itself is still read from the start: Apple takes about a minute per listing call however many items it returns, so PartingClouds lists 200 items at a time and grows that to 1,000 while Apple keeps up. Files are still saved 100 at a time. Keep-awake can't stop a closed lid from putting a laptop to sleep.
- The built-in browser of some apps can't open pop-ups. Use Chrome, Safari, Firefox or Edge.

## Quick start

Requires Python 3.10+. No third-party dependencies.

```bash
pipx install partingclouds
partingclouds
```

The first line installs PartingClouds. Until it's published on PyPI, run `pipx install .` from your clone instead. The second line starts PartingClouds and opens it in your browser.

Running `partingclouds` (or the short alias `parting`) again while it's already running just opens the browser. The setup page appears until something has been saved, and the viewer after that.

### Other commands

| Command | What it does |
| --- | --- |
| `partingclouds` | Starts PartingClouds and opens it in your browser. |
| `partingclouds serve` | Starts PartingClouds without opening a browser. |
| `partingclouds list` | Lists the albums in your library, with item and comment counts and when each was last synced. |
| `partingclouds sync LINK` | Saves one album from its public link, without signing in. Only works for albums with Public Website turned on, and public links don't include comments or likes. |
| `partingclouds sync` | Updates every album you saved from a public link. Albums saved through the iCloud bookmark are skipped: click the bookmark again to update those. |
| `partingclouds probe LINK` | Checks what a public link returns before your first sync, without downloading anything. See below. |

Add `--library PATH` before the command to use a different library folder for that run, for example `partingclouds --library ~/Photos/Family list`.

Running from a clone without installing? Use `python3 -m partingclouds` in place of `partingclouds`, from the repository folder with `PYTHONPATH=src` set.

### Verifying a public link

Run `probe` before your first public-link `sync`. It makes two read-only requests, downloads no media, and prints a shape report: which fields the adapter expects are present, which are absent, and which unmapped fields appear. Absent alternate names (such as `guid` vs `commentGuid`) are normal. Check that `photoGuid`, `derivatives`, `checksum`, `fileSize`, and the comment text field are present.

Add `--out probe.json` to keep the full raw response. That file contains signed download URLs and the share token. It is written with mode 600, and it shouldn't be shared.

The library goes in the folder chosen on the setup page. Until one is chosen, it's `~/Pictures/PartingClouds`. `--library PATH` overrides that for one run, and the setup page then can't change it. The choice is stored in `~/Library/Application Support/PartingClouds/config.json` on macOS, `%APPDATA%\PartingClouds` on Windows, or `~/.config/partingclouds` elsewhere.

To run the tests (they use fixtures and need no network):

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

To install the `partingclouds` command (and its short alias `parting`) into a project-local virtualenv (macOS's system Python blocks global installs):

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/partingclouds sync 'https://www.icloud.com/sharedalbum/#B0xxxxxxxx'
```

Public-link albums can be re-synced on a schedule with `launchd` or `cron` (for example, `partingclouds sync` every night). Bridge albums are re-synced by running the bookmark again. Both are incremental: they only download new media and only add new comments.

## Layout

```
src/partingclouds/
  cli.py                  sync / list / serve commands
  sync.py                 provider-neutral sync engine (dedupe, removal tracking, retries)
  db.py                   SQLite schema and queries
  models.py               RemoteAlbum / RemoteAsset / RemoteComment (provider-neutral)
  net.py                  stdlib HTTP helpers: JSON POST and streaming download with SHA-256
  web.py                  local viewer: JSON API, media with Range support, static files, bridge and settings endpoints
  config.py               remembered settings (the library folder)
  keepawake.py            keeps the computer awake while a browser sync runs
  previews.py             JPEG copies of HEIC photos so every browser can show them
  bridge.py               bridge protocol: plan albums, ingest pages pushed from the browser
  providers/
    base.py               Provider ABC: the contract every service implements
    icloud_shared.py      iCloud public-link adapter (pull)
    icloud_account.py     parser for signed-in iCloud records sent by the bridge
    __init__.py           provider registry
  static/                 viewer front end (vanilla HTML/CSS/JS, no build step)
    bridge.html, bridge-page.js   /bridge page: bookmarklet setup and the relay window
    bridge-client.js              script that runs in the icloud.com tab
tests/                    unittest suite (providers, sync, viewer, bridge)
docs/icloud-shared-albums-api.md  what is known about Apple's endpoints
```

## Library format

```
library/
  library.db              sources, assets, comments (kind: comment | caption | like), sync_runs
  media/ab/abcdef….jpg    content-addressed originals
  previews/ab/abcdef….jpg JPEG copies of HEIC photos for browsers (safe to delete; remade as needed)
  tmp/                    in-flight downloads (safe to delete when no sync is running)
```

Back up the whole `library/` directory. The database and media are self-contained, and no tool is needed to read the DB: it is plain SQLite.

## Adding another service

1. Create `src/partingclouds/providers/<name>.py` with a subclass of `Provider`:
   - `name`: a stable string stored in the DB (never change it once data exists).
   - `accepts(ref)` and `normalize_ref(ref)`: recognise a URL or id and reduce it to a stable external id.
   - `fetch_album(external_id)`: return a complete `RemoteAlbum`. **Raise on any failure.** A partial listing would make the sync flag good items as removed.
2. Register the class in `providers/__init__.py`.

The sync engine, storage, and viewer need no changes.

## Design decisions

- **Stdlib only.** Fewer dependencies means less to break in a few years, which matters for an archive.
- **Content-addressed media.** Files are named by SHA-256, so dedupe is automatic and a file never gets overwritten.
- **Soft removal.** Apple can delete a shared album or remove items at any time. Missing items are flagged, not dropped, so the library keeps everything it has ever seen.
- **Removal is checked only after a complete listing.** If any item fails to record, the sync skips removal marking for that run.
- **Resumable.** Each item commits on its own. Metadata is saved before the download, so a failed download is retried on the next sync.
- **Integrity check.** A download whose size does not match the size Apple reported fails and is retried.

## Known limits and risks (read before relying on this)

- **The iCloud endpoints are unofficial.** Apple has no public API for shared albums. Both paths use the JSON endpoints the icloud.com web app uses, and they can change without notice. The bridge was checked against a live account on 2026-12-14 (see `docs/`). Compare item and comment counts against the Photos app before trusting the library.
- **Shared albums never held your full-resolution originals.** Apple shrinks everything added to a shared album: photos to about 2048 pixels on the long side (panoramas up to about 5400) and videos to 720p. PartingClouds downloads Apple's `resOriginal`, the largest copy the album has, so it saves everything that can still be saved. The camera originals exist only in each contributor's own Photos library. Verified on a live account on 2026-12-14 with about 11,000 photos (JPEG, HEIC, PNG, GIF) and 1,700 videos.
- **Albums on Apple's newer protocol.** Albums flagged `requiresminimumos` need an extra key lookup that isn't implemented. The bridge skips them and the viewer says so. None of the albums tested so far has the flag.
- **Deletion dates.** If Apple reports a migration expunge date for an album, the viewer shows a warning with that date.
- **HEIC photos.** Chrome, Brave, Edge and Firefox can't display HEIC. The viewer shows a JPEG copy instead, made with tools the system already has (`sips` on macOS, else `heif-convert` or ImageMagick) and kept in `previews/`. The original is untouched, and "Download original" gets it. With no converter installed, HEIC photos show a placeholder outside Safari. HEVC videos play in Safari and in recent Chrome-based browsers on macOS.
- **Owned albums are out of scope.** Albums in your own Photos library are not handled. That would need PhotoKit or the local Photos database (for example, `osxphotos`), which is a separate adapter.
- **Access.** PartingClouds reads only what your account (or the share link) can already see. Only sync albums you have a right to keep.
- **Concurrency.** Two syncs at the same time against one library are not guarded. Don't run a public-link sync while a bridge sync is running.

## Roadmap ideas

- Comment revision history: keep old versions when a comment is edited.
- Owned-library adapter via PhotoKit or `osxphotos`.
- `clientOrgKey` support for albums on Apple's newer shared-album protocol.
- Range-aware video streaming is in place. Thumbnails for large libraries are not.
- Export: a static HTML snapshot, or a zip per album.

## License

MIT. See [LICENSE](LICENSE). Copyright © 2026 BaseCommit LLC and the PartingClouds contributors.
