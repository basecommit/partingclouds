"""Adapter for iCloud shared albums (the "Shared Albums" feature in Apple Photos).

Apple has no public API for shared albums. This uses the same JSON endpoints the
icloud.com web viewer calls:

  POST https://<host>/<token>/sharedstreams/webstream        -> album, photos, comments
  POST https://<host>/<token>/sharedstreams/webasseturls    -> download URLs for photos

The host is a partition (p01, p45, ...). Apple answers HTTP 330 with the correct host,
which this adapter follows. The endpoints are undocumented and can change. Field names
below are the ones the web viewer uses as far as known. The unit tests use fixtures, so
the first sync of a real album is the real verification. Check the counts it reports
against what the Photos app shows.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections import defaultdict
from urllib.parse import urlparse

from ..models import RemoteAlbum, RemoteAsset, RemoteComment
from ..net import JsonTransport
from .base import Provider, ProviderError

ASSET_BATCH_SIZE = 25
MAX_HOST_HOPS = 3
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]+")  # newer tokens contain '-' (e.g. D2…-WJD…); older ones are B0 + base62
VIDEO_SUFFIXES = {".mov", ".mp4", ".m4v"}


HOSTNAME_RE = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")


def _is_icloud_host(host: str | None) -> bool:
    host = (host or "").lower()
    return HOSTNAME_RE.fullmatch(host) is not None and (host == "icloud.com" or host.endswith(".icloud.com"))


def _looks_like_url(ref: str) -> bool:
    return "://" in ref or "/" in ref


def _share_link(ref: str):
    """The parsed link if ref is an icloud.com shared album link (scheme optional), else None."""
    if not _looks_like_url(ref):
        return None
    link = urlparse(ref if "://" in ref else f"https://{ref}")
    if link.scheme not in ("http", "https") or not _is_icloud_host(link.hostname):
        return None
    if "sharedalbum" not in link.path.split("/"):
        return None
    return link


class ICloudSharedAlbumProvider(Provider):
    name = "icloud_shared"
    default_host = "p01-sharedstreams.icloud.com"

    def __init__(self, transport: JsonTransport | None = None) -> None:
        self.transport = transport or JsonTransport()

    @classmethod
    def accepts(cls, ref: str) -> bool:
        ref = ref.strip()
        return _share_link(ref) is not None or (ref.startswith("B0") and TOKEN_RE.fullmatch(ref) is not None)
        # raw tokens without a URL are accepted only in the B0 form, to avoid guessing on other strings

    @classmethod
    def normalize_ref(cls, ref: str) -> str:
        ref = ref.strip()
        # Share links look like https://www.icloud.com/sharedalbum/#B0AbCdEf; the token is the fragment.
        if _looks_like_url(ref):
            link = _share_link(ref)
            if link is None:
                raise ProviderError(f"not an iCloud shared album link: {ref!r}")
            token = link.fragment
        else:
            token = ref
        token = token.lstrip("#")
        if not TOKEN_RE.fullmatch(token or ""):
            raise ProviderError(f"could not find an iCloud share token in {ref!r}")
        return token

    def fetch_album(self, external_id: str) -> RemoteAlbum:
        token = self.normalize_ref(external_id)
        stream, host = self._call(self.default_host, token, "webstream", {"streamCtag": None})

        photos = [p for p in (stream.get("photos") or []) if p.get("photoGuid")]
        comments: dict[str, list[RemoteComment]] = defaultdict(list)
        for raw in stream.get("comments") or []:
            if raw.get("photoGuid"):
                comments[raw["photoGuid"]].append(_parse_comment(raw, raw["photoGuid"]))
        for photo in photos:
            for raw in photo.get("comments") or []:
                comments[photo["photoGuid"]].append(_parse_comment(raw, photo["photoGuid"]))

        picks: dict[str, tuple[str, dict]] = {}
        for photo in photos:
            pick = _largest_derivative(photo.get("derivatives") or {})
            if pick:
                picks[photo["photoGuid"]] = pick
        urls, host = self._asset_urls(host, token, picks)

        assets = []
        for photo in photos:
            guid = photo["photoGuid"]
            kind = _kind(photo)
            pick = picks.get(guid)
            derivative = pick[1] if pick else {}
            url = urls.get(guid)
            suffix = os.path.splitext(urlparse(url).path)[1].lower() if url else ""
            if not suffix or len(suffix) > 6:
                suffix = ".mov" if kind == "video" else ".jpg"
            assets.append(
                RemoteAsset(
                    id=guid,
                    filename=f"{guid}{suffix}",
                    kind=kind,
                    url=url,
                    expected_size=_int(derivative.get("fileSize")),
                    width=_int(derivative.get("width")),
                    height=_int(derivative.get("height")),
                    taken_at=photo.get("dateCreated") or photo.get("batchDateCreated"),
                    contributor=_contributor(photo),
                    caption=photo.get("caption") or None,
                    comments=comments.get(guid, []),
                    raw=photo,
                )
            )

        return RemoteAlbum(
            id=token,
            title=stream.get("streamName") or "Untitled shared album",
            url=f"https://www.icloud.com/sharedalbum/#{token}",
            assets=assets,
        )

    def probe(self, external_id: str) -> dict:
        """Raw webstream plus one webasseturls batch. Makes two requests and downloads no media."""
        token = self.normalize_ref(external_id)
        stream, host = self._call(self.default_host, token, "webstream", {"streamCtag": None})
        guids = [
            p["photoGuid"] for p in stream.get("photos") or []
            if p.get("photoGuid") and _largest_derivative(p.get("derivatives") or {})
        ][:ASSET_BATCH_SIZE]
        asset_urls: dict = {}
        if guids:
            asset_urls, host = self._call(host, token, "webasseturls", {"photoGuids": guids})
        return {"host": host, "webstream": stream, "webasseturls": asset_urls}

    def _call(self, host: str, token: str, op: str, body: dict) -> tuple[dict, str]:
        """Call one sharedstreams operation, following partition redirects. Returns (data, host)."""
        for _ in range(MAX_HOST_HOPS):
            status, headers, data = self.transport.post_json(
                f"https://{host}/{token}/sharedstreams/{op}", body
            )
            if status == 330:
                new_host = data.get("X-Apple-MMe-Host") or headers.get("x-apple-mme-host")
                if not new_host:
                    raise ProviderError(f"{op}: host redirect without a target host")
                host = str(new_host).split(":")[0].lower()
                if not _is_icloud_host(host):
                    # The share token is the album's only secret: never send it anywhere but Apple.
                    raise ProviderError(f"{op}: refusing to follow a redirect to {host!r}, which is not icloud.com")
                continue
            if status != 200:
                raise ProviderError(f"{op} failed with HTTP {status}")
            return data, host
        raise ProviderError(f"{op}: too many host redirects")

    def _asset_urls(self, host: str, token: str,
                    picks: dict[str, tuple[str, dict]]) -> tuple[dict[str, str], str]:
        guids = list(picks)
        urls: dict[str, str] = {}
        for start in range(0, len(guids), ASSET_BATCH_SIZE):
            batch = guids[start:start + ASSET_BATCH_SIZE]
            data, host = self._call(host, token, "webasseturls", {"photoGuids": batch})
            items = data.get("items") or {}
            for guid in batch:
                item = items.get(picks[guid][0]) or {}
                if item.get("url_location") and item.get("url_path"):
                    urls[guid] = f"https://{item['url_location']}{item['url_path']}"
        return urls, host


def _parse_comment(raw: dict, photo_guid: str) -> RemoteComment:
    # Comment field names are inferred, not confirmed against a live response yet.
    text = raw.get("commentText") or raw.get("comment") or raw.get("text") or ""
    created = raw.get("dateCreated") or raw.get("batchDateCreated")
    author = _contributor(raw)
    comment_id = raw.get("commentGuid") or raw.get("guid")
    if not comment_id:
        fingerprint = "|".join(str(x or "") for x in (photo_guid, created, author, text))
        comment_id = hashlib.sha256(fingerprint.encode()).hexdigest()[:32]
    return RemoteComment(id=str(comment_id), text=str(text), author=author,
                         created_at=created, raw=raw)


def _largest_derivative(derivatives: dict) -> tuple[str, dict] | None:
    candidates = [
        (d["checksum"], d) for d in derivatives.values()
        if isinstance(d, dict) and d.get("checksum")
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda c: _int(c[1].get("fileSize")) or 0)


def _kind(photo: dict) -> str:
    media = str(photo.get("mediaAssetType") or "").lower()
    return "video" if "video" in media else "photo"


def _contributor(obj: dict) -> str | None:
    full = obj.get("contributorFullName")
    if full:
        return full
    parts = [obj.get("contributorFirstName"), obj.get("contributorLastName")]
    return " ".join(p for p in parts if p) or None


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
