import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures import fake_downloader  # noqa: E402

from partingclouds import db  # noqa: E402
from partingclouds.models import RemoteAlbum, RemoteAsset  # noqa: E402
from partingclouds.previews import Previewer, needs_preview, preview_path  # noqa: E402
from partingclouds.providers.base import Provider  # noqa: E402
from partingclouds.sync import sync_album  # noqa: E402
from partingclouds.web import AppState, make_handler  # noqa: E402


def fake_convert(calls):
    """Stands in for sips: 'converts' by writing a JPEG marker plus the source bytes."""
    def run(cmd, **kwargs):
        calls.append(cmd)
        source, dest = Path(cmd[-3]), Path(cmd[-1])
        dest.write_bytes(b"JPEG:" + source.read_bytes())
        return subprocess.CompletedProcess(cmd, 0)
    return run


def failing_convert(cmd, **kwargs):
    raise subprocess.CalledProcessError(1, cmd)


SIPS = lambda: ["sips", "-s", "format", "jpeg"]  # noqa: E731


class PhotoProvider(Provider):
    name = "static"

    @classmethod
    def accepts(cls, ref):
        return False

    @classmethod
    def normalize_ref(cls, ref):
        return ref

    def fetch_album(self, external_id):
        return RemoteAlbum(id=external_id, title="Album", url="https://example.test/a", assets=[
            RemoteAsset(id="h1", filename="IMG_1.HEIC", kind="photo", url="https://cdn.test/h1"),
            RemoteAsset(id="j1", filename="IMG_2.jpg", kind="photo", url="https://cdn.test/j1"),
        ])


class PreviewerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.library = Path(self.tmp.name)
        (self.library / "media" / "ab").mkdir(parents=True)
        (self.library / "media" / "ab" / "abc.heic").write_bytes(b"heic-bytes")

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_heic_needs_a_preview(self):
        self.assertTrue(needs_preview("media/ab/abc.heic"))
        self.assertTrue(needs_preview("media/ab/abc.HEIF"))
        self.assertFalse(needs_preview("media/ab/abc.jpg"))
        self.assertFalse(needs_preview(None))

    def test_converts_once_and_caches(self):
        calls = []
        previewer = Previewer(self.library, run=fake_convert(calls), converter=SIPS)
        first = previewer.get("media/ab/abc.heic", "abc")
        self.assertEqual(first, preview_path(self.library, "abc"))
        self.assertEqual(first.read_bytes(), b"JPEG:heic-bytes")
        self.assertEqual(previewer.get("media/ab/abc.heic", "abc"), first)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][-2], "--out")
        self.assertEqual(list(first.parent.glob(".*")), [], "no temp files left behind")

    def test_failed_or_impossible_conversion_returns_none(self):
        self.assertIsNone(Previewer(self.library, run=failing_convert, converter=SIPS)
                          .get("media/ab/abc.heic", "abc"))
        self.assertFalse(preview_path(self.library, "abc").exists())
        self.assertIsNone(Previewer(self.library, converter=lambda: None).get("media/ab/abc.heic", "abc"))

    def test_warm_makes_only_missing_previews(self):
        calls = []
        previewer = Previewer(self.library, run=fake_convert(calls), converter=SIPS)
        rows = [("media/ab/abc.heic", "abc"), ("media/ab/x.jpg", "x"), ("media/ab/abc.heic", "abc")]
        self.assertEqual(previewer.warm(rows), 1)
        self.assertEqual(previewer.warm(rows), 0)
        self.assertEqual(len(calls), 1)

    def test_concurrent_requests_convert_once(self):
        calls = []
        previewer = Previewer(self.library, run=fake_convert(calls), converter=SIPS)
        threads = [threading.Thread(target=previewer.get, args=("media/ab/abc.heic", "abc")) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(calls), 1)


class DisplayEndpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.library = Path(self.tmp.name) / "library"
        conn = db.connect(self.library)
        sync_album(conn, self.library, PhotoProvider(), "A",
                   downloader=fake_downloader({"https://cdn.test/h1": b"heic-bytes",
                                               "https://cdn.test/j1": b"jpeg-bytes"}))
        self.ids = {r["filename"]: r["id"] for r in conn.execute("SELECT id, filename FROM assets")}
        conn.close()
        self.calls = []
        self.state = AppState(self.library)
        self.state.previewer = Previewer(self.library, run=fake_convert(self.calls), converter=SIPS)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.library, state=self.state))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def fetch(self, path):
        with urllib.request.urlopen(self.base + path) as res:
            return res.headers.get("Content-Type"), res.read()

    def test_heic_is_shown_as_jpeg_and_original_stays_available(self):
        heic = self.ids["IMG_1.HEIC"]
        self.assertEqual(self.fetch(f"/media/{heic}/display"), ("image/jpeg", b"JPEG:heic-bytes"))
        ctype, body = self.fetch(f"/media/{heic}")
        self.assertEqual(body, b"heic-bytes")
        self.assertEqual(len(self.calls), 1)

    def test_other_photos_are_served_as_they_are(self):
        jpg = self.ids["IMG_2.jpg"]
        self.assertEqual(self.fetch(f"/media/{jpg}/display"), ("image/jpeg", b"jpeg-bytes"))
        self.assertEqual(self.calls, [])


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("sips"), "needs macOS sips")
class RealSipsTest(unittest.TestCase):
    def test_sips_makes_a_jpeg(self):
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp)
            (library / "media" / "aa").mkdir(parents=True)
            source = library / "media" / "aa" / "aaa.heic"
            # make a small real HEIC with sips itself
            png = library / "in.png"
            png.write_bytes(bytes.fromhex(
                "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de"
                "0000000c49444154789c63f8cfc000000301010018dd8db00000000049454e44ae426082"))
            subprocess.run(["sips", "-s", "format", "heic", str(png), "--out", str(source)],
                           capture_output=True, check=False)
            if not source.is_file():
                self.skipTest("this Mac's sips can't write HEIC")
            preview = Previewer(library).get("media/aa/aaa.heic", "aaa")
            self.assertIsNotNone(preview)
            self.assertEqual(preview.read_bytes()[:2], b"\xff\xd8")


if __name__ == "__main__":
    unittest.main()
