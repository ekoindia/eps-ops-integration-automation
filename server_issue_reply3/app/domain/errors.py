"""Typed errors. No bare excepts anywhere outside the engine's rule isolation."""

from __future__ import annotations


class AppError(Exception):
    """Base for every error this application raises deliberately."""


class ConfigurationError(AppError):
    """Settings are missing or invalid."""


class DocumentationError(AppError):
    """The API documentation bundle is absent, corrupt, or unrecognised."""


class EvidenceError(AppError):
    """Evidence could not be parsed into a normalised request."""


class RuleDefinitionError(AppError):
    """A rule is malformed -- duplicate id, missing metadata. Raised at import."""


class ProviderError(AppError):
    """An external provider (OCR, LLM, email) failed."""
