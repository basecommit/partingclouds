import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures import fake_downloader  # noqa: E402

from partingclouds import db  # noqa: E402
from partingclouds.models import RemoteAlbum, RemoteAsset, RemoteComment  # noqa: E402
from partingclouds.providers.base import Provider  # noqa: E402
from partingclouds.sync import sync_album  # noqa: E402
from partingclouds.web import _parse_range, make_handler  # noqa: E402


class StaticProvider(Provider):
    name = "static"

    @classmethod
    def accepts(cls, ref):
        return False

    @classmethod
    def normalize_ref(cls, ref):
        return ref

    def fetch_album(self, external_id):
        return RemoteAlbum(
            id=external_id, title="Beach Week", url="https://example.test/beach",
            assets=[
                RemoteAsset(id="p1", filename="p1.jpg", kind="photo", url="https://cdn.test/p1",
                            caption="sunset", contributor="Ann",
                            comments=[RemoteComment(id="c1", text="gorgeous", author="Bo")]),
                RemoteAsset(id="p2", filename="p2.mov", kind="video", url="https://cdn.test/p2"),
            ],
        )


class ParseRangeTest(unittest.TestCase):
    def test_ranges(self):
        self.assertIsNone(_parse_range(None, 100))
        self.assertEqual(_parse_range("bytes=0-9", 100), (0, 9))
        self.assertEqual(_parse_range("bytes=90-", 100), (90, 99))
        self.assertEqual(_parse_range("bytes=-10", 100), (90, 99))
        self.assertEqual(_parse_range("bytes=50-500", 100), (50, 99))
        self.assertFalse(_parse_range("bytes=200-300", 100))


class ViewerApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.library = Path(cls._tmp.name) / "library"
        conn = db.connect(cls.library)
        sync_album(conn, cls.library, StaticProvider(), "B0beach",
                   downloader=fake_downloader({"https://cdn.test/p1": b"jpegbytes",
                                               "https://cdn.test/p2": b"movbytes"}))
        conn.close()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.library))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._tmp.cleanup()

    def get(self, path, headers=None):
        req = urllib.request.Request(self.base + path, headers=headers or {})
        with urllib.request.urlopen(req) as resp:
            return resp.status, resp.headers, resp.read()

    def test_albums_and_assets(self):
        _, _, body = self.get("/api/albums")
        albums = json.loads(body)
        self.assertEqual(albums[0]["title"], "Beach Week")
        self.assertEqual(albums[0]["asset_count"], 2)
        self.assertEqual(albums[0]["comment_count"], 1)

        _, _, body = self.get(f"/api/albums/{albums[0]['id']}/assets")
        assets = json.loads(body)
        self.assertEqual({a["filename"] for a in assets}, {"p1.jpg", "p2.mov"})
        self.assertNotIn("media_path", assets[0])  # internal paths never leak

    def test_asset_detail_includes_comments(self):
        _, _, body = self.get("/api/albums")
        album_id = json.loads(body)[0]["id"]
        _, _, body = self.get(f"/api/albums/{album_id}/assets")
        p1 = next(a for a in json.loads(body) if a["filename"] == "p1.jpg")
        _, _, body = self.get(f"/api/assets/{p1['id']}")
        detail = json.loads(body)
        self.assertEqual(detail["comments"][0]["text"], "gorgeous")

    def test_search_matches_comments_and_captions(self):
        _, _, body = self.get("/api/search?q=gorgeous")
        self.assertEqual([a["filename"] for a in json.loads(body)], ["p1.jpg"])
        _, _, body = self.get("/api/search?q=sunset")
        self.assertEqual(len(json.loads(body)), 1)
        _, _, body = self.get("/api/search?q=nothing-matches")
        self.assertEqual(json.loads(body), [])

    def test_media_serves_bytes_and_ranges(self):
        _, _, body = self.get("/api/albums")
        album_id = json.loads(body)[0]["id"]
        _, _, body = self.get(f"/api/albums/{album_id}/assets")
        p2 = next(a for a in json.loads(body) if a["filename"] == "p2.mov")

        status, _, body = self.get(f"/media/{p2['id']}")
        self.assertEqual((status, body), (200, b"movbytes"))

        status, headers, body = self.get(f"/media/{p2['id']}", {"Range": "bytes=0-2"})
        self.assertEqual(status, 206)
        self.assertEqual(body, b"mov")
        self.assertEqual(headers["Content-Range"], "bytes 0-2/8")

    def test_path_traversal_and_unknown_ids_are_rejected(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.get("/static/../cli.py")
        self.assertEqual(ctx.exception.code, 404)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.get("/media/999999")
        self.assertEqual(ctx.exception.code, 404)

    def test_index_page_is_served(self):
        status, _, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"PartingClouds", body)


if __name__ == "__main__":
    unittest.main()
