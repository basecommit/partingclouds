import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures import fake_downloader  # noqa: E402

from partingclouds import db  # noqa: E402
from partingclouds.models import RemoteAlbum, RemoteAsset, RemoteComment  # noqa: E402
from partingclouds.providers.base import Provider  # noqa: E402
from partingclouds.sync import sync_album  # noqa: E402


class FakeProvider(Provider):
    name = "fake"

    def __init__(self):
        self.album = RemoteAlbum(id="A1", title="Fake Album", url="https://example.test/a")

    @classmethod
    def accepts(cls, ref):
        return ref.startswith("fake:")

    @classmethod
    def normalize_ref(cls, ref):
        return ref.removeprefix("fake:")

    def fetch_album(self, external_id):
        return self.album


def url_for(asset_id):
    return f"https://cdn.test/{asset_id}"


def asset(asset_id, payload_bytes, comments=()):
    return RemoteAsset(id=asset_id, filename=f"{asset_id}.jpg", kind="photo",
                       url=url_for(asset_id), expected_size=len(payload_bytes),
                       comments=list(comments))


class SyncTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.library = Path(self._tmp.name) / "library"
        self.conn = db.connect(self.library)
        self.provider = FakeProvider()

    def tearDown(self):
        self.conn.close()
        self._tmp.cleanup()

    def sync(self, payloads, failures=None):
        dl = fake_downloader(payloads, failures)
        report = sync_album(self.conn, self.library, self.provider, "A1", downloader=dl)
        return report, dl

    def asset_row(self, asset_id):
        return self.conn.execute(
            "SELECT * FROM assets WHERE provider_asset_id = ?", (asset_id,)).fetchone()

    def test_first_sync_downloads_everything_and_stores_comments(self):
        self.provider.album.assets = [
            asset("p1", b"one", [RemoteComment(id="c1", text="hi", author="Ann")]),
            asset("p2", b"two"),
        ]
        payloads = {url_for("p1"): b"one", url_for("p2"): b"two"}
        report, dl = self.sync(payloads)

        self.assertEqual(report.status, "ok")
        self.assertEqual((report.seen, report.downloaded, report.comments_new), (2, 2, 1))
        self.assertEqual(len(dl.calls), 2)
        row = self.asset_row("p1")
        self.assertTrue((self.library / row["media_path"]).is_file())
        self.assertEqual(row["size"], 3)
        comment = self.conn.execute("SELECT * FROM comments").fetchone()
        self.assertEqual((comment["author"], comment["text"]), ("Ann", "hi"))

    def test_resync_is_idempotent_and_skips_existing_media(self):
        self.provider.album.assets = [asset("p1", b"one")]
        payloads = {url_for("p1"): b"one"}
        self.sync(payloads)
        report, dl = self.sync(payloads)
        self.assertEqual(report.downloaded, 0)
        self.assertEqual(dl.calls, [])
        count = self.conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0]
        self.assertEqual(count, 1)

    def test_new_comment_is_picked_up_on_later_sync(self):
        self.provider.album.assets = [asset("p1", b"one")]
        payloads = {url_for("p1"): b"one"}
        self.sync(payloads)
        self.provider.album.assets = [
            asset("p1", b"one", [RemoteComment(id="late", text="added later")])]
        report, _ = self.sync(payloads)
        self.assertEqual(report.comments_new, 1)

    def test_item_dropped_upstream_is_flagged_not_deleted(self):
        self.provider.album.assets = [asset("p1", b"one"), asset("p2", b"two")]
        payloads = {url_for("p1"): b"one", url_for("p2"): b"two"}
        self.sync(payloads)

        self.provider.album.assets = [asset("p1", b"one")]  # p2 deleted from the shared album
        report, _ = self.sync(payloads)

        self.assertEqual(report.removed, 1)
        gone = self.asset_row("p2")
        self.assertEqual(gone["removed_upstream"], 1)
        self.assertTrue((self.library / gone["media_path"]).is_file())  # local copy kept
        self.assertEqual(self.asset_row("p1")["removed_upstream"], 0)

    def test_reappearing_item_clears_removed_flag(self):
        self.provider.album.assets = [asset("p1", b"one")]
        payloads = {url_for("p1"): b"one"}
        self.sync(payloads)
        self.provider.album.assets = []
        self.sync(payloads)
        self.provider.album.assets = [asset("p1", b"one")]
        self.sync(payloads)
        self.assertEqual(self.asset_row("p1")["removed_upstream"], 0)

    def test_identical_content_is_stored_once(self):
        self.provider.album.assets = [asset("p1", b"same"), asset("p2", b"same")]
        payloads = {url_for("p1"): b"same", url_for("p2"): b"same"}
        self.sync(payloads)
        media_files = list((self.library / "media").rglob("*.jpg"))
        self.assertEqual(len(media_files), 1)
        self.assertEqual(self.asset_row("p1")["media_path"], self.asset_row("p2")["media_path"])

    def test_failed_download_is_reported_then_retried(self):
        self.provider.album.assets = [asset("p1", b"one"), asset("p2", b"two")]
        payloads = {url_for("p1"): b"one", url_for("p2"): b"two"}
        report, _ = self.sync(payloads, failures={url_for("p2")})

        self.assertEqual(report.status, "partial")
        self.assertEqual(report.downloaded, 1)
        self.assertTrue(any("simulated network failure" in e for e in report.errors))
        failed = self.asset_row("p2")
        self.assertIsNone(failed["media_path"])  # metadata kept, media pending
        self.assertEqual(failed["removed_upstream"], 0)

        report, dl = self.sync(payloads)  # retry succeeds
        self.assertEqual(report.status, "ok")
        self.assertEqual(dl.calls, [url_for("p2")])
        self.assertIsNotNone(self.asset_row("p2")["media_path"])

    def test_missing_download_url_is_an_error_not_a_removal(self):
        self.provider.album.assets = [
            RemoteAsset(id="p1", filename="p1.jpg", kind="photo", url=None)]
        report, _ = self.sync({})
        self.assertEqual(report.status, "partial")
        self.assertEqual(self.asset_row("p1")["removed_upstream"], 0)

    def test_failed_album_listing_changes_nothing(self):
        self.provider.album.assets = [asset("p1", b"one")]
        self.sync({url_for("p1"): b"one"})

        class Broken(FakeProvider):
            def fetch_album(self, external_id):
                raise RuntimeError("listing failed")

        with self.assertRaises(RuntimeError):
            sync_album(self.conn, self.library, Broken(), "A1", downloader=fake_downloader({}))
        self.assertEqual(self.asset_row("p1")["removed_upstream"], 0)


if __name__ == "__main__":
    unittest.main()
