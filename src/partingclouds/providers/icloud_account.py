"""Parse what the browser bridge sends from a signed-in iCloud session.

The bridge (static/bridge-client.js) runs inside the user's icloud.com tab, calls Apple's
shared-album endpoints, and posts trimmed responses here. This module is pure: it turns
those payloads into provider-neutral models and never talks to the network.

Field names and meanings are documented in docs/icloud-shared-albums-api.md.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from datetime import datetime, timezone
from pathlib import PurePosixPath
from urllib.parse import quote

from ..models import RemoteAsset, RemoteComment

PROVIDER_NAME = "icloud_account"
ALBUM_URL = "https://www.icloud.com/photos/#/sharedalbums/"
APPLE_EPOCH_OFFSET = 978307200  # seconds from 1970-01-01 to 2001-01-01

# Best first. resOriginal is the file as Apple stores it for the album.
RESOURCE_PREFERENCE = (
    "resOriginal", "resVidFull", "resJPEGFull", "resJPEGLarge", "resVidMed", "resJPEGMed",
    "resVidSmall",
)
FILE_TYPE_SUFFIX = {
    "public.jpeg": ".jpg",
    "public.heic": ".heic",
    "public.heif": ".heif",
    "public.png": ".png",
    "public.tiff": ".tiff",
    "com.compuserve.gif": ".gif",
    "public.mpeg-4": ".mp4",
    "com.apple.quicktime-movie": ".mov",
    "com.apple.m4v-video": ".m4v",
}
DATA_CLASS = {1: "photo", 2: "video", 3: "audio"}
COMMENT_TYPE_LIKE = "1"


# --- small helpers -----------------------------------------------------------

def _field(record: dict, name: str):
    value = (record.get("fields") or {}).get(name)
    return value.get("value") if isinstance(value, dict) else None


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def apple_time_to_iso(value) -> str | None:
    """Comment timestamps: seconds since 2001-01-01 UTC, as a decimal string."""
    try:
        return _iso(datetime.fromtimestamp(float(value) + APPLE_EPOCH_OFFSET, timezone.utc))
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def epoch_ms_to_iso(value) -> str | None:
    """CloudKit TIMESTAMP fields and album dates: milliseconds since 1970 (seconds if small)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number > 1e11:  # milliseconds
        number /= 1000
    try:
        return _iso(datetime.fromtimestamp(number, timezone.utc))
    except (OverflowError, OSError, ValueError):
        return None


def _decode_b64_text(value) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return base64.b64decode(value, validate=False).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


def _safe_filename(name: str | None) -> str | None:
    if not name:
        return None
    name = PurePosixPath(name.replace("\\", "/")).name
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return name or None


# --- people -------------------------------------------------------------------

def people_map(people: list[dict] | None, caller: dict | None = None) -> dict[str, str]:
    """personid -> display name. The bridge already strips emails and phone numbers."""
    names: dict[str, str] = {}
    for person in [*(people or []), *([caller] if caller else [])]:
        if not isinstance(person, dict) or not person.get("personid"):
            continue
        name = person.get("fullname") or " ".join(
            p for p in (person.get("firstname"), person.get("lastname")) if p
        )
        if name:
            names[str(person["personid"])] = name
    return names


# --- comments -----------------------------------------------------------------

def parse_comment(raw: dict, people: dict[str, str]) -> RemoteComment:
    comment_type = str(raw.get("commenttype", "0"))
    if comment_type == COMMENT_TYPE_LIKE:
        kind = "like"
    elif str(raw.get("iscaption", "")) == "1":
        kind = "caption"
    else:
        kind = "comment"
    person = str(raw["personid"]) if raw.get("personid") else None
    author = people.get(person) if person else None
    if not author:
        author = raw.get("fullname") or " ".join(
            p for p in (raw.get("firstname"), raw.get("lastname")) if p
        ) or None
    position = raw.get("commentposition")
    if position is not None:
        comment_id = f"{comment_type}-{position}"
    else:
        fingerprint = "|".join(str(raw.get(k, "")) for k in ("personid", "commenttimestamp", "comment"))
        comment_id = "h-" + hashlib.sha256(fingerprint.encode()).hexdigest()[:24]
    return RemoteComment(
        id=comment_id,
        text=str(raw.get("comment") or ""),
        author=author,
        author_id=person,
        kind=kind,
        created_at=apple_time_to_iso(raw.get("commenttimestamp")),
        raw=raw,
    )


# --- items --------------------------------------------------------------------

def _best_resource(master: dict) -> tuple[str, dict] | None:
    for prefix in RESOURCE_PREFERENCE:
        value = _field(master, f"{prefix}Res")
        if isinstance(value, dict) and value.get("downloadURL"):
            return prefix, value
    return None


def _strip_urls(fields: dict) -> dict:
    """Keep record metadata for provenance, minus short-lived signed URLs and key material."""
    out = {}
    for name, wrapper in (fields or {}).items():
        if isinstance(wrapper, dict) and isinstance(wrapper.get("value"), dict):
            value = {k: v for k, v in wrapper["value"].items()
                     if k not in ("downloadURL", "wrappingKey", "pcsInfo")}
            out[name] = {**wrapper, "value": value}
        else:
            out[name] = wrapper
    return out


def _record_meta(record: dict) -> dict:
    """The record's own change markers, kept to learn whether any of them move when
    someone comments, so unchanged items could skip their comment lookup. Only the
    names of other top-level keys are kept, never their values."""
    def stamp(key: str):
        part = record.get(key)
        return part.get("timestamp") if isinstance(part, dict) else None

    return {
        "recordChangeTag": record.get("recordChangeTag"),
        "created": stamp("created"),
        "modified": stamp("modified"),
        "keys": sorted(k for k in record if k != "fields"),
    }


def parse_items(records: list[dict], comments_by_asset: dict[str, list | None],
                people: dict[str, str], reused: frozenset[str] | set[str] = frozenset(),
                ) -> tuple[list[RemoteAsset], list[str]]:
    """Return (assets, problems). A problem means some upstream data was not readable.

    `reused` names items whose comments were deliberately not re-read (a resumed run).
    """
    masters = {r.get("recordName"): r for r in records if r.get("recordType") == "CPLMaster"}
    assets: list[RemoteAsset] = []
    problems: list[str] = []

    for record in records:
        if record.get("recordType") != "CPLAsset" or not record.get("recordName"):
            continue
        asset_id = record["recordName"]
        master_ref = _field(record, "masterRef") or {}
        master = masters.get(master_ref.get("recordName") if isinstance(master_ref, dict) else None)
        if master is None:
            problems.append(f"{asset_id}: master record missing from the page")
            master = {}

        resource = _best_resource(master)
        prefix, value = resource if resource else (None, {})
        file_type = _field(master, f"{prefix}FileType") if prefix else None
        suffix = FILE_TYPE_SUFFIX.get(str(file_type), "")
        data_class = DATA_CLASS.get(_int(_field(master, "dataClassType")))
        kind = data_class or ("video" if suffix in (".mp4", ".mov", ".m4v") else "photo")

        filename = _safe_filename(
            _decode_b64_text(_field(master, "filenameEnc")) or _decode_b64_text(_field(record, "filenameEnc"))
        )
        if not filename:
            filename = f"{asset_id}{suffix or '.bin'}"
        elif suffix and not PurePosixPath(filename).suffix:
            filename += suffix

        url = value.get("downloadURL") if value else None
        if url and "${f}" in url:
            url = url.replace("${f}", quote(filename))

        raw_comments = comments_by_asset.get(asset_id)
        comments_status = "fetched"
        if asset_id in reused:
            comments_status, raw_comments = "reused", []
        elif raw_comments is None:
            problems.append(f"{asset_id}: comments could not be fetched")
            comments_status, raw_comments = "failed", []
        comments = [parse_comment(c, people) for c in raw_comments if isinstance(c, dict)]
        caption = next((c.text for c in comments if c.kind == "caption" and c.text), None)
        if caption is None:
            caption = _decode_b64_text(_field(record, "captionEnc"))

        # The resource's own "size" is 0 in live data; the real size is <prefix>FileSize.
        expected_size = _int(_field(master, f"{prefix}FileSize")) if prefix else None
        if not expected_size:
            expected_size = _int(value.get("size")) if value else None
        expected_size = expected_size or None  # 0 means unknown, never "empty file"

        contributor_id = _field(record, "contributedBy")
        assets.append(RemoteAsset(
            id=asset_id,
            filename=filename,
            kind=kind,
            url=url,
            expected_size=expected_size,
            width=_int(_field(master, f"{prefix}Width")) if prefix else None,
            height=_int(_field(master, f"{prefix}Height")) if prefix else None,
            taken_at=epoch_ms_to_iso(_field(master, "originalCreationDate"))
                     or epoch_ms_to_iso(_field(record, "addedDate")),
            contributor=people.get(str(contributor_id)) if contributor_id else None,
            contributor_id=str(contributor_id) if contributor_id else None,
            caption=caption,
            batch_id=_field(record, "batchGroupId") or _field(record, "assetBatchId"),
            comments=comments,
            comments_status=comments_status,
            raw={
                "resource": prefix,
                "record": _record_meta(record),
                "asset": _strip_urls(record.get("fields") or {}),
                "master": _strip_urls(master.get("fields") or {}),
                "masterRecordName": master.get("recordName"),
            },
        ))
    return assets, problems
