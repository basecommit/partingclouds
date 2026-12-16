"""Provider-neutral shapes. Every provider maps its own API into these."""

from __future__ import annotations

from dataclasses import dataclass, field


COMMENT_KINDS = ("comment", "caption", "like")


@dataclass
class RemoteComment:
    id: str
    text: str
    author: str | None = None
    created_at: str | None = None
    kind: str = "comment"  # one of COMMENT_KINDS; likes have empty text
    author_id: str | None = None  # provider's stable person id, when it has one
    raw: dict = field(default_factory=dict)


@dataclass
class RemoteAsset:
    id: str
    filename: str
    kind: str  # "photo" or "video"
    url: str | None  # None means the provider listed it but gave no download link
    expected_size: int | None = None
    width: int | None = None
    height: int | None = None
    taken_at: str | None = None
    contributor: str | None = None
    caption: str | None = None
    contributor_id: str | None = None
    batch_id: str | None = None  # items posted together (one "post" in the Photos app)
    comments: list[RemoteComment] = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    # "failed": the comments could not be read this time. "reused": not re-read because they
    # were checked recently (a resumed run); the stored comments and caption are kept as is.
    comments_status: str = "fetched"  # fetched | failed | reused


@dataclass
class RemoteAlbum:
    id: str  # provider's stable identifier for the album
    title: str
    url: str
    assets: list[RemoteAsset] = field(default_factory=list)
