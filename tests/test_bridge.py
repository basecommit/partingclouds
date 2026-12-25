import base64
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures import fake_downloader  # noqa: E402

from partingclouds import db  # noqa: E402
from partingclouds.bridge import PROTOCOL_VERSION, BridgeError, BridgeService  # noqa: E402
from partingclouds.providers import icloud_account as ica  # noqa: E402
from partingclouds.web import make_handler  # noqa: E402


def _b64(text):
    return base64.b64encode(text.encode()).decode()


def asset_pair(n, *, kind=2, url=None, filename=None, contributor="P2"):
    url = url or f"https://cvws.icloud-content.com/item{n}?e=1&s=x"
    asset = {
        "recordName": f"A{n}", "recordType": "CPLAsset",
        "fields": {
            "masterRef": {"value": {"recordName": f"M{n}"}, "type": "REFERENCE"},
            "contributedBy": {"value": contributor, "type": "STRING"},
            "addedDate": {"value": 1634000000000, "type": "TIMESTAMP"},
            "batchGroupId": {"value": "batch-1", "type": "STRING"},
        },
    }
    suffix_type = "public.mpeg-4" if kind == 2 else "public.jpeg"
    master = {
        "recordName": f"M{n}", "recordType": "CPLMaster",
        "fields": {
            "dataClassType": {"value": kind, "type": "INT64"},
            "filenameEnc": {"value": _b64(filename or f"IMG_{n}"), "type": "BYTES"},
            "originalCreationDate": {"value": 1633000000000, "type": "TIMESTAMP"},
            "resOriginalRes": {"value": {"downloadURL": url, "size": 4, "wrappingKey": "secret"},
                               "type": "ASSETID"},
            "resOriginalFileType": {"value": suffix_type, "type": "STRING"},
            "resOriginalWidth": {"value": 720, "type": "INT64"},
            "resOriginalHeight": {"value": 1280, "type": "INT64"},
            "resVidSmallRes": {"value": {"downloadURL": "https://small", "size": 1}, "type": "ASSETID"},
        },
    }
    return [asset, master]


COMMENTS = [
    {"personid": "P1", "comment": "Silent night", "commenttype": "0", "iscaption": "1",
     "commentposition": "1", "commenttimestamp": "656000000.5"},
    {"personid": "P2", "comment": "", "commenttype": "1", "commentposition": "2",
     "commenttimestamp": "656000100"},
    {"personid": "P3", "comment": "lovely", "commenttype": "0", "commentposition": "3",
     "commenttimestamp": "656000200"},
]
PEOPLE = [
    {"personid": "P1", "fullname": "Ann Example"},
    {"personid": "P2", "firstname": "Bo", "lastname": "Sample"},
]


class ParseTest(unittest.TestCase):
    def test_comment_kinds_names_and_times(self):
        people = ica.people_map(PEOPLE, {"personid": "P3", "fullname": "Me Myself"})
        parsed = [ica.parse_comment(c, people) for c in COMMENTS]
        self.assertEqual([c.kind for c in parsed], ["caption", "like", "comment"])
        self.assertEqual([c.author for c in parsed], ["Ann Example", "Bo Sample", "Me Myself"])
        self.assertEqual(parsed[0].created_at, "2021-10-15T14:13:20.500000Z")
        self.assertEqual(parsed[1].id, "1-2")
        self.assertEqual(parsed[1].author_id, "P2")

    def test_items_pick_original_and_strip_secrets(self):
        records = asset_pair(1)
        assets, problems = ica.parse_items(records, {"A1": COMMENTS}, ica.people_map(PEOPLE))
        self.assertEqual(problems, [])
        (a,) = assets
        self.assertEqual(a.url, "https://cvws.icloud-content.com/item1?e=1&s=x")
        self.assertEqual(a.filename, "IMG_1.mp4")
        self.assertEqual(a.kind, "video")
        self.assertEqual((a.width, a.height, a.expected_size), (720, 1280, 4))
        self.assertEqual(a.contributor, "Bo Sample")
        self.assertEqual(a.caption, "Silent night")
        self.assertEqual(a.batch_id, "batch-1")
        self.assertTrue(a.taken_at.startswith("2021-09-30"))
        raw = json.dumps(a.raw)
        self.assertNotIn("downloadURL", raw)
        self.assertNotIn("secret", raw)

    def test_size_comes_from_file_size_field_and_zero_means_unknown(self):
        records = asset_pair(1)
        records[1]["fields"]["resOriginalRes"]["value"]["size"] = 0  # as seen live
        assets, _ = ica.parse_items(records, {"A1": []}, {})
        self.assertIsNone(assets[0].expected_size)
        records[1]["fields"]["resOriginalFileSize"] = {"value": 26027765, "type": "NUMBER_INT64"}
        assets, _ = ica.parse_items(records, {"A1": []}, {})
        self.assertEqual(assets[0].expected_size, 26027765)

    def test_filename_cannot_escape(self):
        assets, _ = ica.parse_items(asset_pair(1, filename="../../etc/passwd", kind=1), {"A1": []}, {})
        self.assertEqual(assets[0].filename, "passwd.jpg")

    def test_record_change_markers_are_kept_without_identities(self):
        records = asset_pair(1)
        records[0].update({
            "recordChangeTag": "tag7",
            "created": {"timestamp": 1000, "userRecordName": "_owner", "deviceID": "dev"},
            "modified": {"timestamp": 2000, "userRecordName": "_owner", "deviceID": "dev"},
        })
        assets, _ = ica.parse_items(records, {"A1": []}, {})
        meta = assets[0].raw["record"]
        self.assertEqual((meta["recordChangeTag"], meta["created"], meta["modified"]), ("tag7", 1000, 2000))
        self.assertIn("modified", meta["keys"])
        self.assertNotIn("_owner", json.dumps(meta))
        self.assertNotIn("dev", json.dumps({k: v for k, v in meta.items() if k != "keys"}))

    def test_missing_comments_and_master_are_problems(self):
        records = asset_pair(1)[:1]  # master missing
        assets, problems = ica.parse_items(records, {"A1": None}, {})
        self.assertEqual(len(assets), 1)
        self.assertIsNone(assets[0].url)
        self.assertEqual(len(problems), 2)


def album_meta(guid="G1", name="Christmas Carols", ctag="c1", **extra):
    return {"albumguid": guid, "name": name, "sharingtype": "owned", "albumctag": ctag, **extra}


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.library = Path(self.tmp.name)
        self.payloads = {f"https://cvws.icloud-content.com/item{n}?e=1&s=x": f"vid{n}".encode()
                         for n in range(1, 4)}
        self.downloader = fake_downloader(self.payloads)
        self.svc = BridgeService(self.library, self.downloader, echo=lambda *_: None)

    def tearDown(self):
        self.svc.close()
        self.tmp.cleanup()

    def run_album(self, guid, pairs, comments, complete=True, ctag="c1"):
        self.svc.handle("album_begin", {"albumguid": guid, "people": PEOPLE})
        records = [r for p in pairs for r in p]
        self.svc.handle("album_items", {"albumguid": guid, "records": records, "comments": comments})
        return self.svc.handle("album_end", {"albumguid": guid, "complete": complete, "ctag": ctag})

    def test_full_flow_then_unchanged_album_is_skipped(self):
        self.assertEqual(self.svc.handle("hello", {"protocol": PROTOCOL_VERSION})["protocol"], PROTOCOL_VERSION)
        plan = self.svc.handle("plan", {"albums": [album_meta()]})
        self.assertEqual([a["albumguid"] for a in plan["sync"]], ["G1"])

        result = self.run_album("G1", [asset_pair(1), asset_pair(2)], {"A1": COMMENTS, "A2": []})
        self.assertEqual(result["status"], "ok")
        self.assertEqual((result["seen"], result["downloaded"], result["comments_new"]), (2, 2, 3))

        conn = db.connect(self.library)
        (album,) = db.list_albums(conn)
        self.assertEqual((album["comment_count"], album["like_count"]), (1, 1))
        self.assertEqual(album["sharing_type"], "owned")
        conn.close()

        plan = self.svc.handle("plan", {"albums": [album_meta()]})
        self.assertEqual((plan["sync"], plan["unchanged"]), ([], 1))
        plan = self.svc.handle("plan", {"albums": [album_meta(ctag="c2")]})
        self.assertEqual(len(plan["sync"]), 1)

    def test_new_session_closes_a_run_whose_tab_went_silent(self):
        self.svc.handle("plan", {"albums": [album_meta()]})
        self.svc.handle("album_begin", {"albumguid": "G1", "people": PEOPLE})
        self.svc.handle("album_items", {"albumguid": "G1", "records": list(asset_pair(1)), "comments": {"A1": []}})
        # the tab stops; later the user clicks the bookmark again
        self.svc.handle("hello", {"protocol": PROTOCOL_VERSION})

        conn = db.connect(self.library)
        (run,) = conn.execute("SELECT status, assets_seen, errors FROM sync_runs").fetchall()
        self.assertEqual(run["status"], "partial")
        self.assertIn("browser stopped", run["errors"])
        plan = self.svc.handle("plan", {"albums": [album_meta()]})
        self.assertEqual(len(plan["sync"]), 1, "an unfinished album is synced again")
        conn.close()

    def test_removal_only_after_complete_listing(self):
        self.svc.handle("plan", {"albums": [album_meta()]})
        self.run_album("G1", [asset_pair(1), asset_pair(2)], {"A1": [], "A2": []})
        partial = self.run_album("G1", [asset_pair(1)], {"A1": []}, complete=False)
        self.assertEqual((partial["status"], partial["removed"]), ("partial", 0))
        full = self.run_album("G1", [asset_pair(1)], {"A1": []})
        self.assertEqual(full["removed"], 1)

    def test_failed_comments_block_removal_and_keep_album_dirty(self):
        self.svc.handle("plan", {"albums": [album_meta()]})
        result = self.run_album("G1", [asset_pair(1)], {"A1": None})
        self.assertEqual(result["status"], "partial")
        plan = self.svc.handle("plan", {"albums": [album_meta()]})
        self.assertEqual(len(plan["sync"]), 1)  # ctag not recorded, so it is retried

    def test_plan_skips_min_os_and_filters_and_records_migration(self):
        plan = self.svc.handle("plan", {"filter": "carol", "albums": [
            album_meta(),
            album_meta("G2", "Beach", "x"),
            album_meta("G3", "Carols 2", "y", requiresminimumos=True, migrationState=1,
                       migrationExpungeDate=1767225600000),
        ]})
        self.assertEqual([a["albumguid"] for a in plan["sync"]], ["G1"])
        self.assertEqual([a["albumguid"] for a in plan["skipped"]], ["G3"])
        self.assertEqual(plan["not_selected"], 1)
        self.assertIsNone(db.get_source(self.svc.conn, ica.PROVIDER_NAME, "G2"))
        row = db.get_source(self.svc.conn, ica.PROVIDER_NAME, "G3")
        self.assertEqual((row["migration_state"], row["migration_expunge_at"]), ("1", "2026-01-01T00:00:00Z"))

    def test_filter_ignores_quote_style_case_and_spacing(self):
        albums = [album_meta("G1", "September \u201926"), album_meta("G2", "September '25"),
                  album_meta("G3", "Grandparents\u2019  Visit")]
        cases = {"september '26": ["G1"], "SEPTEMBER \u201925": ["G2"], "september": ["G1", "G2"],
                 "grandparents' visit": ["G3"], "  september   '26 ": ["G1"]}
        for typed, expected in cases.items():
            with self.subTest(typed=typed):
                plan = self.svc.handle("plan", {"filter": typed, "albums": albums, "full": True})
                self.assertEqual(sorted(a["albumguid"] for a in plan["sync"]), expected)

    def interrupted_run(self, comments):
        """A run that read A1 and A2 (with these comments) and then the tab went silent."""
        self.svc.handle("album_begin", {"albumguid": "G1", "people": PEOPLE})
        records = asset_pair(1) + asset_pair(2)
        self.svc.handle("album_items", {"albumguid": "G1", "records": records, "comments": comments})
        self.svc.handle("hello", {"protocol": PROTOCOL_VERSION})

    def test_resumed_run_offers_items_whose_comments_were_just_read(self):
        self.svc.handle("plan", {"albums": [album_meta()]})
        self.assertEqual(self.svc.handle("album_begin", {"albumguid": "G1"})["recent"], [],
                         "a first run has nothing to reuse")
        self.svc.handle("hello", {"protocol": PROTOCOL_VERSION})
        # A2's comments failed, so only A1 counts as checked.
        self.interrupted_run({"A1": COMMENTS, "A2": None})

        begun = self.svc.handle("album_begin", {"albumguid": "G1", "people": PEOPLE})
        self.assertEqual(begun["recent"], ["A1"])
        records = asset_pair(1) + asset_pair(2) + asset_pair(3)
        # The browser skips A1's comments; it also claims A3, which was never checked.
        saved = self.svc.handle("album_items", {
            "albumguid": "G1", "records": records, "comments": {"A2": []},
            "reused": ["A1", "A3"]})
        self.assertEqual(saved["downloaded"], 1, "only the new item is downloaded")
        self.assertTrue(any("A3: comments could not be fetched" in e for e in saved["errors"]),
                        "a reuse claim the server did not offer counts as missing comments")
        result = self.svc.handle("album_end", {"albumguid": "G1", "complete": True, "ctag": "c1"})
        self.assertEqual(result["removed"], 0)

        conn = db.connect(self.library)
        a1 = conn.execute("SELECT id, caption FROM assets WHERE provider_asset_id = 'A1'").fetchone()
        self.assertEqual(a1["caption"], "Silent night", "the caption from the comments is kept")
        kept = conn.execute("SELECT COUNT(*) FROM comments WHERE asset_id = ? AND removed_upstream = 0",
                            (a1["id"],)).fetchone()[0]
        self.assertEqual(kept, 3, "reused comments are not marked removed")
        conn.close()

    def test_nothing_is_reused_after_a_complete_run_or_a_day(self):
        self.svc.handle("plan", {"albums": [album_meta()]})
        self.run_album("G1", [asset_pair(1)], {"A1": COMMENTS})
        self.assertEqual(self.svc.handle("album_begin", {"albumguid": "G1"})["recent"], [],
                         "after a complete run the album changed, so every comment is read again")
        self.svc.handle("hello", {"protocol": PROTOCOL_VERSION})

        self.interrupted_run({"A1": COMMENTS, "A2": []})
        conn = db.connect(self.library)
        (source_id,) = conn.execute("SELECT id FROM sources").fetchone()
        self.assertEqual(sorted(db.recently_checked_assets(conn, source_id)), ["A1", "A2"])
        later = datetime.now(timezone.utc) + timedelta(hours=25)
        self.assertEqual(db.recently_checked_assets(conn, source_id, now=later), [])
        conn.close()

    def test_protocol_errors(self):
        with self.assertRaises(BridgeError):
            self.svc.handle("hello", {"protocol": 99})
        with self.assertRaises(BridgeError):
            self.svc.handle("album_items", {"albumguid": "nope"})
        with self.assertRaises(BridgeError):
            self.svc.handle("delete_everything", {})


class EndpointTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        library = Path(self.tmp.name)
        self.svc = BridgeService(library, fake_downloader({}), echo=lambda *_: None)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(library, self.svc, token="T0K"))
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.svc.close()
        self.tmp.cleanup()

    def post(self, headers):
        req = urllib.request.Request(f"{self.base}/bridge/api/hello", method="POST",
                                     data=json.dumps({"protocol": PROTOCOL_VERSION}).encode(),
                                     headers={"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req) as res:
                return res.status
        except urllib.error.HTTPError as err:
            err.close()
            return err.code

    def test_token_and_origin_required(self):
        origin = {"Origin": self.base}
        self.assertEqual(self.post({**origin, "X-PartingClouds-Token": "T0K"}), 200)
        self.assertEqual(self.post({**origin, "X-PartingClouds-Token": "wrong"}), 403)
        self.assertEqual(self.post({"Origin": "https://evil.test", "X-PartingClouds-Token": "T0K"}), 403)
        self.assertEqual(self.post({"X-PartingClouds-Token": "T0K"}), 403)

    def test_bad_host_rejected(self):
        self.assertEqual(self.post({"Host": "attacker.test", "Origin": "http://attacker.test",
                                    "X-PartingClouds-Token": "T0K"}), 403)

    def test_bridge_page_carries_token(self):
        with urllib.request.urlopen(f"{self.base}/bridge") as res:
            page = res.read().decode()
        self.assertIn('content="T0K"', page)
        self.assertIn('name="partingclouds-bridge" content="1"', page)


if __name__ == "__main__":
    unittest.main()
