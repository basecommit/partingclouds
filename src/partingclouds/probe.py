"""Compare a raw provider response with the fields the adapter expects.

Prints key names and value types only, never values, so the report is safe to paste
into a bug report or a chat. Use --out to keep the full raw JSON (it contains signed
download URLs and the share token, so treat it as private).
"""

from __future__ import annotations

from collections import defaultdict

PHOTO_FIELDS = {
    "photoGuid", "derivatives", "mediaAssetType", "dateCreated", "batchDateCreated",
    "caption", "contributorFirstName", "contributorLastName", "contributorFullName", "comments",
}
DERIVATIVE_FIELDS = {"checksum", "fileSize", "width", "height"}
COMMENT_FIELDS = {
    "commentGuid", "guid", "photoGuid", "commentText", "comment", "text", "dateCreated",
    "batchDateCreated", "contributorFirstName", "contributorLastName", "contributorFullName",
}
URL_ITEM_FIELDS = {"url_location", "url_path", "url_expiry"}


def _collect(dicts) -> dict[str, set[str]]:
    types: dict[str, set[str]] = defaultdict(set)
    for d in dicts:
        if isinstance(d, dict):
            for key, value in d.items():
                types[key].add(type(value).__name__)
    return types


def _section(title: str, dicts: list, expected: set[str]) -> list[str]:
    found = _collect(dicts)
    lines = [f"{title} ({len(dicts)} seen)"]
    if not dicts:
        lines.append("  none in this response")
        return lines
    lines.append("  present: " + (", ".join(
        f"{k} ({'/'.join(sorted(found[k]))})" for k in sorted(found) if k in expected) or "-"))
    missing = sorted(expected - set(found))
    lines.append("  expected but absent: " + (", ".join(missing) or "-"))
    unmapped = sorted(set(found) - expected)
    lines.append("  present but not mapped by the adapter: " + (", ".join(
        f"{k} ({'/'.join(sorted(found[k]))})" for k in unmapped) or "-"))
    return lines


def describe(raw: dict) -> list[str]:
    """Shape report. "Expected but absent" is normal for alternate names (e.g. guid vs
    commentGuid); what matters is whether the core fields are present and types look right."""
    stream = raw.get("webstream") or {}
    photos = [p for p in (stream.get("photos") or []) if isinstance(p, dict)]
    comments = [c for c in (stream.get("comments") or []) if isinstance(c, dict)]
    photo_comments = [c for p in photos for c in (p.get("comments") or []) if isinstance(c, dict)]
    derivatives = [d for p in photos for d in (p.get("derivatives") or {}).values()]
    url_items = [i for i in ((raw.get("webasseturls") or {}).get("items") or {}).values()]

    kinds = defaultdict(int)
    for p in photos:
        kinds["video" if "video" in str(p.get("mediaAssetType", "")).lower() else "photo"] += 1

    lines = [
        f"host: {raw.get('host')}",
        f"album name present: {bool(stream.get('streamName'))}",
        f"top-level keys: {', '.join(sorted(stream)) or '-'}",
        f"items: {len(photos)} ({kinds['photo']} photos, {kinds['video']} videos)",
        f"photos with a downloadable derivative: "
        f"{sum(1 for p in photos if p.get('derivatives'))}",
        "",
    ]
    lines += _section("photo records", photos, PHOTO_FIELDS)
    lines += [""]
    lines += _section("derivative records", derivatives, DERIVATIVE_FIELDS)
    lines += [""]
    lines += _section("comments (top-level and per-photo)", comments + photo_comments, COMMENT_FIELDS)
    lines += [""]
    lines += _section("asset URL records", url_items, URL_ITEM_FIELDS)
    return lines
