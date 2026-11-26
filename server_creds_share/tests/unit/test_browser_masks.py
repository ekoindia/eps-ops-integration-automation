"""A failure screenshot masks the User Key (LOW, before `save_failure_artifacts` is wired up)."""

from __future__ import annotations

from eko_provision.threescale.browser import SECRET_SELECTORS
from eko_provision.threescale.pages.application import USER_KEY


def test_the_user_key_is_masked_in_screenshots() -> None:
    """The key lives in a <span>, which no input-shaped rule reaches, and a PNG
    cannot be scrubbed after the fact."""
    assert USER_KEY in SECRET_SELECTORS
