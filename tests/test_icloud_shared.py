import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures import ASSET_URLS, STREAM, FakeTransport  # noqa: E402

from partingclouds.providers import ProviderError  # noqa: E402
from partingclouds.providers.icloud_shared import ICloudSharedAlbumProvider  # noqa: E402

OK = (200, {}, None)


def routes(stream=STREAM, asset_urls=ASSET_URLS, host="p01-sharedstreams.icloud.com"):
    return {
        (host, "webstream"): (200, {}, stream),
        (host, "webasseturls"): (200, {}, asset_urls),
    }


class RefNormalizationTest(unittest.TestCase):
    def test_share_url_yields_token(self):
        ref = "https://www.icloud.com/sharedalbum/#B0abc123XYZ"
        self.assertTrue(ICloudSharedAlbumProvider.accepts(ref))
        self.assertEqual(ICloudSharedAlbumProvider.normalize_ref(ref), "B0abc123XYZ")

    def test_raw_token_is_accepted(self):
        self.assertEqual(ICloudSharedAlbumProvider.normalize_ref("B0abc123"), "B0abc123")
        self.assertTrue(ICloudSharedAlbumProvider.accepts("B0abc123"))

    def test_garbage_is_rejected(self):
        with self.assertRaises(ProviderError):
            ICloudSharedAlbumProvider.normalize_ref("https://www.icloud.com/sharedalbum/")
        self.assertFalse(ICloudSharedAlbumProvider.accepts("https://example.com/photos"))

    def test_link_without_scheme_is_accepted(self):
        ref = "www.icloud.com/sharedalbum/#B0abc123XYZ"
        self.assertTrue(ICloudSharedAlbumProvider.accepts(ref))
        self.assertEqual(ICloudSharedAlbumProvider.normalize_ref(ref), "B0abc123XYZ")

    def test_lookalike_links_are_rejected(self):
        for ref in (
            "https://evil.example/icloud.com/sharedalbum/#B0abc123XYZ",
            "https://icloud.com.evil.example/sharedalbum/#B0abc123XYZ",
            "https://evilicloud.com/sharedalbum/#B0abc123XYZ",
            "https://www.icloud.com@evil.example/sharedalbum/#B0abc123XYZ",
            "ftp://www.icloud.com/sharedalbum/#B0abc123XYZ",
            "https://www.icloud.com/photos/#B0abc123XYZ",
        ):
            with self.subTest(ref=ref):
                self.assertFalse(ICloudSharedAlbumProvider.accepts(ref))
                with self.assertRaises(ProviderError):
                    ICloudSharedAlbumProvider.normalize_ref(ref)


class FetchAlbumTest(unittest.TestCase):
    def test_parses_album_assets_and_comments(self):
        transport = FakeTransport(routes())
        album = ICloudSharedAlbumProvider(transport).fetch_album("B0abc123")

        self.assertEqual(album.title, "Trip to Lisbon")
        self.assertEqual(album.url, "https://www.icloud.com/sharedalbum/#B0abc123")
        by_id = {a.id: a for a in album.assets}
        self.assertEqual(set(by_id), {"G1", "V1", "N1"})

        g1 = by_id["G1"]
        self.assertEqual(g1.url, "https://cvws.example.com/a/G1.JPG")
        self.assertEqual(g1.filename, "G1.jpg")
        self.assertEqual(g1.expected_size, 900)  # largest derivative wins
        self.assertEqual((g1.width, g1.height), (4032, 3024))
        self.assertEqual(g1.contributor, "Ann Lee")
        self.assertEqual(g1.caption, "beach")
        self.assertEqual(sorted(c.id for c in g1.comments), ["C-photo-level", "C9"])
        bo = next(c for c in g1.comments if c.id == "C-photo-level")
        self.assertEqual((bo.author, bo.text), ("Bo Chan", "great light"))

        v1 = by_id["V1"]
        self.assertEqual(v1.kind, "video")
        self.assertEqual(v1.filename, "V1.mov")

    def test_asset_without_derivatives_is_listed_without_url(self):
        album = ICloudSharedAlbumProvider(FakeTransport(routes())).fetch_album("B0abc123")
        n1 = next(a for a in album.assets if a.id == "N1")
        self.assertIsNone(n1.url)
        self.assertIsNone(n1.expected_size)

    def test_asset_urls_requested_only_for_photos_with_derivatives(self):
        transport = FakeTransport(routes())
        ICloudSharedAlbumProvider(transport).fetch_album("B0abc123")
        asset_calls = [body for url, body in transport.calls if url.endswith("/webasseturls")]
        self.assertEqual(len(asset_calls), 1)
        self.assertEqual(sorted(asset_calls[0]["photoGuids"]), ["G1", "V1"])

    def test_follows_http_330_partition_redirect(self):
        transport = FakeTransport({
            ("p01-sharedstreams.icloud.com", "webstream"): (
                330, {}, {"X-Apple-MMe-Host": "p45-sharedstreams.icloud.com:443"}),
            ("p45-sharedstreams.icloud.com", "webstream"): (200, {}, STREAM),
            ("p45-sharedstreams.icloud.com", "webasseturls"): (200, {}, ASSET_URLS),
        })
        album = ICloudSharedAlbumProvider(transport).fetch_album("B0abc123")
        self.assertEqual(len(album.assets), 3)
        hosts_used = [url.split("/")[2] for url, _ in transport.calls]
        self.assertEqual(hosts_used, [
            "p01-sharedstreams.icloud.com",
            "p45-sharedstreams.icloud.com",
            "p45-sharedstreams.icloud.com",
        ])

    def test_redirect_away_from_icloud_is_refused(self):
        for target in ("evil.example", "p45-sharedstreams.icloud.com.evil.example", "x/../evil.example"):
            with self.subTest(target=target):
                transport = FakeTransport({
                    ("p01-sharedstreams.icloud.com", "webstream"): (330, {}, {"X-Apple-MMe-Host": target}),
                })
                with self.assertRaises(ProviderError):
                    ICloudSharedAlbumProvider(transport).fetch_album("B0abc123")
                hosts_used = [url.split("/")[2] for url, _ in transport.calls]
                self.assertEqual(hosts_used, ["p01-sharedstreams.icloud.com"])

    def test_http_error_raises_instead_of_returning_partial_album(self):
        transport = FakeTransport({
            ("p01-sharedstreams.icloud.com", "webstream"): (404, {}, {}),
        })
        with self.assertRaises(ProviderError):
            ICloudSharedAlbumProvider(transport).fetch_album("B0abc123")


class ProbeTest(unittest.TestCase):
    def test_probe_returns_raw_responses_and_describes_them(self):
        from partingclouds.probe import describe

        transport = FakeTransport(routes())
        raw = ICloudSharedAlbumProvider(transport).probe("B0abc123")
        self.assertEqual(raw["webstream"], STREAM)
        self.assertEqual(raw["webasseturls"], ASSET_URLS)
        self.assertEqual(sorted(transport.calls[1][1]["photoGuids"]), ["G1", "V1"])
        # probe downloads no media: only the two sharedstreams operations are called
        self.assertEqual(len(transport.calls), 2)

        report = "\n".join(describe(raw))
        self.assertIn("items: 3 (2 photos, 1 videos)", report)
        self.assertIn("expected but absent: batchDateCreated", report)
        self.assertIn("present but not mapped", report)

    def test_describe_flags_unknown_fields(self):
        from partingclouds.probe import describe

        stream = {"photos": [{"photoGuid": "X", "mysteryField": 1,
                              "derivatives": {"1": {"checksum": "c", "fileSize": 1}}}]}
        report = "\n".join(describe({"host": "h", "webstream": stream, "webasseturls": {}}))
        self.assertIn("mysteryField (int)", report)
        self.assertIn("none in this response", report)  # no comments


if __name__ == "__main__":
    unittest.main()
