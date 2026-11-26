"""The read-mostly HTTP surface the RedHat dashboard talks to.

Everything in this package is **optional**. The pipeline neither imports it nor
needs it: `pyproject.toml` keeps `dependencies` empty and puts FastAPI behind
the `api` extra, so a box that only runs cron installs nothing new and the
deterministic core still runs on the standard library alone. Nothing under
`app/api/` is imported from anywhere else in `app/`.

The shape deliberately mirrors `server_creds_share`'s `eko_provision.api` --
same `/api/v1` prefix, same key header, same error body, same page envelope --
because one dashboard consumes both and a second set of conventions would be
paid for in the client, forever.
"""
