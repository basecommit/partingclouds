"""Local viewer and browser-bridge endpoint.

Binds to 127.0.0.1 by default. The viewer only reads the local library. The bridge API
(POST /bridge/api/<method>) accepts data pushed from the user's signed-in icloud.com tab
via the /bridge page; see bridge.py.

Every request must name this server in its Host header (defeats DNS rebinding). Bridge
API calls must also come from this server's own origin and carry the per-process token
embedded in the /bridge page, so other websites cannot write into the library. The setup
page's settings calls (POST /settings/api/<method>: choose_folder, set_library) are guarded
the same way.
"""

from __future__ import annotations

import html
import json
import mimetypes
import secrets
import shutil
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import config, db
from .bridge import BridgeError, BridgeService
from .keepawake import KeepAwake
from .previews import Previewer, needs_preview, preview_path

STATIC_DIR = (Path(__file__).parent / "static").resolve()
MAX_BRIDGE_BODY = 64 * 1024 * 1024
TOKEN_HEADER = "X-PartingClouds-Token"


def _asset_json(row) -> dict:
    data = dict(row)
    data["has_media"] = bool(data.get("has_media"))
    data["removed_upstream"] = bool(data.get("removed_upstream"))
    data.pop("media_path", None)  # internal paths never leave the server
    return data


class SettingsError(Exception):
    pass


class AppState:
    """The library being served, and the bridge writing into it. Swappable from the setup page."""

    def __init__(self, library: Path, bridge: BridgeService | None = None, *,
                 switchable: bool = False, keep_awake: KeepAwake | None = None,
                 remember=config.remember_library) -> None:
        self.library = library.resolve()
        self.bridge = bridge
        self.switchable = switchable
        self.keep_awake = keep_awake
        self.remember = remember
        self.lock = threading.Lock()
        self.previewer = Previewer(self.library)

    def switch(self, folder: Path) -> dict:
        if not self.switchable:
            raise SettingsError("this server's library can't be changed from the page")
        if not folder.is_absolute():
            raise SettingsError("choose a full folder path, such as /Volumes/MyDrive/Photos")
        if not folder.expanduser().is_dir():
            raise SettingsError(f"{folder} doesn't exist or isn't a folder (is the drive plugged in?)")
        new = config.library_for_chosen_folder(folder)
        existing = (new / "library.db").is_file()
        with self.lock:
            if self.bridge is not None and (self.bridge.busy or self.bridge.lock.locked()):
                raise SettingsError("a sync is running; change the folder after it finishes")
            try:
                new.mkdir(parents=True, exist_ok=True)
                db.connect(new).close()
            except OSError as exc:
                raise SettingsError(f"can't save to {new}: {exc.strerror or exc}") from exc
            if new != self.library:
                if self.bridge is not None:
                    self.bridge.close()
                    self.bridge = BridgeService(new, keep_awake=self.keep_awake)
                self.library = new
                self.previewer = Previewer(new)
            self.remember(new)
        return {"library": str(new), "existing": existing}


def can_choose_folder() -> bool:
    return sys.platform == "darwin" and shutil.which("osascript") is not None


def choose_folder_dialog() -> str | None:
    """Show the macOS folder picker. Returns a path, or None if cancelled."""
    script = ('POSIX path of (choose folder with prompt '
              '"Choose where PartingClouds saves your albums (an external drive is fine)")')
    try:
        out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired):
        return None
    path = out.stdout.strip()
    return path or None


def make_handler(library: Path, bridge: BridgeService | None = None,
                 token: str | None = None, state: AppState | None = None,
                 chooser=choose_folder_dialog) -> type[BaseHTTPRequestHandler]:
    state = state or AppState(library, bridge)
    token = token or secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        server_version = "partingclouds"

        def log_message(self, format, *args) -> None:  # keep the terminal quiet
            pass

        def _host_ok(self) -> bool:
            port = self.server.server_address[1]
            bound = self.server.server_address[0]
            allowed = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}", f"{bound}:{port}"}
            return self.headers.get("Host", "") in allowed

        def do_GET(self) -> None:
            if not self._host_ok():
                return self._send(403, b"unknown host", "text/plain; charset=utf-8")
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            try:
                if not parts:
                    return self._static("index.html")
                if parts == ["bridge"]:
                    return self._bridge_page()
                if parts[0] == "static" and len(parts) == 2:
                    return self._static(parts[1])
                if parts[0] == "media" and len(parts) == 2:
                    return self._media(int(parts[1]))
                if parts[0] == "media" and len(parts) == 3 and parts[2] == "display":
                    return self._media(int(parts[1]), display=True)
                if parts == ["api", "settings"]:
                    return self._json(self._settings())
                if parts[0] == "api":
                    return self._api(parts[1:], parse_qs(parsed.query))
                return self._send(404, b"not found", "text/plain; charset=utf-8")
            except ValueError:
                return self._send(400, b"bad request", "text/plain; charset=utf-8")

        # --- bridge ------------------------------------------------------------

        def _bridge_page(self) -> None:
            page = (STATIC_DIR / "bridge.html").read_text(encoding="utf-8")
            page = page.replace("{{TOKEN}}", html.escape(token, quote=True))
            page = page.replace("{{BRIDGE}}", "1" if state.bridge is not None else "0")
            self._send(200, page.encode(), "text/html; charset=utf-8")

        def do_POST(self) -> None:
            if not self._host_ok():
                return self._send(403, b"unknown host", "text/plain; charset=utf-8")
            parts = [p for p in urlparse(self.path).path.split("/") if p]
            if len(parts) != 3 or parts[:2] not in (["bridge", "api"], ["settings", "api"]):
                return self._send(404, b"not found", "text/plain; charset=utf-8")
            bridge = state.bridge
            if parts[0] == "bridge" and bridge is None:
                return self._json_status(503, {"error": "bridge disabled on this server"})
            expected_origin = f"http://{self.headers.get('Host', '')}"
            if self.headers.get("Origin") != expected_origin:
                return self._json_status(403, {"error": "wrong origin"})
            if not secrets.compare_digest(self.headers.get(TOKEN_HEADER, ""), token):
                return self._json_status(403, {"error": "missing or wrong bridge token; reload the /bridge page"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                return self._json_status(400, {"error": "bad Content-Length"})
            if length <= 0 or length > MAX_BRIDGE_BODY:
                return self._json_status(413, {"error": "body missing or too large"})
            try:
                params = json.loads(self.rfile.read(length))
            except ValueError:
                return self._json_status(400, {"error": "body is not JSON"})
            if parts[0] == "settings":
                return self._settings_post(parts[2], params)
            try:
                result = bridge.handle(parts[2], params)
            except BridgeError as exc:
                return self._json_status(400, {"error": str(exc)})
            except Exception as exc:  # report, keep serving
                return self._json_status(500, {"error": f"{type(exc).__name__}: {exc}"})
            return self._json_status(200, result)

        # --- settings ------------------------------------------------------------

        def _settings(self) -> dict:
            return {
                "library": str(state.library),
                "can_change": state.switchable,
                "can_choose": state.switchable and can_choose_folder(),
                "keeps_awake": state.keep_awake is not None and _keeps_awake_here(),
            }

        def _settings_post(self, method: str, params) -> None:
            if not isinstance(params, dict):
                return self._json_status(400, {"error": "params must be an object"})
            if method == "choose_folder":
                if not (state.switchable and can_choose_folder()):
                    return self._json_status(400, {"error": "no folder picker on this system"})
                return self._json_status(200, {"folder": chooser()})
            if method == "set_library":
                folder = params.get("folder")
                if not isinstance(folder, str) or not folder.strip():
                    return self._json_status(400, {"error": "folder is required"})
                try:
                    return self._json_status(200, state.switch(Path(folder.strip()).expanduser()))
                except SettingsError as exc:
                    return self._json_status(400, {"error": str(exc)})
            return self._json_status(404, {"error": f"unknown setting {method!r}"})

        def _json_status(self, status: int, data) -> None:
            body = json.dumps(data, ensure_ascii=False).encode()
            self._send(status, body, "application/json; charset=utf-8")

        # --- API ---------------------------------------------------------------

        def _api(self, parts: list[str], query: dict[str, list[str]]) -> None:
            conn = db.connect(state.library)
            try:
                if parts == ["albums"]:
                    return self._json([dict(r) for r in db.list_albums(conn)])
                if len(parts) == 3 and parts[0] == "albums" and parts[2] == "assets":
                    return self._json([_asset_json(r) for r in db.list_assets(conn, int(parts[1]))])
                if len(parts) == 2 and parts[0] == "assets":
                    row = db.get_asset(conn, int(parts[1]))
                    if row is None:
                        return self._send(404, b"no such item", "text/plain; charset=utf-8")
                    data = _asset_json(row)
                    data["comments"] = [dict(c) for c in db.comments_for(conn, row["id"])]
                    return self._json(data)
                if parts == ["search"]:
                    q = query.get("q", [""])[0].strip()
                    rows = db.search_assets(conn, q) if q else []
                    return self._json([_asset_json(r) for r in rows])
                return self._send(404, b"not found", "text/plain; charset=utf-8")
            finally:
                conn.close()

        def _json(self, data) -> None:
            body = json.dumps(data, ensure_ascii=False).encode()
            self._send(200, body, "application/json; charset=utf-8", cache="no-store")

        # --- static files and media -------------------------------------------

        def _static(self, name: str) -> None:
            path = (STATIC_DIR / name).resolve()
            if path.parent != STATIC_DIR or not path.is_file():
                return self._send(404, b"not found", "text/plain; charset=utf-8")
            ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            self._send(200, path.read_bytes(), ctype, cache="no-cache")

        def _media(self, asset_id: int, display: bool = False) -> None:
            """The stored file, or with display=True a copy every browser can show (HEIC -> JPEG)."""
            library, previewer = state.library, state.previewer
            conn = db.connect(library)
            try:
                row = db.get_asset(conn, asset_id)
            finally:
                conn.close()
            if row is None or not row["media_path"]:
                return self._send(404, b"no local copy", "text/plain; charset=utf-8")
            path = (library / row["media_path"]).resolve()
            if library not in path.parents or not path.is_file():
                return self._send(404, b"no local copy", "text/plain; charset=utf-8")
            if display and needs_preview(row["media_path"]):
                preview = previewer.get(row["media_path"], row["sha256"])
                if preview is not None:
                    path = preview

            ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            size = path.stat().st_size
            start, end, status = 0, size - 1, 200
            byte_range = _parse_range(self.headers.get("Range"), size)
            if byte_range is False:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            if byte_range is not None:
                start, end = byte_range
                status = 206

            length = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Cache-Control", "private, max-age=3600")
            self.end_headers()
            with path.open("rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(1 << 16, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def _send(self, status: int, body: bytes, ctype: str, cache: str = "no-store") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(body)

    return Handler


def _parse_range(header: str | None, size: int):
    """Return (start, end) for a single byte range, None for no range, False if unsatisfiable."""
    if not header or not header.startswith("bytes="):
        return None
    spec = header[len("bytes="):].split(",")[0].strip()
    first, _, last = spec.partition("-")
    try:
        if first == "":
            n = int(last)
            if n <= 0:
                return False
            start, end = max(size - n, 0), size - 1
        else:
            start = int(first)
            end = int(last) if last else size - 1
    except ValueError:
        return None
    end = min(end, size - 1)
    if start >= size or start > end:
        return False
    return start, end


def _keeps_awake_here() -> bool:
    return (sys.platform == "darwin" and shutil.which("caffeinate") is not None) or \
        (sys.platform.startswith("linux") and shutil.which("systemd-inhibit") is not None)


def already_running(host: str, port: int) -> bool:
    """Is a PartingClouds server already answering on this port?"""
    from urllib.request import urlopen

    try:
        with urlopen(f"http://{host}:{port}/api/settings", timeout=2) as res:
            return res.headers.get("Server", "").startswith("partingclouds")
    except OSError:
        return False


def serve(library: Path, host: str = "127.0.0.1", port: int = 8765, *,
          open_page: str | None = None, switchable: bool = False) -> int:
    url = f"http://{host}:{port}"
    try:
        keep_awake = KeepAwake()
        bridge = BridgeService(library, keep_awake=keep_awake)
        state = AppState(library, bridge, switchable=switchable, keep_awake=keep_awake)
        httpd = ThreadingHTTPServer((host, port), make_handler(library, state=state))
    except OSError as exc:
        if open_page is not None and already_running(host, port):
            print(f"PartingClouds is already running. Opening {url}{open_page}")
            webbrowser.open(url + open_page)
            return 0
        print(f"Can't start PartingClouds on port {port}: {exc.strerror or exc}. "
              "Another program may be using it; try --port 8766.")
        return 1

    print("PartingClouds is running.")
    print(f"  Viewer:            {url}/")
    print(f"  Set up and sync:   {url}/bridge")
    print(f"  Saving to:         {state.library}")
    print("Keep this window open while you sync or browse. Press Ctrl-C to stop.")
    # Started after the lines above, so its messages don't land in the middle of them.
    stop_warming = threading.Event()
    _start_preview_warmup(state, stop_warming)
    if open_page is not None:
        threading.Timer(0.5, webbrowser.open, args=(url + open_page,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_warming.set()
        httpd.server_close()
        if state.bridge is not None:
            state.bridge.close()
    return 0


def _start_preview_warmup(state: AppState, stop: threading.Event) -> None:
    """Make HEIC previews in the background so the viewer doesn't wait for them."""
    previewer = state.previewer
    if not previewer.available:
        return
    conn = db.connect(state.library)
    try:
        rows = [(r["media_path"], r["sha256"]) for r in conn.execute(
            "SELECT media_path, sha256 FROM assets WHERE media_path IS NOT NULL "
            "AND (lower(media_path) LIKE '%.heic' OR lower(media_path) LIKE '%.heif')")]
    finally:
        conn.close()
    missing = [r for r in rows if r[1] and not preview_path(previewer.library, r[1]).is_file()]
    if not missing:
        return
    print(f"Making browser-friendly copies of {len(missing)} HEIC photos in the background.")

    def work() -> None:
        made = previewer.warm(missing, stop)
        if not stop.is_set():
            print(f"HEIC copies done ({made} made).")

    threading.Thread(target=work, name="heic-previews", daemon=True).start()
