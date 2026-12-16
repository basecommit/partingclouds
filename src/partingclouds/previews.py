"""Browser-friendly copies of photos that browsers can't show.

Chrome, Brave, Edge and Firefox can't display HEIC/HEIF, Apple's photo format. The original
stays untouched in media/; a JPEG copy is made once and kept in previews/<sha[:2]>/<sha>.jpg.
Previews are derived data: deleting the folder is safe, and they are made again as needed.

Conversion uses tools the system already has: `sips` on macOS, else `heif-convert` (libheif)
or ImageMagick. With none of them, the original is served and the viewer shows a placeholder.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from pathlib import Path

NEEDS_PREVIEW = {".heic", ".heif"}
PREVIEW_DIR = "previews"
JPEG_QUALITY = 88


def needs_preview(media_path: str | None) -> bool:
    return bool(media_path) and Path(media_path).suffix.lower() in NEEDS_PREVIEW


def preview_path(library: Path, sha256: str) -> Path:
    return library / PREVIEW_DIR / sha256[:2] / f"{sha256}.jpg"


def _converter() -> list[str] | None:
    """The command prefix for this system: called with [source, destination] appended."""
    if sys.platform == "darwin" and shutil.which("sips"):
        return ["sips", "-s", "format", "jpeg", "-s", "formatOptions", str(JPEG_QUALITY)]
    if shutil.which("heif-convert"):
        return ["heif-convert", "-q", str(JPEG_QUALITY)]
    if shutil.which("magick"):
        return ["magick"]
    return None


def can_convert() -> bool:
    return _converter() is not None


def _command(prefix: list[str], source: Path, dest: Path) -> list[str]:
    if prefix[0] == "sips":
        return [*prefix, str(source), "--out", str(dest)]
    return [*prefix, str(source), str(dest)]


class Previewer:
    """Makes previews on demand; one conversion per file at a time, a few files at once."""

    def __init__(self, library: Path, run=subprocess.run, converter=_converter) -> None:
        self.library = library
        self.run = run
        self.prefix = converter()
        self.slots = threading.BoundedSemaphore(3)
        self.locks: dict[str, threading.Lock] = {}
        self.locks_guard = threading.Lock()

    @property
    def available(self) -> bool:
        return self.prefix is not None

    def get(self, media_path: str, sha256: str) -> Path | None:
        """The preview for a stored file, made now if needed. None if no preview is needed or possible."""
        if not needs_preview(media_path) or not sha256 or not self.available:
            return None
        dest = preview_path(self.library, sha256)
        if dest.is_file():
            return dest
        with self._lock_for(sha256), self.slots:
            if dest.is_file():  # made while we waited
                return dest
            source = self.library / media_path
            if not source.is_file():
                return None
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f".{dest.stem}.tmp.jpg")
            try:
                self.run(_command(self.prefix, source, tmp), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, check=True)
                if not tmp.is_file() or tmp.stat().st_size == 0:
                    return None
                tmp.replace(dest)
            except (OSError, subprocess.SubprocessError):
                return None
            finally:
                tmp.unlink(missing_ok=True)
        return dest

    def warm(self, rows, stop: threading.Event | None = None) -> int:
        """Make missing previews for (media_path, sha256) rows. Returns how many were made."""
        made = 0
        for media_path, sha256 in rows:
            if stop is not None and stop.is_set():
                break
            if not needs_preview(media_path) or not sha256:
                continue
            if preview_path(self.library, sha256).is_file():
                continue
            if self.get(media_path, sha256) is not None:
                made += 1
        return made

    def _lock_for(self, key: str) -> threading.Lock:
        with self.locks_guard:
            return self.locks.setdefault(key, threading.Lock())
