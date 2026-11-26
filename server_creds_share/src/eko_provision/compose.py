"""COMPOSE: render the outgoing bodies from templates.

The templates live in files rather than inline strings (spec 4.5) for a reason that only shows
up later: when someone wants to reword the credential email, they should be able to do it
without reading Python, and the diff should show only the wording.

The pre-flight assertion in ``render_credentials`` is the last line of defence before a draft is
created.  It refuses to render if a placeholder survived, a value is blank, or a value matches a
sample from the specification.  A partner receiving ``{{ user_key }}`` is embarrassing; a partner
receiving *someone else's* User Key because a fixture leaked is not recoverable.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Final

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from .config import EmailContentConfig
from .errors import QuarantineError
from .models import SPEC_SAMPLE_VALUES, CredentialBundle, Stage

TEMPLATE_DIR: Final = Path(__file__).parent / "templates"

#: Any surviving Jinja delimiter means a substitution silently did not happen.
_UNRENDERED = re.compile(r"\{\{|\}\}|\{%")


def _environment() -> Environment:
    return Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        # StrictUndefined so a renamed variable raises here rather than rendering an empty
        # string into a credential field.
        undefined=StrictUndefined,
        keep_trailing_newline=True,
        autoescape=False,
    )


def render_credentials(
    bundle: CredentialBundle,
    email_cfg: EmailContentConfig,
    *,
    csp_code: str | None = None,
) -> tuple[str, str]:
    """Render the credential email as ``(text, html)``.

    Both parts carry the same three credentials; the golden test asserts that.
    """
    context = {
        "production_base_url": email_cfg.production_base_url.rstrip("/"),
        "developer_portal_url": email_cfg.developer_portal_url,
        "auth_guide_url": email_cfg.auth_guide_url,
        "postman_support_email": email_cfg.postman_support_email,
        "user_key": bundle.user_key.get_secret_value(),
        "initiator_id": bundle.initiator_id,
        "authenticator_key": bundle.authenticator_key.get_secret_value(),
        # Rendered into the Testing & Support line, so it is now partner-visible content rather
        # than only an error-message detail. StrictUndefined does not help here: ``None`` is
        # defined, and it would render the literal text "cspid: None" into a live credential
        # mail. _preflight is what makes it required.
        "csp_code": csp_code or "",
    }

    _preflight(context, csp_code=csp_code)

    env = _environment()
    text = env.get_template("credentials.txt.j2").render(**context)
    html = env.get_template("credentials.html.j2").render(**context)

    for label, body in (("text", text), ("html", html)):
        if _UNRENDERED.search(body):
            raise QuarantineError(
                f"the rendered {label} body still contains a template delimiter, so a "
                "substitution did not happen; refusing to create the draft",
                stage=Stage.KEY_HARVESTED.value,
                csp_code=csp_code,
            )
    return text, html


def render_reply(quoted_body: str = "") -> str:
    """Render the reply-all body, with the original quoted beneath it.

    Trailing newlines are normalised to exactly one here rather than golfed in the template:
    Jinja's whitespace control makes "one newline whether or not the conditional fired" far
    harder to read than it is to state in Python.
    """
    body = _environment().get_template("reply_all.txt.j2").render(quoted_body=quoted_body)
    return body.rstrip("\n") + "\n"


def _preflight(context: dict[str, str], *, csp_code: str | None) -> None:
    """Refuse to render on a blank value or a specification sample (spec 4.5)."""
    credential_fields = ("user_key", "initiator_id", "authenticator_key")
    for key in credential_fields:
        value = context[key]
        if not value or not value.strip():
            raise QuarantineError(
                f"{key} is empty; refusing to render a credential email with a blank credential",
                csp_code=csp_code,
            )
        if value in SPEC_SAMPLE_VALUES:
            raise QuarantineError(
                f"{key} is a sample value from the specification -- a fixture has leaked into a "
                "live path; refusing to render",
                csp_code=csp_code,
            )
    for key in ("production_base_url", "developer_portal_url", "auth_guide_url"):
        if not context[key].startswith("http"):
            raise QuarantineError(
                f"{key} is not a URL ({context[key]!r}); refusing to render", csp_code=csp_code
            )
    # The CSP code is told to the partner as the id to test with, so a blank one would send
    # "test it for the cspid:" with nothing after it -- a support ticket, and the kind of
    # plausible-looking output that INV-4 exists to stop.
    if not context["csp_code"].strip():
        raise QuarantineError(
            "csp_code is empty, but the credential email tells the partner which cspid to test "
            "with; refusing to render",
            csp_code=csp_code,
        )
