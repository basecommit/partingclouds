"""The contract every cloud service adapter implements.

To add a service (Google Photos, Dropbox, ...), subclass Provider, implement the three
methods, and register the class in providers/__init__.py. Sync, storage and the viewer
do not change.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..models import RemoteAlbum


class ProviderError(Exception):
    pass


class Provider(ABC):
    name: str  # stored in the DB, so never change it once data exists

    @classmethod
    @abstractmethod
    def accepts(cls, ref: str) -> bool:
        """True if this provider recognises a user-supplied album reference (URL or id)."""

    @classmethod
    @abstractmethod
    def normalize_ref(cls, ref: str) -> str:
        """Reduce a URL or pasted reference to the stable external id stored in the DB."""

    @abstractmethod
    def fetch_album(self, external_id: str) -> RemoteAlbum:
        """Return the full album listing. Raise on any failure; never return a partial list."""

    def probe(self, external_id: str) -> dict:
        """Return raw service responses for checking field mappings. Optional; no media is fetched."""
        raise ProviderError(f"{self.name} does not support probe")
