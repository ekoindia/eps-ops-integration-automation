"""DB_LOOKUP: the two queries, and the rules about what may come back.

Column names here are the ones **confirmed against the live schema**, not the ones in the
specification -- the spec's ``cell`` does not exist (it is ``CellNumber``), and ``password`` is a
``tinyblob`` rather than text.  See ``docs/PLAN.md`` section 8a.

Everything talks to a ``QueryExecutor``, never to PyMySQL or paramiko directly.  That boundary is
what lets the whole of this module be tested with no network: a fake executor returns canned rows,
and the real one is exercised by ``bin/preflight.py`` against production.
"""

from __future__ import annotations

import re
from typing import Any, Final, Protocol

from ..errors import ProvisionError, QuarantineError
from ..logging_setup import get_logger
from ..models import CspRecord, Stage

log = get_logger(__name__)

#: Confirmed live-schema names. `ekocsp` has 87 columns; naming the four we use means a rename
#: fails loudly at the query rather than silently arriving as None three stages later.
CSP_QUERY: Final = (
    "SELECT CSPCode, DisplayName, service_provider, CellNumber FROM ekocsp WHERE CSPCode = %s"
)

#: `service_provider` is unique here (38,826 rows / 38,826 distinct), so more than one row means
#: something has changed and INV-4 applies.
AUTHENTICATOR_QUERY: Final = (
    "SELECT password FROM serviceproviderauthenticator WHERE service_provider = %s"
)

#: Only these may start a statement when MYSQL_READ_ONLY is set. DB_LOOKUP reads; a stray write
#: should fail here rather than on a production table.
_READ_ONLY_PREFIXES: Final = ("select", "show", "describe", "explain")

_STATEMENT_START: Final = re.compile(r"^\s*(?:/\*.*?\*/\s*)*(\w+)", re.S)


class QueryExecutor(Protocol):
    """The seam between "which queries" and "how they reach the server"."""

    def fetch_all(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]: ...


class MysqlClient:
    """Issues the two DB_LOOKUP queries and enforces the row-count rules."""

    def __init__(self, executor: QueryExecutor, *, read_only: bool = True) -> None:
        self._executor = executor
        self._read_only = read_only

    def _fetch(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        if self._read_only:
            match = _STATEMENT_START.match(sql)
            verb = (match.group(1) if match else "").lower()
            if verb not in _READ_ONLY_PREFIXES:
                raise ProvisionError(
                    f"refusing to run a {verb.upper() or 'non-SELECT'} statement while "
                    "MYSQL_READ_ONLY is set; DB_LOOKUP reads only"
                )
        return self._executor.fetch_all(sql, params)

    def fetch_csp_record(self, csp_code: str) -> CspRecord:
        """Query 1.  Exactly one row, or quarantine.

        Zero rows means the approval mail names a partner this database does not have -- a
        mistranscribed id, most likely, which is precisely the case where guessing is worst.
        """
        rows = self._fetch(CSP_QUERY, (csp_code,))
        if not rows:
            raise QuarantineError(
                f"no ekocsp row for CSPCode {csp_code!r} -- the id in the approval mail does not "
                "exist in this database; check for a mistranscribed character",
                stage=Stage.PARSED.value,
                csp_code=csp_code,
            )
        if len(rows) > 1:
            raise QuarantineError(
                f"{len(rows)} ekocsp rows for CSPCode {csp_code!r} -- refusing to choose between "
                "them",
                stage=Stage.PARSED.value,
                csp_code=csp_code,
            )

        row = rows[0]
        display_name = _text(row.get("DisplayName"))
        service_provider = _text(row.get("service_provider"))
        cell = _text(row.get("CellNumber"))

        if not display_name.strip():
            raise QuarantineError(
                f"ekocsp.DisplayName is empty for CSPCode {csp_code!r}, so no organisation name "
                "or username can be derived",
                stage=Stage.PARSED.value,
                csp_code=csp_code,
            )
        if not service_provider.strip():
            raise QuarantineError(
                f"ekocsp.service_provider is empty for CSPCode {csp_code!r}, so the "
                "Authenticator Key cannot be looked up",
                stage=Stage.PARSED.value,
                csp_code=csp_code,
            )

        log.info(
            "resolved CSP record",
            extra={"event": "db_lookup", "service_provider": service_provider},
        )
        return CspRecord(
            display_name=display_name, service_provider=service_provider.strip(), cell=cell
        )

    def fetch_authenticator(self, service_provider: str, *, csp_code: str | None = None) -> bytes:
        """Query 2.  Returns the raw base64 value; decoding is ``crypto.authenticator``'s job.

        ``service_provider`` is an ``int(11)`` column, so the value is cast rather than passed as
        text -- MySQL would coerce a string, but an unexpected non-numeric value should fail here
        rather than silently match nothing.
        """
        try:
            provider_id = int(str(service_provider).strip())
        except ValueError as e:
            raise QuarantineError(
                f"service_provider {service_provider!r} is not numeric, but the column is an "
                "int(11); refusing to query with it",
                stage=Stage.DB_RESOLVED.value,
                csp_code=csp_code,
            ) from e

        rows = self._fetch(AUTHENTICATOR_QUERY, (provider_id,))
        if not rows:
            raise QuarantineError(
                f"no serviceproviderauthenticator row for service_provider {provider_id} -- "
                "there is no Authenticator Key to send",
                stage=Stage.DB_RESOLVED.value,
                csp_code=csp_code,
            )
        if len(rows) > 1:
            # service_provider is unique in the live table, so this means the schema changed.
            raise QuarantineError(
                f"{len(rows)} authenticator rows for service_provider {provider_id}; the column "
                "was unique when last verified, so this needs a human to pick the right one",
                stage=Stage.DB_RESOLVED.value,
                csp_code=csp_code,
            )

        raw = rows[0].get("password")
        if raw is None:
            raise QuarantineError(
                f"serviceproviderauthenticator.password is NULL for service_provider "
                f"{provider_id}",
                stage=Stage.DB_RESOLVED.value,
                csp_code=csp_code,
            )
        return raw if isinstance(raw, bytes) else str(raw).encode("ascii", errors="replace")


def _text(value: Any) -> str:
    """Coerce a column value to text.  ``tinyblob``/``char`` columns arrive as bytes or int."""
    if value is None:
        return ""
    if isinstance(value, bytes | bytearray | memoryview):
        return bytes(value).decode("utf-8", errors="replace")
    return str(value)
