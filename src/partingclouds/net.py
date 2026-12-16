"""Small HTTP helpers on the standard library, so the tool has no dependencies."""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from pathlib import Path

USER_AGENT = "partingclouds/0.1 (personal archive tool)"
TIMEOUT_SECONDS = 60


class DownloadError(Exception):
    pass


def _lower_headers(headers) -> dict[str, str]:
    return {k.lower(): v for k, v in headers.items()}


def _parse_json(raw: bytes) -> dict:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


class JsonTransport:
    """POST a JSON body and return (status, lowercase headers, parsed JSON dict).

    Non-2xx statuses are returned, not raised, so callers can handle protocol-specific
    codes such as Apple's HTTP 330 host redirect.
    """

    def post_json(self, url: str, body: dict) -> tuple[int, dict[str, str], dict]:
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode(),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
                return resp.status, _lower_headers(resp.headers), _parse_json(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, _lower_headers(exc.headers), _parse_json(exc.read())


def download(url: str, dest: Path, expected_size: int | None = None) -> tuple[str, int]:
    """Stream url to dest. Returns (sha256 hex, byte count). Deletes dest on any failure."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp, dest.open("wb") as out:
            for chunk in iter(lambda: resp.read(1 << 20), b""):
                out.write(chunk)
                digest.update(chunk)
                size += len(chunk)
        if expected_size is not None and size != expected_size:
            raise DownloadError(f"size mismatch: got {size} bytes, expected {expected_size}")
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return digest.hexdigest(), size
