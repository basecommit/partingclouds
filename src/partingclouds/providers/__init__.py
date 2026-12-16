from .base import Provider, ProviderError
from .icloud_shared import ICloudSharedAlbumProvider

PROVIDER_CLASSES: list[type[Provider]] = [ICloudSharedAlbumProvider]


def provider_for_ref(ref: str) -> Provider:
    for cls in PROVIDER_CLASSES:
        if cls.accepts(ref):
            return cls()
    raise ProviderError(f"no provider recognises {ref!r}")


def provider_by_name(name: str) -> Provider:
    for cls in PROVIDER_CLASSES:
        if cls.name == name:
            return cls()
    raise ProviderError(f"unknown provider {name!r}; is its adapter registered?")
