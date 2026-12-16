import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures import fake_downloader  # noqa: E402

from partingclouds import config, db  # noqa: E402
from partingclouds.bridge import PROTOCOL_VERSION, BridgeService  # noqa: E402
from partingclouds.keepawake import KeepAwake  # noqa: E402
from partingclouds.web import AppState, make_handler  # noqa: E402


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"PARTINGCLOUDS_CONFIG_DIR": self.tmp.name + "/cfg"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_cli_value_then_saved_choice_then_default(self):
        self.assertEqual(config.resolve_library(None), config.default_library().resolve())
        config.remember_library(Path(self.tmp.name) / "saved")
        self.assertEqual(config.resolve_library(None), (Path(self.tmp.name) / "saved").resolve())
        self.assertEqual(config.resolve_library(Path(self.tmp.name) / "cli"), (Path(self.tmp.name) / "cli").resolve())

    def test_chosen_folder_gets_a_partingclouds_folder_unless_it_is_a_library(self):
        root = Path(self.tmp.name)
        self.assertEqual(config.library_for_chosen_folder(root), (root / "PartingClouds").resolve())
        existing = root / "old-library"
        existing.mkdir()
        (existing / "library.db").write_bytes(b"")
        self.assertEqual(config.library_for_chosen_folder(existing), existing.resolve())

    def test_unplugged_library_is_waited_for_not_replaced(self):
        drive = Path(self.tmp.name) / "Volumes" / "Drive" / "PartingClouds"
        config.remember_library(drive)
        self.assertEqual(config.missing_remembered_library(), drive)

        said, naps = [], []

        def plug_in(_seconds):  # the drive comes back during the second wait
            naps.append(_seconds)
            if len(naps) == 2:
                drive.mkdir(parents=True)
                (drive / "library.db").write_bytes(b"")

        self.assertTrue(config.wait_for_library(drive, sleep=plug_in, echo=said.append))
        self.assertEqual(len(naps), 2)
        self.assertIn("can't find your library folder", said[0])
        self.assertIn(str(drive), said[0])
        self.assertIn("external drive or other storage, plug it in now", said[0])
        self.assertIsNone(config.missing_remembered_library())

    def test_ctrl_c_while_waiting_stops_cleanly(self):
        drive = Path(self.tmp.name) / "gone"

        def interrupted(_seconds):
            raise KeyboardInterrupt

        said = []
        self.assertFalse(config.wait_for_library(drive, sleep=interrupted, echo=said.append))
        self.assertFalse(drive.exists(), "nothing is created in place of the missing folder")

    def test_commands_that_cannot_wait_explain_and_stop(self):
        from contextlib import redirect_stdout
        from io import StringIO

        from partingclouds import cli

        drive = Path(self.tmp.name) / "unplugged"
        config.remember_library(drive)
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["list"]), 1)
        self.assertIn("plug it in now", out.getvalue())
        self.assertFalse(drive.exists())

    def test_plain_sync_skips_albums_saved_through_the_bookmark(self):
        from contextlib import redirect_stdout
        from io import StringIO

        from partingclouds import cli
        from partingclouds.providers import icloud_account as ica

        library = Path(self.tmp.name) / "lib"
        conn = db.connect(library)
        db.upsert_source(conn, ica.PROVIDER_NAME, "G1", "Family", ica.ALBUM_URL)
        conn.commit()
        conn.close()
        out = StringIO()
        with redirect_stdout(out):
            self.assertEqual(cli.main(["--library", str(library), "sync"]), 0)
        self.assertIn("Skipping 1 album(s) saved through the iCloud bookmark", out.getvalue())

    def test_broken_config_is_ignored(self):
        config.config_path().parent.mkdir(parents=True)
        config.config_path().write_text("{not json")
        self.assertEqual(config.load(), {})


class FakeProc:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.running = True

    def poll(self):
        return None if self.running else 0

    def terminate(self):
        self.running = False


class KeepAwakeTest(unittest.TestCase):
    def test_bridge_holds_awake_from_hello_to_done(self):
        started = []

        def popen(cmd, **kw):
            proc = FakeProc(cmd)
            started.append(proc)
            return proc

        awake = KeepAwake(popen=popen)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch("partingclouds.keepawake._command", return_value=["caffeinate"]):
            svc = BridgeService(Path(tmp), fake_downloader({}), echo=lambda *_: None, keep_awake=awake)
            svc.handle("hello", {"protocol": PROTOCOL_VERSION})
            svc.handle("hello", {"protocol": PROTOCOL_VERSION})
            self.assertEqual(len(started), 1, "one hold at a time")
            self.assertTrue(awake.active)
            svc.handle("done", {})
            self.assertFalse(awake.active)
            self.assertFalse(started[0].running)
            svc.close()

    def test_hold_ends_by_itself_when_the_browser_goes_quiet(self):
        proc = FakeProc()
        awake = KeepAwake(idle_seconds=0.05, popen=lambda *a, **k: proc)
        with mock.patch("partingclouds.keepawake._command", return_value=["caffeinate"]):
            awake.start()
        threading.Event().wait(0.3)
        self.assertFalse(proc.running)

    def test_no_helper_on_unsupported_systems(self):
        awake = KeepAwake(popen=mock.Mock(side_effect=AssertionError("should not run")))
        with mock.patch("partingclouds.keepawake._command", return_value=None):
            awake.start()
        self.assertFalse(awake.active)
        awake.stop()


class SettingsEndpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.first = self.root / "first"
        self.first.mkdir()
        self.remembered = []
        bridge = BridgeService(self.first, fake_downloader({}), echo=lambda *_: None)
        self.state = AppState(self.first, bridge, switchable=True, remember=self.remembered.append)
        handler = make_handler(self.first, token="T0K", state=self.state,
                               chooser=lambda: str(self.root / "picked"))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.state.bridge.close()
        self.tmp.cleanup()

    def post(self, method, params, headers=None):
        headers = headers if headers is not None else {"Origin": self.base, "X-PartingClouds-Token": "T0K"}
        req = urllib.request.Request(f"{self.base}/settings/api/{method}", method="POST",
                                     data=json.dumps(params).encode(),
                                     headers={"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as err:
            body = json.loads(err.read() or b"{}")
            err.close()
            return err.code, body

    def get_settings(self):
        with urllib.request.urlopen(f"{self.base}/api/settings") as res:
            return json.loads(res.read())

    def test_switch_library_to_a_chosen_folder(self):
        self.assertEqual(self.get_settings()["library"], str(self.first.resolve()))
        drive = self.root / "drive"
        drive.mkdir()
        status, body = self.post("set_library", {"folder": str(drive)})
        self.assertEqual(status, 200, body)
        new = (drive / "PartingClouds").resolve()
        self.assertEqual(body, {"library": str(new), "existing": False})
        self.assertTrue((new / "library.db").is_file())
        self.assertEqual(self.get_settings()["library"], str(new))
        self.assertEqual(self.remembered, [new])
        self.assertEqual(self.state.bridge.library, new)
        with urllib.request.urlopen(f"{self.base}/api/albums") as res:
            self.assertEqual(json.loads(res.read()), [])

    def test_settings_need_token_and_origin(self):
        drive = self.root / "drive"
        drive.mkdir()
        status, _ = self.post("set_library", {"folder": str(drive)}, headers={"Origin": self.base})
        self.assertEqual(status, 403)
        status, _ = self.post("set_library", {"folder": str(drive)},
                              headers={"Origin": "https://evil.test", "X-PartingClouds-Token": "T0K"})
        self.assertEqual(status, 403)
        self.assertEqual(self.remembered, [])

    def test_missing_or_relative_folders_are_refused(self):
        status, body = self.post("set_library", {"folder": str(self.root / "unplugged-drive")})
        self.assertEqual(status, 400)
        self.assertIn("plugged in", body["error"])
        status, _ = self.post("set_library", {"folder": "relative/path"})
        self.assertEqual(status, 400)

    def test_no_switch_while_syncing(self):
        db.upsert_source(self.state.bridge.conn, "icloud_account", "G1", "Album", "u")
        self.state.bridge.conn.commit()
        self.state.bridge.handle("album_begin", {"albumguid": "G1", "people": []})
        drive = self.root / "drive"
        drive.mkdir()
        status, body = self.post("set_library", {"folder": str(drive)})
        self.assertEqual(status, 400)
        self.assertIn("sync is running", body["error"])

    def test_choose_folder_uses_the_native_picker(self):
        with mock.patch("partingclouds.web.can_choose_folder", return_value=True):
            status, body = self.post("choose_folder", {})
        self.assertEqual((status, body), (200, {"folder": str(self.root / "picked")}))


if __name__ == "__main__":
    unittest.main()
