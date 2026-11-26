"""Acquiring the documentation bundle.

This is the only networked component in the system, and it never runs on the
diagnosis path -- it is invoked by ``scripts/snapshot_docs.py`` to refresh a
local cache. The bundle version is recorded so a diagnosis can state which
documentation version it was produced against.
"""

from __future__ import annotations

import io
import json
import tarfile
import urllib.request
from abc import ABC, abstractmethod
from typing import Any

from app.domain.errors import DocumentationError
from app.net import headers as net_headers

_REGISTRY_URL = "https://registry.npmjs.org/{package}/-/{basename}-{version}.tgz"
_BUNDLE_MEMBER = "package/data/eps.json"
_REQUIRED_TOP_LEVEL = ("meta", "topics", "apis", "recipes")


class DocumentationSource(ABC):
    """Where a raw documentation bundle comes from."""

    @abstractmethod
    def fetch(self) -> dict[str, Any]: ...


class EpsNpmBundleSource(DocumentationSource):
    """Reads the baked bundle out of the published npm package tarball.

    The EPS documentation is distributed as ``package/data/eps.json`` inside
    ``@ekoindia/eps-context-mcp``. Pinning the version keeps a diagnosis
    reproducible: an auto-updating source could silently change a verdict
    between two runs of the same input.
    """

    def __init__(self, package: str, version: str, *, timeout: int = 60) -> None:
        self.package = package
        self.version = version
        self.timeout = timeout

    def _url(self) -> str:
        basename = self.package.split("/")[-1]
        return _REGISTRY_URL.format(
            package=self.package, basename=basename, version=self.version
        )

    def fetch(self) -> dict[str, Any]:
        url = self._url()
        try:
            request = urllib.request.Request(url, headers=net_headers())
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = response.read()
        except Exception as exc:  # network, HTTP, DNS -- all equally fatal here
            raise DocumentationError(f"could not download {url}: {exc}") from exc

        try:
            with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tar:
                member = tar.extractfile(_BUNDLE_MEMBER)
                if member is None:
                    raise DocumentationError(
                        f"{_BUNDLE_MEMBER} not found in {self.package}@{self.version}"
                    )
                raw = json.loads(member.read().decode("utf-8"))
        except DocumentationError:
            raise
        except Exception as exc:
            raise DocumentationError(f"could not read bundle from {url}: {exc}") from exc

        validate_bundle(raw)
        return raw


class LocalFileSource(DocumentationSource):
    """An already-downloaded bundle. Used by tests and by offline refreshes."""

    def __init__(self, path: str) -> None:
        self.path = path

    def fetch(self) -> dict[str, Any]:
        try:
            with open(self.path, encoding="utf-8") as handle:
                raw = json.load(handle)
        except FileNotFoundError as exc:
            raise DocumentationError(f"bundle not found at {self.path}") from exc
        except json.JSONDecodeError as exc:
            raise DocumentationError(f"bundle at {self.path} is not valid JSON: {exc}") from exc
        validate_bundle(raw)
        return raw


def validate_bundle(raw: Any) -> None:
    """Fail loudly, and say what we actually saw.

    A silently-changed upstream shape would degrade every documentation-backed
    rule to UNCONFIRMED, which is far harder to notice than a startup error.
    """
    if not isinstance(raw, dict):
        raise DocumentationError(f"bundle must be a JSON object, got {type(raw).__name__}")
    missing = [key for key in _REQUIRED_TOP_LEVEL if key not in raw]
    if missing:
        raise DocumentationError(
            f"bundle is missing top-level keys {missing}; observed keys: {sorted(raw)}"
        )
    if not isinstance(raw["apis"], list) or not raw["apis"]:
        raise DocumentationError("bundle 'apis' must be a non-empty list")
