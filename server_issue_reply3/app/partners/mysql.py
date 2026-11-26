"""The Authenticator Key, read from ``ekodb_icici`` the way it is really stored.

Two queries, both confirmed against the live schema by ``server_creds_share``
and reproduced here rather than imported -- see the note on duplication below::

    ekocsp(CSPCode)              -> service_provider
    serviceproviderauthenticator -> password   (tinyblob, base64 of a UUID)

The decoded UUID is the Authenticator Key, and it is the one value that makes a
``secret-key`` verdict possible: the signature is *derived*, never stored, so
given the partner's own timestamp the correct signature can be recomputed
exactly. Without this lookup every production ticket reports "we do not hold the
Authenticator Key"; with it, the signature question has an answer for every
partner in the database rather than only those hand-added to ``partners.json``.

**Why the SQL is duplicated instead of imported.** ``server_creds_share`` owns
these queries and is the authority on the schema. Importing its modules would
make this project undeployable without that one on the path, and would let a
change there break drafting -- which is a live, unattended service. The cost of
the copy is that a schema change has to be applied twice; the column names are
therefore spelled out in full and named in one place, so the failure is a loud
SQL error rather than a ``None`` arriving three layers later.

**Read-only, structurally.** Every statement is checked against a verb allowlist
before it reaches the executor, mirroring ``MYSQL_READ_ONLY`` in the sibling
project. Diagnosis reads; it has no business writing to a production table, and
a bug that tried should fail here.

**An unreachable database is not "partner not found".** The distinction matters
in the reply: "your Eko code does not match a partner record" is a statement
about the partner, and sending it because an SSH tunnel refused a connection is
a false accusation. A transport failure raises :class:`LookupUnavailable`, which
the resolver turns into its own outcome and its own, honest sentence.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
from typing import Any, Final, Protocol
from uuid import UUID

from app.config.masking import Secret, register_secret
from app.domain.errors import AppError
from app.partners.models import PartnerCredentials, PartnerIdentity
from app.partners.repository import PartnerCredentialRepository

logger = logging.getLogger(__name__)

#: `ekocsp` has 87 columns. Naming the four we use means a rename fails at the
#: query rather than arriving as None several layers later.
CSP_BY_CODE: Final = (
    "SELECT CSPCode, DisplayName, service_provider, CellNumber "
    "FROM ekocsp WHERE CSPCode = %s"
)

#: `CellNumber` is **not** documented unique, unlike `service_provider`. One
#: person may hold several CSP accounts against one mobile, so this returns
#: every match and the resolver refuses when there is more than one.
CSP_BY_CELL: Final = (
    "SELECT CSPCode, DisplayName, service_provider, CellNumber "
    "FROM ekocsp WHERE CellNumber IN (%s, %s, %s)"
)

AUTHENTICATOR_BY_PROVIDER: Final = (
    "SELECT password FROM serviceproviderauthenticator WHERE service_provider = %s"
)

_READ_ONLY_VERBS: Final = ("select", "show", "describe", "explain")
_STATEMENT_START: Final = re.compile(r"^\s*(?:/\*.*?\*/\s*)*(\w+)", re.DOTALL)


class LookupUnavailable(AppError):
    """The credential store could not be reached, so nothing is known either way.

    Deliberately not a subclass of anything the pipeline treats as fatal. A
    ticket whose partner could not be looked up still gets a full URL, method,
    header, payload and response diagnosis -- only the per-partner credential
    comparisons go unanswered, and they say so.
    """


class QueryExecutor(Protocol):
    """The seam between *which* queries and *how* they reach the server.

    The whole of this module is testable with no network because of this one
    line: a fake executor returns canned rows. The real one lives in
    :mod:`app.partners.transport` and is imported only when configured, so the
    offline suite never needs paramiko or PyMySQL installed.
    """

    def fetch_all(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]: ...


class MysqlPartnerRepository(PartnerCredentialRepository):
    """Per-partner production credentials, read from the live database.

    Results are memoised for the lifetime of the instance -- one per pipeline
    run. A thread that names its CSP code in three messages must not open three
    round trips through two SSH hops, and within one run the answer cannot
    change.
    """

    def __init__(
        self,
        executor: QueryExecutor,
        *,
        read_only: bool = True,
        supplement: PartnerCredentialRepository | None = None,
    ) -> None:
        self._executor = executor
        self._read_only = read_only
        #: Consulted only for the Developer Key facts this database structurally
        #: cannot hold. See `credentials_for`.
        self._supplement = supplement
        self._identities: dict[str, tuple[PartnerIdentity, ...]] = {}
        self._by_cell: dict[str, tuple[PartnerIdentity, ...]] = {}
        self._credentials: dict[str, PartnerCredentials] = {}
        self._initiator: dict[str, str] = {}

    # -- lookups -----------------------------------------------------------
    def by_csp_code(self, csp_code: str) -> tuple[PartnerIdentity, ...]:
        wanted = csp_code.strip()
        if not wanted:
            return ()
        if wanted in self._identities:
            return self._identities[wanted]
        found = self._identify(self._fetch(CSP_BY_CODE, (wanted,)))
        self._identities[wanted] = found
        return found

    def by_initiator_id(self, initiator_id: str) -> tuple[PartnerIdentity, ...]:
        """Match a mobile number however the column happens to spell it.

        ``CellNumber`` is ``char(13)``, which is exactly wide enough for
        ``+919876543210``, so all three spellings are real in that column and
        normalising in SQL would mean a function call that defeats the index.
        Three bound parameters cost nothing and keep the lookup sargable.
        """
        digits = _digits(initiator_id)
        if not digits:
            return ()
        if digits in self._by_cell:
            return self._by_cell[digits]
        bare = digits[-10:]
        found = self._identify(self._fetch(CSP_BY_CELL, (bare, f"91{bare}", f"+91{bare}")))
        self._by_cell[digits] = found
        return found

    def credentials_for(self, identity: PartnerIdentity) -> PartnerCredentials:
        """The Authenticator Key, plus the initiator ID already read from ``ekocsp``.

        **No Developer Key comes out of this database, and none ever will** -- it
        is a 3scale User Key and is not stored in MySQL at all. Two other sources
        can supply facts about it, and both are merged in rather than replacing
        what the database said:

        * ``server_creds_share``'s ledger, attached by the resolver -- the
          fingerprint, and the edge record that judges a *redacted* key;
        * the local partner file, via ``supplement`` -- an operator's answer for
          a partner the ledger has no row for. That is not a rare case: the
          ledger only has partners *this* pipeline provisioned, and support mail
          arrives from partners onboarded long before it existed.

        The database always wins for what it holds. The supplement is consulted
        only for the two Developer Key fields, so a stale local file cannot
        override a live initiator ID or Authenticator Key.
        """
        code = identity.csp_code
        if code in self._credentials:
            return self._credentials[code]

        held = self._supplemented(identity)
        credentials = PartnerCredentials(
            initiator_id=self._initiator.get(code, ""),
            access_key=self._authenticator(identity),
            developer_key=held.developer_key,
            developer_key_edges=held.developer_key_edges,
        )
        self._credentials[code] = credentials
        return credentials

    def _supplemented(self, identity: PartnerIdentity) -> PartnerCredentials:
        """Developer Key facts from the local file, or nothing.

        A failure here is swallowed: the supplement is an optional convenience,
        and a broken local file must not cost us the credentials the database
        just supplied successfully.
        """
        if self._supplement is None:
            return PartnerCredentials()
        try:
            return self._supplement.credentials_for(identity)
        except Exception as exc:  # noqa: BLE001 -- any local-store failure
            logger.warning("partner file supplement failed for %s: %s", identity.csp_code, exc)
            return PartnerCredentials()

    def close(self) -> None:
        """Close the executor if it holds anything open. Safe to call twice."""
        closer = getattr(self._executor, "close", None)
        if callable(closer):
            closer()

    # -- internals ---------------------------------------------------------
    def _identify(self, rows: list[dict[str, Any]]) -> tuple[PartnerIdentity, ...]:
        identities: list[PartnerIdentity] = []
        for row in rows:
            code = _text(row.get("CSPCode")).strip()
            if not code:
                continue
            # Stashed here rather than fetched again in `credentials_for`: the
            # initiator ID is `ekocsp.CellNumber`, which this row already has.
            self._initiator[code] = _text(row.get("CellNumber")).strip()
            identities.append(
                PartnerIdentity(
                    csp_code=code,
                    display_name=_text(row.get("DisplayName")).strip(),
                    service_provider=_text(row.get("service_provider")).strip(),
                )
            )
        return tuple(identities)

    def _authenticator(self, identity: PartnerIdentity) -> Secret:
        """Fetch and decode, or return an empty Secret.

        Every failure below is "we could not establish the key", never an
        exception: an empty ``access_key`` is exactly what the signature rule
        already handles, and it reports "we do not hold the Authenticator Key".
        A malformed row must not take down a run that can still say four useful
        things about the request.
        """
        provider = identity.service_provider.strip()
        if not provider:
            logger.warning("no service_provider for %s; cannot fetch the key", identity.csp_code)
            return Secret("")
        try:
            # The column is int(11). Casting here means a non-numeric value
            # fails as a value error rather than as a silent zero-row match.
            provider_id = int(provider)
        except ValueError:
            logger.warning("service_provider %r is not numeric", provider)
            return Secret("")

        rows = self._fetch(AUTHENTICATOR_BY_PROVIDER, (provider_id,))
        if len(rows) != 1:
            # Unique in the live table when last verified, so anything else is a
            # schema change and not something to pick a winner from.
            logger.warning(
                "%d authenticator rows for service_provider %s", len(rows), provider_id
            )
            return Secret("")

        key = decode_authenticator(rows[0].get("password"))
        if key is None:
            logger.warning("authenticator for %s did not decode to a UUID", identity.csp_code)
            return Secret("")
        secret = Secret(key)
        register_secret(secret)
        return secret

    def _fetch(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        if self._read_only:
            match = _STATEMENT_START.match(sql)
            verb = (match.group(1) if match else "").lower()
            if verb not in _READ_ONLY_VERBS:
                raise LookupUnavailable(
                    f"refusing to run a {verb.upper() or 'non-SELECT'} statement: "
                    "this repository reads only"
                )
        try:
            return self._executor.fetch_all(sql, params)
        except LookupUnavailable:
            raise
        except Exception as exc:
            # Broad on purpose. The executor sits on paramiko and PyMySQL, whose
            # failure modes include socket errors, auth errors, protocol errors
            # and library-specific exceptions this module must not enumerate.
            # What matters is the distinction the caller needs: unreachable is
            # not the same as absent.
            raise LookupUnavailable(f"the partner database could not be queried: {exc}") from exc


def decode_authenticator(encoded: object) -> str | None:
    """Base64 of a UUID, as ``serviceproviderauthenticator.password`` stores it.

    ``NjkxYWMyYjEtMzlmZi1iM2MwLTUxNjYtOGY1MjIzMmYxYjhh`` yields
    ``691ac2b1-39ff-b3c0-5166-8f52232f1b8a``.

    Accepts bytes as well as text: the column is a ``tinyblob``, so PyMySQL
    hands back bytes while the shell transport hands back a string.

    ``validate=True`` so stray characters are an error rather than being
    silently skipped -- silent skipping is how a truncated value decodes to
    something that looks plausible and signs every request wrongly.
    """
    if encoded is None:
        return None
    candidate = _text(encoded).strip()
    if not candidate:
        return None
    try:
        raw = base64.b64decode(candidate, validate=True)
    except (binascii.Error, ValueError):
        return None
    try:
        text = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        return None
    try:
        # Parsed rather than pattern-matched, and the *parsed* form is returned:
        # the signature is an HMAC over an exact byte string, so a stray space
        # or a different case would produce a wrong signature and a confident
        # wrong verdict.
        return str(UUID(text))
    except ValueError:
        return None


def _text(value: object) -> str:
    """Coerce a column value to text. ``tinyblob``/``char`` arrive as bytes or int."""
    if value is None:
        return ""
    if isinstance(value, bytes | bytearray | memoryview):
        return bytes(value).decode("utf-8", errors="replace")
    return str(value)


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value or "")
