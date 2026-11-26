"""Reading and writing ``serviceproviderauthenticator.developer_key`` through QueryGate.

**Why this exists beside ``transport.py`` rather than inside it.**  Everything else in this
package reaches MySQL over two SSH hops and a PyMySQL cursor, and ``MYSQL_READ_ONLY=1`` plus the
verb guard in ``MysqlClient._fetch`` means that path can only ever ``SELECT``.  That guard is not
being relaxed.  The one write this service performs -- storing the Developer Key we just mailed a
partner -- goes out over HTTP to the agent-querygate broker instead, which is the owner's standing
rule for ``ekodb_icici``: **no direct SQL against that database, ever.**

**The broker is the guardrail, not this file.**  QueryGate holds a per-agent policy: one table,
``UPDATE`` only, the single column ``developer_key``, ``WHERE`` required, at most one row.  A bug
here cannot delete a row, cannot touch ``password``, and cannot hit two partners at once, because
the broker refuses the statement before MySQL ever sees it.  It also records every attempt --
allowed or denied -- with a before/after diff, which is the audit trail a direct connection from
this process would not leave.

**Read first, write later, and the write is gated.**  ``ALLOW_DEVELOPER_KEY_WRITE`` defaults off,
in the same shape as ``ALLOW_EMAIL_SEND`` and the three provisioning gates: the dangerous call is
not merely discouraged, it raises unless the environment says otherwise.  ``read_developer_key``
carries no gate, because a ``SELECT`` through a SELECT-only policy cannot change anything.

**Nothing here logs a key.**  QueryGate's ``/execute`` reply contains ``data_before`` and
``data_after``, both of which hold the real Developer Key; they are never logged and never
returned.  What callers get is ``key_edges()`` -- ``443a5…8622`` -- for the same reason
``bin/developer_key_edges.py`` prints edges: nine of thirty-two characters answers "is that the
right key?" without being a credential.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Final

import httpx

from ..config import QuerygateConfig
from ..errors import ProvisionError, TransientError
from ..logging_setup import get_logger
from ..state import key_edges

log = get_logger(__name__)

#: The table this client may name, spelled once.  Interpolating a caller-supplied table name is
#: how a policy that allows one table gets asked about another; there is only ever one here.
TABLE: Final = "serviceproviderauthenticator"

#: The column this client may write, likewise.
COLUMN: Final = "developer_key"

#: A 3scale User Key as it is issued: 32 lowercase hex characters.  Validated before the value is
#: put anywhere near a SQL string.  **Refusing is the safe direction** -- a key that does not match
#: this is either a bug in the harvest or a redacted value that reached us by mistake, and writing
#: it would put a wrong credential in front of every partner integration that reads this row.
_USER_KEY: Final = re.compile(r"\A[0-9a-f]{32}\Z")

#: ``service_provider`` is ``int(10)`` in MySQL.  Anything else is a bug or an injection attempt.
_SERVICE_PROVIDER: Final = re.compile(r"\A[0-9]{1,10}\Z")

#: QueryGate answers a denied policy with 403 and one of these codes.  They are *decisions*, not
#: outages: retrying an identical statement gets an identical refusal, so they must not be raised
#: as ``TransientError`` or the pipeline will spend its attempts re-asking a settled question.
_DECISIONS: Final = frozenset(
    {"POLICY_DENIED", "FORBIDDEN", "UNAUTHORIZED", "BAD_REQUEST", "VALUE_VALIDATION_FAILED"}
)


@dataclass(frozen=True)
class WriteResult:
    """What one accepted ``UPDATE`` did, with no key in it.

    ``affected_rows`` is the fact worth asserting on: the row is known to exist -- this pipeline
    has already read ``password`` off it to derive the partner's Secret Key -- so **zero rows is a
    failure, not a no-op.**  It means the ``service_provider`` we matched on is not the one the
    row is keyed by, and the key we just mailed the partner is not stored anywhere.
    """

    affected_rows: int
    before_edges: str
    after_edges: str


class QuerygateClient:
    """One partner's Developer Key, read or written through the broker.

    ``client`` is injectable so tests can drive this against a stub transport without a live
    QueryGate; nothing else about the class changes between test and production.
    """

    def __init__(self, cfg: QuerygateConfig, *, client: httpx.Client | None = None) -> None:
        self._cfg = cfg
        self._client = client

    # -- the two calls -------------------------------------------------------------------------

    def health(self) -> str:
        """Return the agent name QueryGate recognises this key as.

        Cheap enough to be the first thing a probe does, and it distinguishes the three failures
        that otherwise look alike from the outside: an unreachable broker, a rejected key, and a
        working key whose *policy* is missing.
        """
        body = self._request("GET", "/api/v1/health")
        agent = body.get("agent")
        return str(agent) if agent else "unknown"

    def read_developer_key(self, service_provider: str) -> str | None:
        """Read the Developer Key currently stored for one partner.

        Returns ``None`` when the column is NULL or empty -- a partner provisioned before this
        feature existed -- and raises when the row itself is missing, because every caller here
        has already proved the row exists by reading ``password`` from it.
        """
        provider = self._checked_provider(service_provider)
        body = self._request(
            "POST",
            "/api/v1/query",
            json={
                "sql": f"SELECT {COLUMN} FROM {TABLE} WHERE service_provider = {provider}",
                **self._database(),
            },
        )
        rows = body.get("rows") or []
        if not rows:
            raise ProvisionError(
                f"no {TABLE} row for service_provider {provider} -- "
                "the partner's row must exist before its Developer Key can be stored"
            )
        stored = rows[0].get(COLUMN) if isinstance(rows[0], dict) else None
        return str(stored) if stored else None

    def set_developer_key(
        self, service_provider: str, user_key: str, *, csp_code: str, reason: str
    ) -> WriteResult:
        """Store one partner's Developer Key.  Gated, validated, and one row at most.

        Both values are checked against a strict pattern *before* the statement is built, rather
        than trusting the broker's policy to catch a malformed one.  The policy is the second line
        of defence and the one that survives a bug here; it is not an excuse to send it rubbish.
        """
        if not self._cfg.allow_developer_key_write:
            raise ProvisionError(
                "refusing to write a Developer Key: ALLOW_DEVELOPER_KEY_WRITE is off",
                csp_code=csp_code,
            )
        provider = self._checked_provider(service_provider, csp_code=csp_code)
        if not _USER_KEY.match(user_key):
            # The key itself is never quoted into this message.  `len` and the edges are enough to
            # tell a truncated harvest from a redacted value that arrived by the wrong route.
            raise ProvisionError(
                f"refusing to write a Developer Key that is not 32 hex characters "
                f"(length {len(user_key)}, edges {key_edges(user_key)})",
                csp_code=csp_code,
            )

        body = self._request(
            "POST",
            "/api/v1/execute",
            json={
                "sql": (
                    f"UPDATE {TABLE} SET {COLUMN} = '{user_key}' "
                    f"WHERE service_provider = {provider}"
                ),
                "reason": reason,
                **self._database(),
            },
            csp_code=csp_code,
        )
        affected = int(body.get("affected_rows") or 0)
        if affected != 1:
            raise ProvisionError(
                f"the Developer Key write touched {affected} rows, expected exactly 1 "
                f"(service_provider {provider})",
                csp_code=csp_code,
            )
        return WriteResult(
            affected_rows=affected,
            before_edges=_edges_of(body.get("data_before")),
            after_edges=_edges_of(body.get("data_after")),
        )

    # -- plumbing ------------------------------------------------------------------------------

    def _database(self) -> dict[str, str]:
        """The optional ``database_id``, present only when configured.

        QueryGate resolves the database on its own when the agent has access to exactly one, which
        is the shape here.  Sending an empty string instead of omitting the field is a 404.
        """
        return {"database_id": self._cfg.database_id} if self._cfg.database_id else {}

    def _checked_provider(self, service_provider: str, *, csp_code: str | None = None) -> str:
        value = (service_provider or "").strip()
        if not _SERVICE_PROVIDER.match(value):
            raise ProvisionError(
                f"service_provider must be a positive integer, got {value!r}", csp_code=csp_code
            )
        return value

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        csp_code: str | None = None,
    ) -> dict[str, Any]:
        """One HTTP call, with this project's error taxonomy applied to the answer.

        The split that matters is **decision vs outage**.  A 403 ``POLICY_DENIED`` is an answer --
        the broker considered the statement and said no, and it will say no again -- so it raises
        ``ProvisionError`` and the run stops asking.  A timeout, a refused connection or a 5xx is
        the broker being unavailable, which the next run may well find fixed, so those raise
        ``TransientError``.  Getting this backwards either burns all three attempts on a settled
        refusal or retires a write that only needed retrying.
        """
        if self._cfg.api_key is None:
            raise ProvisionError("QUERYGATE_API_KEY is not set", csp_code=csp_code)

        url = f"{self._cfg.base_url.rstrip('/')}{path}"
        headers = {"X-API-Key": self._cfg.api_key.get_secret_value()}
        try:
            if self._client is not None:
                response = self._client.request(
                    method, url, json=json, headers=headers, timeout=self._cfg.timeout_seconds
                )
            else:
                # `verify` takes a CA path or True; never False.  A pinned certificate still fails
                # closed if something else starts answering on that address, which is the whole
                # point of pinning rather than switching verification off.
                verify: str | bool = (
                    str(self._cfg.ca_bundle) if self._cfg.ca_bundle is not None else True
                )
                with httpx.Client(timeout=self._cfg.timeout_seconds, verify=verify) as client:
                    response = client.request(method, url, json=json, headers=headers)
        except httpx.TimeoutException as e:
            raise TransientError(f"QueryGate timed out after {self._cfg.timeout_seconds}s") from e
        except httpx.HTTPError as e:
            # Deliberately not `{e}`: httpx puts the full URL in some messages, and the URL is
            # harmless, but the exception chain is what a caller needs and the type is enough.
            raise TransientError(f"could not reach QueryGate: {type(e).__name__}") from e

        return self._parse(response, csp_code=csp_code)

    def _parse(self, response: httpx.Response, *, csp_code: str | None) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}

        if response.is_success:
            return body

        code = str(body.get("code") or "")
        message = str(body.get("error") or response.reason_phrase or "unknown error")
        detail = f"QueryGate refused the request: {message} [{code or response.status_code}]"

        if code in _DECISIONS or response.status_code in {400, 401, 403, 404}:
            raise ProvisionError(detail, csp_code=csp_code)
        raise TransientError(detail, csp_code=csp_code)


def _edges_of(snapshot: object) -> str:
    """Pull ``developer_key`` out of a before/after snapshot as edges, never as a value.

    The snapshot's shape is QueryGate's business and has changed once already; anything this does
    not recognise becomes ``"?"`` rather than raising, because a write that succeeded must not be
    reported as a failure over the formatting of its own receipt.
    """
    rows = snapshot if isinstance(snapshot, list) else [snapshot]
    for row in rows:
        if isinstance(row, dict) and row.get(COLUMN):
            return key_edges(str(row[COLUMN]))
    return "?"
