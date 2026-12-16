"""Where PartingClouds keeps its settings, and where the library lives by default.

The only setting so far is the library folder, so people can choose it once (from the setup
page or with --library) and then just run `partingclouds`.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

LIBRARY_DIR_NAME = "PartingClouds"


def config_dir() -> Path:
    override = os.environ.get("PARTINGCLOUDS_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "PartingClouds"
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "PartingClouds"
    return Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "partingclouds"


def config_path() -> Path:
    return config_dir() / "config.json"


def load() -> dict:
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(data: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def default_library() -> Path:
    pictures = Path.home() / "Pictures"
    return (pictures if pictures.is_dir() else Path.home()) / LIBRARY_DIR_NAME


def library_from_config() -> Path | None:
    value = load().get("library")
    return Path(value) if isinstance(value, str) and value else None


def resolve_library(cli_value: Path | None) -> Path:
    """--library wins, then the saved choice, then ~/Pictures/PartingClouds."""
    chosen = cli_value or library_from_config() or default_library()
    return chosen.expanduser().resolve()


def missing_remembered_library() -> Path | None:
    """The saved library folder, if it holds no library right now (say, its drive is unplugged)."""
    remembered = library_from_config()
    if remembered is None:
        return None
    remembered = remembered.expanduser()
    return None if (remembered / "library.db").is_file() else remembered


def missing_library_message(folder: Path, *, waiting: bool) -> str:
    lines = [
        "PartingClouds can't find your library folder:",
        f"    {folder}",
        "",
        "If you saved your photos to an external drive or other storage, plug it in now.",
    ]
    if waiting:
        lines += [
            "PartingClouds will carry on by itself as soon as the folder is back.",
            "",
            "To use a different folder instead, press Ctrl-C and run:",
        ]
    else:
        lines += ["Then run this again. To use a different folder instead, run:"]
    lines.append('    partingclouds --library "/path/to/folder"')
    return "\n".join(lines)


def wait_for_library(folder: Path, *, poll_seconds: float = 2.0, sleep=None, echo=print) -> bool:
    """Wait until the library folder is back. False if the person pressed Ctrl-C."""
    import time

    sleep = sleep or time.sleep
    echo(missing_library_message(folder, waiting=True))
    try:
        while not (folder / "library.db").is_file():
            sleep(poll_seconds)
    except KeyboardInterrupt:
        echo("\nStopped. Nothing was changed.")
        return False
    echo(f"Found it. Opening {folder}")
    return True


def remember_library(library: Path) -> None:
    data = load()
    data["library"] = str(library)
    save(data)


def library_for_chosen_folder(folder: Path) -> Path:
    """A folder someone picked: use it if it already holds a library, else a PartingClouds folder inside it."""
    folder = folder.expanduser()
    if (folder / "library.db").is_file() or folder.name == LIBRARY_DIR_NAME:
        return folder.resolve()
    return (folder / LIBRARY_DIR_NAME).resolve()
