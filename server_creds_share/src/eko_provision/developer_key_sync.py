"""Make ``serviceproviderauthenticator.developer_key`` match the key 3scale holds -- owner, 2026-10-07.

A partner whose production call answers 401 may be failing because ekodb holds no Developer Key
for them, or the wrong one: the 2026-10-07 cross-check found two partners' keys swapped, one row
holding another partner's key, and one key differing from 3scale in its last character.  3scale is
where the gateway's key really lives, so it is the source and ekodb is brought in line with it:

* ekodb empty                  -> store the 3scale key          (``SAVED``)
* ekodb equal to 3scale        -> nothing                       (``UNCHANGED``)
* ekodb different from 3scale  -> **replace it** with 3scale's  (``UPDATED``)

**The overwrite is the owner's decision, and it reverses an older one.**  ``bin/store_developer_key.py``
refuses to replace a stored key ("that is a decision for a human").  For this path the owner chose
automatic replacement, on the condition that the 3scale side is unambiguous -- which is why the
checks below exist and why every one of them refuses rather than picks:

* the 3scale account is the *only* one the CSP code finds (``find_sole_account``), never the first
  of several;
* the value is a 32-hex User Key, never a redacted or truncated one;
* when this pipeline provisioned the partner, the 3scale key must be the one it mailed (the ledger
  fingerprint) -- a key regenerated since, or an account that resolved to someone else, stops here.

**The write itself is QueryGate's**, through :class:`~eko_provision.db.querygate.QuerygateClient`:
``UPDATE`` only, the one column, one row, ``ALLOW_DEVELOPER_KEY_WRITE`` on.  The broker's audit log
keeps the before/after values, which is what makes a wrong replacement recoverable.  Then the value
is read back and must equal what was written.

**Nothing here prints, logs or returns a key** -- only ``key_edges``.

Pure apart from the two ports it is handed, so the whole decision is testable without a browser,
a tunnel or a broker.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Final, Protocol

from .db.querygate import WriteResult
from .errors import ProvisionError, TransientError
from .state import fingerprint, key_edges

#: A 3scale User Key as issued.  The same rule the QueryGate client enforces before it writes;
#: checked here too so a dry run refuses what a real run would.
_USER_KEY: Final = re.compile(r"\A[0-9a-f]{32}\Z")


class SyncResult(StrEnum):
    SAVED = "SAVED"
    UPDATED = "UPDATED"
    UNCHANGED = "UNCHANGED"
    #: A dry run: what ``--write`` would have done.
    WOULD_SAVE = "WOULD_SAVE"
    WOULD_UPDATE = "WOULD_UPDATE"
    #: A check refused.  Nothing was written, and repeating it gets the same answer.
    REFUSED = "REFUSED"
    #: A call failed (tunnel, broker, portal).  Nothing is known to have been written.
    FAILED = "FAILED"
    #: The provisioning cron holds the 3scale lock.  Not an error; try later.
    BUSY = "BUSY"
    NOT_CONFIGURED = "NOT_CONFIGURED"


#: The results that changed ekodb.
CHANGED: Final = frozenset({SyncResult.SAVED, SyncResult.UPDATED})


@dataclass(frozen=True)
class SyncReport:
    """What happened, with no key in it.  ``before``/``after`` are edges (``443a5…8622``)."""

    result: SyncResult
    csp_code: str
    before: str = ""
    after: str = ""
    detail: str = ""

    def as_json(self) -> str:
        """One line, for a caller reading stdout."""
        return json.dumps({**asdict(self), "result": str(self.result)}, ensure_ascii=False)


class DeveloperKeyStore(Protocol):
    """The two QueryGate calls this needs.  ``QuerygateClient`` is the real one."""

    def read_developer_key(self, service_provider: str) -> str | None: ...

    def set_developer_key(
        self, service_provider: str, user_key: str, *, csp_code: str, reason: str
    ) -> WriteResult: ...


def sync_developer_key(
    *,
    csp_code: str,
    service_provider: str,
    threescale_key: str,
    store: DeveloperKeyStore,
    mailed_fingerprint: str | None,
    write: bool,
    reason: str,
) -> SyncReport:
    """Bring ekodb in line with ``threescale_key``.  Never raises for a known failure."""

    def report(result: SyncResult, detail: str, before: str = "", after: str = "") -> SyncReport:
        return SyncReport(result, csp_code, before=before, after=after, detail=detail)

    if not _USER_KEY.match(threescale_key or ""):
        return report(
            SyncResult.REFUSED,
            f"the 3scale value is not a User Key (length {len(threescale_key or '')})",
        )
    new = key_edges(threescale_key)
    if mailed_fingerprint and fingerprint(threescale_key) != mailed_fingerprint:
        return report(
            SyncResult.REFUSED,
            "the 3scale key is not the one we mailed this partner; a person must check "
            "whether it was regenerated or the account is someone else's",
            after=new,
        )

    try:
        stored = store.read_developer_key(service_provider)
    except (ProvisionError, TransientError) as exc:
        return report(SyncResult.FAILED, f"could not read ekodb: {exc}", after=new)

    old = key_edges(stored) if stored else ""
    if stored == threescale_key:
        return report(SyncResult.UNCHANGED, "ekodb already holds the 3scale key", old, new)
    if not write:
        result = SyncResult.WOULD_UPDATE if stored else SyncResult.WOULD_SAVE
        return report(result, "dry run; nothing written", old, new)

    try:
        store.set_developer_key(service_provider, threescale_key, csp_code=csp_code, reason=reason)
        after = store.read_developer_key(service_provider)
    except (ProvisionError, TransientError) as exc:
        return report(SyncResult.FAILED, f"the write did not complete: {exc}", old, new)
    if after != threescale_key:
        return report(
            SyncResult.FAILED,
            "read-back does not match the key just written",
            old,
            key_edges(after) if after else "",
        )
    if stored:
        return report(SyncResult.UPDATED, "replaced the ekodb key with the 3scale key", old, new)
    return report(SyncResult.SAVED, "stored the 3scale key in ekodb", old, new)
