# PartingClouds

[![Tests](https://github.com/basecommit/partingclouds/actions/workflows/tests.yml/badge.svg)](https://github.com/basecommit/partingclouds/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.10–3.14](https://img.shields.io/badge/python-3.10%E2%80%933.14-blue.svg)](pyproject.toml)

**Take your memories back from the cloud.** PartingClouds saves your iCloud shared albums, comments and likes included, to a folder you own, before a company decides to delete them.

> **Not affiliated with Apple.** PartingClouds is an independent open source project. It uses the same unofficial endpoints icloud.com uses, which Apple can change at any time. Check what it saved against the Photos app before you delete or leave anything.

## Get started

You'll need a computer (these steps are for a Mac), about 10 minutes to set up, and enough disk space for your albums. An external drive works.

1. **Install Python.** Download it from [python.org](https://www.python.org/downloads/) and run the installer. The Python that comes with macOS is too old.
2. **Install PartingClouds.** Open Terminal (Applications → Utilities → Terminal), paste this line and press Return:
   ```bash
   pip3 install partingclouds
   ```
   PartingClouds isn't on PyPI yet. Until it is, use the steps under [Running from a clone](#running-from-a-clone).
3. **Start it.** Type `partingclouds` and press Return. A setup page opens in your browser.
4. **Follow the setup page.** It walks you through choosing where to save, adding a **PartingClouds sync** button to your bookmarks bar, signing in to [icloud.com/photos](https://www.icloud.com/photos/) and clicking that button.
5. **Press Start, then leave it running.** Keep both browser windows and your laptop lid open until it says it has finished. A big library can take a few hours.

When it's done, your photos open in a viewer in your browser, with every comment and like next to them.

**Coming back later:** run `partingclouds` again and click the bookmark. Only new photos and comments are saved. If a sync gets interrupted, start it again: it picks up where it stopped.

On Windows, tick **Add python.exe to PATH** in the Python installer and use Command Prompt instead of Terminal.

## Is it safe?

- **Your password never touches PartingClouds.** You sign in to icloud.com yourself. PartingClouds never sees your Apple ID, password, two-factor codes or cookies.
- **Read-only.** It can only read from iCloud. It can't post, delete, unsubscribe or change sharing.
- **Local only.** Your photos and comments stay on your computer or drive. There's no PartingClouds server, account or tracking.
- **Minimal personal data.** Members' emails and phone numbers are dropped before anything is saved. Only names are kept.
- **Only what you can already see.** Only keep copies of albums you have a right to keep.

## Good to know

- **Shared albums were never full resolution.** Apple shrinks photos in shared albums to about 2048 pixels on the long side and videos to 720p. PartingClouds saves the best copy Apple kept. Your camera originals are only in each person's own Photos library.
- **Nothing gets deleted.** If something disappears from iCloud, PartingClouds marks it as removed and keeps your copy.
- **HEIC photos work in every browser.** Chrome, Brave and Firefox can't show HEIC, so the viewer shows a JPEG copy. The original is untouched.
- **Albums on Apple's newer shared-album protocol aren't supported yet.** PartingClouds skips them and tells you which ones.
- **Your own Photos library isn't included.** PartingClouds is for shared albums only.

## For developers

PartingClouds uses only Python's standard library (3.10 or later), SQLite and plain HTML, CSS and JavaScript, with no build step.

### How it syncs

Apple has no public API for shared albums. The **iCloud bridge** is a bookmark that runs a small script inside your signed-in icloud.com tab. It makes the same read-only requests the Photos web app makes and passes the results to PartingClouds on your computer, which downloads the files. Only five operations are allowed (`webgetalbumslist`, `webgetsharinginfos`, `webgetassetcount`, `webgetassets`, `getcomments`). The local server only accepts posts from its own page that carry its random per-run token.

Albums with **Public Website** turned on can also be saved from their link, without signing in, but public links don't include comments or likes. See [docs/icloud-shared-albums-api.md](docs/icloud-shared-albums-api.md) for what's known about Apple's endpoints.

### Commands

| Command | What it does |
| --- | --- |
| `partingclouds` | Starts PartingClouds and opens it in your browser. `parting` is a short alias. |
| `partingclouds serve` | Starts PartingClouds without opening a browser. |
| `partingclouds list` | Lists the albums in your library, with item and comment counts and when each was last synced. |
| `partingclouds sync LINK` | Saves one album from its public link. |
| `partingclouds sync` | Updates every album saved from a public link. Bookmark-saved albums are updated by clicking the bookmark. |
| `partingclouds probe LINK` | Shows what a public link returns, without downloading anything. `--out FILE` saves the raw response, which contains signed links: keep it private. |

Add `--library PATH` before the command to use a different library folder for that run. Otherwise PartingClouds uses the folder chosen on the setup page, or `~/Pictures/PartingClouds`.

### Running from a clone

```bash
git clone https://github.com/basecommit/partingclouds.git
cd partingclouds
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/partingclouds
```

To run the tests (no network needed):

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

### Library format

```
library.db              albums, items, comments (comment | caption | like), sync runs
media/ab/abcdef….jpg    files, named by SHA-256 so duplicates are stored once
previews/               JPEG copies of HEIC photos (safe to delete)
```

Back up the whole folder. The database is plain SQLite, readable with any SQLite tool.

### Adding another service

Subclass `Provider` in `src/partingclouds/providers/`, implement `accepts`, `normalize_ref` and `fetch_album`, and register it in `providers/__init__.py`. `fetch_album` must raise on any failure: a partial listing would mark good items as removed. Sync, storage and the viewer need no changes.

## License

MIT. See [LICENSE](LICENSE). Copyright © 2026 BaseCommit LLC and the PartingClouds contributors.
