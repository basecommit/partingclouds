"""Shared fixtures: a fake iCloud shared-album transport and a fake media downloader."""

from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import urlparse

STREAM = {
    "streamName": "Trip to Lisbon",
    "photos": [
        {
            "photoGuid": "G1",
            "mediaAssetType": "image",
            "dateCreated": "2024-05-01T10:00:00Z",
            "contributorFirstName": "Ann",
            "contributorLastName": "Lee",
            "caption": "beach",
            "derivatives": {
                "1": {"checksum": "CK1small", "fileSize": 100, "width": 10, "height": 10},
                "2": {"checksum": "CK1big", "fileSize": 900, "width": 4032, "height": 3024},
            },
            "comments": [
                {"photoGuid": "G1", "commentGuid": "C-photo-level", "commentText": "great light",
                 "contributorFullName": "Bo Chan", "dateCreated": "2024-05-02T08:00:00Z"},
            ],
        },
        {
            "photoGuid": "V1",
            "mediaAssetType": "video",
            "dateCreated": "2024-05-03T09:00:00Z",
            "derivatives": {"1": {"checksum": "CKV", "fileSize": 5000}},
        },
        {"photoGuid": "N1", "derivatives": {}},
    ],
    "comments": [
        {"commentGuid": "C9", "photoGuid": "G1", "commentText": "nice!",
         "contributorFirstName": "Cy", "dateCreated": "2024-05-04T00:00:00Z"},
    ],
}

ASSET_URLS = {
    "items": {
        "CK1big": {"url_location": "cvws.example.com", "url_path": "/a/G1.JPG"},
        "CKV": {"url_location": "cvws.example.com", "url_path": "/v/V1.MOV"},
    }
}


class FakeTransport:
    """Routes (host, operation) to canned (status, headers, body) responses; records calls."""

    def __init__(self, routes: dict):
        self.routes = routes
        self.calls: list[tuple[str, dict]] = []

    def post_json(self, url: str, body: dict):
        self.calls.append((url, body))
        parsed = urlparse(url)
        op = parsed.path.rsplit("/", 1)[-1]
        response = self.routes[(parsed.netloc, op)]
        if callable(response):
            return response(body)
        return response


def fake_downloader(payloads: dict[str, bytes], failures: set[str] | None = None):
    """Return a downloader that writes payloads[url] to dest and returns (sha256, size)."""
    failures = failures or set()
    calls: list[str] = []

    def download(url: str, dest: Path, expected_size: int | None = None):
        calls.append(url)
        if url in failures:
            raise RuntimeError("simulated network failure")
        data = payloads[url]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return hashlib.sha256(data).hexdigest(), len(data)

    download.calls = calls  # type: ignore[attr-defined]
    return download
