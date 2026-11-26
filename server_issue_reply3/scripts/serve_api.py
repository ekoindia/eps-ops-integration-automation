#!/usr/bin/env python3
"""Serve the operator API the dashboard reads.

    python scripts/serve_api.py                      # host/port from .env
    python scripts/serve_api.py --port 8093
    python scripts/serve_api.py --reload              # development only

Needs the optional `api` extra (`pip install -e '.[api]'`). The pipeline does
not: `dependencies` stays empty so a box that only runs cron installs nothing
new, and the deterministic core still runs on the standard library alone.

**Binding anything but loopback without `JWT_SECRET` is refused at startup** --
for the address actually bound, including one given as `--host`. The rack's
working shape is `127.0.0.1:8093` behind nginx, which owns the public address
and the TLS.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config.settings import Settings
from app.domain.errors import ConfigurationError
from app.observability.logging import configure


def settings_for_bind(settings: Settings, host: str | None, port: int | None) -> Settings:
    """The settings for the address uvicorn will actually bind, checked.

    `create_app` runs `require_auth()` against `settings.api.host` -- which was the `.env`
    value -- while uvicorn bound `--host`. Two variables, so `--host 0.0.0.0` beside
    `API_HOST=127.0.0.1` and an empty `JWT_SECRET` started silently and served every thread
    and send record to the network, unauthenticated (H3). One value now feeds both.
    """
    bound = replace(
        settings,
        api=replace(settings.api, host=host or settings.api.host, port=port or settings.api.port),
    )
    bound.api.require_auth()
    return bound


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", default=".env")
    parser.add_argument("--host", help="override API_HOST")
    parser.add_argument("--port", type=int, help="override API_PORT")
    parser.add_argument(
        "--reload", action="store_true", help="restart on a code change; development only"
    )
    parser.add_argument("--text-logs", action="store_true", help="human-readable logs")
    args = parser.parse_args()

    try:
        settings = Settings.load(args.env)
    except ConfigurationError as exc:
        print(f"not configured: {exc}", file=sys.stderr)
        return 2
    configure(settings.log_level, json_output=not args.text_logs)

    try:
        import uvicorn
    except ModuleNotFoundError:
        print(
            "the API needs the optional `api` extra: pip install -e '.[api]'",
            file=sys.stderr,
        )
        return 2

    try:
        settings = settings_for_bind(settings, args.host, args.port)
    except ConfigurationError as exc:
        print(f"refusing to start: {exc}", file=sys.stderr)
        return 2
    host, port = settings.api.host, settings.api.port
    if args.reload:
        # `--reload` needs an import string rather than an object, so the
        # factory is named rather than called, and it reads its settings again
        # in the child process. `API_*` variables override `.env`, so exporting
        # the bound address makes the child check the same host it binds --
        # it used to read `.env` and check a different one.
        os.environ["API_HOST"], os.environ["API_PORT"] = host, str(port)
        uvicorn.run("app.api.factory:create_app", factory=True, host=host, port=port, reload=True)
        return 0

    try:
        from app.api.factory import create_app

        app = create_app(settings, env_path=args.env)
    except ConfigurationError as exc:
        print(f"refusing to start: {exc}", file=sys.stderr)
        return 2
    uvicorn.run(app, host=host, port=port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
