#!/usr/bin/env python3
"""One-time Gmail authorisation. Produces a refresh token for the pipeline.

Run this once, on a machine with a browser:

    python scripts/gmail_authorize.py

It opens Google's consent screen, catches the redirect on localhost, exchanges
the code, and writes the refresh token to GMAIL_TOKEN_PATH. Copy that file to
the server; nothing interactive is needed there again.

The scopes requested are read-only for mail plus ``gmail.send``.

**Re-run this after 2026-09-09 even if a token already exists.** A refresh
token cannot acquire a scope it was not minted with, so a token issued under
the old draft-only scopes keeps reading the mailbox perfectly well and fails
only at the send call -- which makes the cause look like a Gmail outage rather
than a missing consent. `GmailProvider.send_reply` names this script in its 401
and 403 errors for that reason.

The send guarantee is no longer about the scope, and never could be: Google has
no scope granting drafts without send either. It is confinement in code -- one
adapter method, one interface method, one call site, all asserted by
``tests/unit/test_send_boundary.py``. See ``app/emailing/gmail.py``.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config.settings import Settings
from app.emailing.gmail import SCOPES, TOKEN_URL

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"

#: Default loopback port. A "Desktop app" OAuth client accepts any localhost
#: port without registering it; a "Web application" client requires the exact
#: redirect URI to be listed in the Cloud console, which is why this is a flag
#: rather than a constant -- match whatever is already registered instead of
#: editing the client.
DEFAULT_PORT = 8765

_received: dict[str, str] = {}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        query = urllib.parse.urlparse(self.path).query
        _received.update(dict(urllib.parse.parse_qsl(query)))
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        ok = "code" in _received
        self.wfile.write(
            b"<h2>Authorisation complete. You can close this tab.</h2>"
            if ok
            else b"<h2>Authorisation failed. Check the terminal.</h2>"
        )

    def log_message(self, *args) -> None:
        pass  # keep the console clean


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help="loopback port to listen on; must match a registered redirect URI "
        "for a Web application client (a Desktop client accepts any port)",
    )
    parser.add_argument(
        "--host",
        default="localhost",
        help="localhost or 127.0.0.1 -- Google treats them as different redirect URIs",
    )
    parser.add_argument("--env", default=".env")
    args = parser.parse_args()

    redirect = f"http://{args.host}:{args.port}/"
    settings = Settings.load(args.env)
    client_id = settings.gmail_client_id.reveal()
    client_secret = settings.gmail_client_secret.reveal()
    if not client_id or not client_secret:
        print("GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET must be set in .env", file=sys.stderr)
        return 1

    params = {
        "client_id": client_id,
        "redirect_uri": redirect,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",  # force a refresh token even on re-authorisation
        **({"login_hint": settings.gmail_account} if settings.gmail_account else {}),
    }
    url = f"{AUTH_URL}?{urllib.parse.urlencode(params)}"
    print(f"Listening on {redirect}")
    print("Opening your browser to authorise Gmail access.")
    print("If it does not open, paste this URL:\n")
    print(url, "\n")
    webbrowser.open(url)

    with HTTPServer((args.host, args.port), _Handler) as server:
        server.handle_request()

    if "code" not in _received:
        error = _received.get("error", "")
        print(f"no authorisation code received: {_received}", file=sys.stderr)
        if error == "redirect_uri_mismatch":
            print(
                f"\nGoogle rejected the redirect URI {redirect}.\n"
                "Either add it to the OAuth client's authorised redirect URIs in the\n"
                "Cloud console, or re-run this with --port matching one already listed.\n"
                "A 'Desktop app' client accepts any localhost port; a 'Web application'\n"
                "client does not.",
                file=sys.stderr,
            )
        return 1

    body = urllib.parse.urlencode(
        {
            "code": _received["code"],
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect,
            "grant_type": "authorization_code",
        }
    ).encode()
    request = urllib.request.Request(TOKEN_URL, data=body, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.loads(response.read().decode("utf-8"))

    refresh_token = payload.get("refresh_token")
    if not refresh_token:
        print("Google returned no refresh token. Revoke access and retry.", file=sys.stderr)
        return 1

    path = settings.gmail_token_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"refresh_token": refresh_token}, indent=2), encoding="utf-8")
    path.chmod(0o600)
    print(f"Refresh token written to {path} (mode 600). Do not commit it.")
    granted = payload.get("scope", "")
    print(f"Granted scopes: {granted or '(not reported)'}")
    if granted and "gmail.send" not in granted:
        # Reported here rather than discovered at the first send. The token is
        # otherwise perfectly usable, so nothing else would notice until a
        # reply was due to go out.
        print(
            "\nWARNING: the granted scopes do not include gmail.send, so this token can "
            "read the mailbox and cannot deliver a reply. Revoke the app's access in your "
            "Google account and run this again.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
