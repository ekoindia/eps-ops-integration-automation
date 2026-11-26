"""Gmail credentials -- refresh-only in production, consent only from ``bin/build_gmail_token.py``.

A live run must never block on an interactive OAuth consent screen: the rack has no browser, and a
cron job that opens one just hangs until it is killed.  So this module only ever *refreshes* a
token an operator already minted, and raises an actionable error if that refresh fails.

**SCOPES now includes ``gmail.send``.**  Owner decision, 2026-08-05: the pipeline sends the two
mails rather than leaving them as drafts.  That reverses INV-1, which every earlier revision of this
docstring described as enforced by Google rather than by our own restraint -- and it was.  What
replaces it is a gate: ``ALLOW_EMAIL_SEND`` must be on, checked one line before the send call
(``Config.require_email_send``).  The capability now exists at the credential level, so the code is
the only thing standing in its way; there are tests asserting the exact scope tuple and asserting
that no send call in ``src/`` is reachable without the gate.

``gmail.modify`` is still refused.  Nothing here needs it and it grants far more than sending.

**A refresh token is permanently bound to the scopes it was minted with.**  Adding ``gmail.send``
here does not grant it to the existing token -- that token keeps failing with a 403 until somebody
runs ``bin/build_gmail_token.py`` interactively and clicks Allow.  ``assert_send_scope`` exists to
turn that 403 into an actionable error before the first mail is built.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

from ..config import GmailConfig
from ..errors import ConfigError, ProvisionError
from ..logging_setup import get_logger

log = get_logger(__name__)

#: Read approval mail, create drafts, and send them.  ``gmail.modify`` stays out: it grants
#: trashing and label surgery on the whole mailbox, and nothing in this pipeline needs either.
SCOPES: Final[tuple[str, ...]] = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.send",
)

#: The scope a send needs.  Split out so ``assert_send_scope`` and the tests agree on one spelling.
SEND_SCOPE: Final = "https://www.googleapis.com/auth/gmail.send"


def load_credentials(cfg: GmailConfig) -> Any:
    """Load and refresh the stored token.  Never triggers interactive consent."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    token_path = cfg.token_path.expanduser()
    if not token_path.exists():
        raise ConfigError(
            f"no Gmail OAuth token at {token_path} -- run 'python bin/build_gmail_token.py' once, "
            "interactively, on a machine with a browser. A production run only ever refreshes "
            "that token; it never opens a consent screen."
        )

    granted = granted_scopes(token_path)
    try:
        # NO `scopes=` argument, deliberately. Passing our ``SCOPES`` here sets the credential's
        # scope list to what we *want*, and a refresh then asks Google for scopes the refresh token
        # was never granted -- which fails outright with `invalid_scope: Bad Request`. That is not
        # theoretical: adding gmail.send to SCOPES broke every Gmail call in production the moment
        # the cached access token expired, ingest included, not just sending.
        #
        # Omitting it lets the library read the granted scopes from the file, so a refresh asks for
        # exactly what the token holds. ``SCOPES`` stays the list requested at *consent* time, in
        # bin/build_gmail_token.py; what this token actually carries is ``granted``.
        credentials = Credentials.from_authorized_user_file(str(token_path))
    except (ValueError, json.JSONDecodeError) as e:
        raise ConfigError(
            f"the Gmail token at {token_path} is not a valid authorized-user file "
            f"({type(e).__name__}) -- re-run bin/build_gmail_token.py"
        ) from e

    # Checked against `granted`, NOT against `credentials.scopes` -- see granted_scopes().
    _assert_no_modify_scope(granted, token_path)

    if credentials.valid:
        return credentials
    if credentials.expired and credentials.refresh_token:
        try:
            credentials.refresh(Request())
        except Exception as e:
            raise ConfigError(
                f"the Gmail refresh token is revoked or expired ({type(e).__name__}) -- re-run "
                "bin/build_gmail_token.py to mint a new one"
            ) from e
        _persist(credentials, token_path)
        log.info("refreshed the Gmail access token", extra={"event": "gmail_token_refreshed"})
        return credentials

    raise ConfigError(
        f"the Gmail credential at {token_path} is invalid and carries no refresh token -- re-run "
        "bin/build_gmail_token.py"
    )


def build_service(cfg: GmailConfig, *, for_sending: bool = False) -> Any:
    """Return an authenticated Gmail API service.

    ``for_sending`` is the caller saying "this process may send", i.e. ``ALLOW_EMAIL_SEND`` is on.
    It fails fast on an under-scoped token rather than at the send call, which happens after the
    irreversible 3scale work.  Defaults to ``False`` so a draft-only run is unaffected.
    """
    from googleapiclient.discovery import build

    if for_sending:
        # Before load_credentials, so an under-scoped token stops the run at the earliest possible
        # point -- ahead of any network call, let alone any 3scale work.
        assert_send_scope(cfg.token_path.expanduser())
    credentials = load_credentials(cfg)
    # cache_discovery=False: the file cache warns noisily under oauth2client-less installs, and a
    # cron job's log should carry pipeline events, not library chatter.
    return build("gmail", "v1", credentials=credentials, cache_discovery=False)


def client_config(cfg: GmailConfig) -> dict[str, Any]:
    """Build the OAuth client config for the consent flow.

    Accepts either the inline ``GMAIL_CLIENT_ID``/``GMAIL_CLIENT_SECRET`` pair or a downloaded
    ``credentials.json``, so an operator need not manage a file if they would rather not.
    """
    if cfg.client_secrets_path is not None:
        path = cfg.client_secrets_path.expanduser()
        if not path.exists():
            raise ConfigError(f"GMAIL_CLIENT_SECRETS_PATH points at {path}, which does not exist")
        loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return loaded

    secret = cfg.client_secret.get_secret_value()
    if not cfg.client_id or not secret:
        raise ConfigError(
            "set GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET, or point GMAIL_CLIENT_SECRETS_PATH at a "
            "downloaded credentials.json"
        )
    return {
        "installed": {
            "client_id": cfg.client_id,
            "client_secret": secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }


def granted_scopes(token_path: Path) -> frozenset[str]:
    """The scopes Google actually granted, read from the token file.

    **Do not use ``credentials.scopes`` for this.**  ``Credentials.from_authorized_user_file(path,
    scopes=...)`` sets that attribute to the scopes we *asked for*, not the ones in the file: pass
    a three-scope ``SCOPES`` at a token granting two and it reports three, ``gmail.send`` included.

    That is not a hypothetical.  It made both guards below vacuous, in opposite directions: the
    pre-direct-send ``_assert_no_send_scope`` could never have caught a foreign token carrying
    ``gmail.send`` (it was comparing our own list against itself), and the new send-scope check
    passed on the rack against a token that demonstrably cannot send -- which is how this was found.
    The file is the only honest source.
    """
    try:
        loaded: dict[str, Any] = json.loads(token_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError(
            f"cannot read the Gmail token at {token_path} ({type(e).__name__}) -- re-run "
            "bin/build_gmail_token.py"
        ) from e
    scopes = loaded.get("scopes") or ()
    if not isinstance(scopes, list):
        return frozenset()
    return frozenset(str(s) for s in scopes)


def _assert_no_modify_scope(granted: frozenset[str], token_path: Path) -> None:
    """Refuse a token that carries ``gmail.modify``.

    ``gmail.send`` is now expected -- see ``SCOPES``.  ``gmail.modify`` is not: it grants trashing,
    deleting and relabelling across the whole mailbox, none of which this pipeline performs, and a
    token minted for some other project may well carry it.  Accepting one would hand a credential
    pipeline the ability to destroy the approval mail it works from.
    """
    offending = sorted(s for s in granted if s.endswith("/gmail.modify"))
    if offending:
        raise ProvisionError(
            f"the Gmail token at {token_path} carries {offending} -- this pipeline never modifies "
            "or deletes mail, and must not hold the capability. Mint a fresh token with "
            "bin/build_gmail_token.py, which requests readonly, compose and send only."
        )


def assert_send_scope(token_path: Path) -> None:
    """Refuse to start a sending run on a token that cannot send.

    Called when ``ALLOW_EMAIL_SEND`` is on.  Without this the under-scoped token surfaces as a bare
    403 from ``drafts.send`` -- *after* the account has been created, the application accepted and
    the credential draft built, so the run half-completes and the operator is left reading an HTTP
    status.  A refresh token cannot acquire a scope it was not minted with, so this is never
    something a retry fixes; it needs a human at a browser.
    """
    if SEND_SCOPE not in granted_scopes(token_path):
        raise ConfigError(
            f"ALLOW_EMAIL_SEND is on but the Gmail token at {token_path} was not granted "
            f"{SEND_SCOPE}. A refresh token is permanently bound to the scopes it was minted "
            "with, so this cannot be fixed by refreshing: re-run 'python "
            "bin/build_gmail_token.py' interactively, on a machine with a browser, and click "
            "Allow as the sending account."
        )


def _persist(credentials: Any, token_path: Path) -> None:
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(credentials.to_json(), encoding="utf-8")
    # The file is a bearer credential; keep it out of a group-readable directory's reach.
    token_path.chmod(0o600)
