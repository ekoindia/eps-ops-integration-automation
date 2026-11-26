"""Read-only access to what ``server_creds_share`` recorded when it provisioned.

That project's ``state/provisioning.sqlite3`` holds one row per CSP code with a
``user_key_fingerprint`` -- a truncated SHA-256 of the Developer Key it harvested
from 3scale. **It holds no credential values**, by that project's own design, so
reading it does not move a secret across a project boundary; it moves a hash.

Three rules govern this reader, and each is deliberate:

* **read-only at the connection**, via ``file:...?mode=ro``. A diagnosis has no
  business writing to the provisioning ledger of a live pipeline, and the URI
  makes that structural rather than conventional. This mirrors what the corpus
  reader in ``server_creds_share`` already does to the same file;
* **two columns, named explicitly.** That table has grown columns twice; naming
  the ones we use means a rename fails at the query rather than arriving as
  ``None`` several layers later;
* **a missing file is not an error.** The provisioning DB belongs to another
  project which may simply not be present. Absent means "cannot verify", which
  the rules already express as ``UNCONFIRMED`` -- never as "your key is wrong".
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

logger = logging.getLogger(__name__)

#: Only these columns are read. `csp_code` is the primary key.
_BY_CODE = "SELECT csp_code, user_key_fingerprint FROM requests WHERE csp_code = ?"

#: ``user_key_edges`` arrived at that project's schema version 3. A ledger older
#: than that does not have the column, and asking for it is an error rather than
#: a NULL -- so the query is separate and its failure is tolerated, exactly as an
#: absent file is. See :meth:`ProvisioningStore.edges_for`.
_EDGES_BY_CODE = "SELECT user_key_edges FROM requests WHERE csp_code = ?"
_BY_FINGERPRINT = (
    "SELECT csp_code, user_key_fingerprint FROM requests WHERE user_key_fingerprint = ?"
)
#: The approval mail's Gmail thread and how far Phase 1 got with it, for the
#: dashboard's "Creds shared" status. `COMPLETED` means the credentials mail went.
_STAGE_BY_THREAD = (
    "SELECT gmail_thread_id, stage FROM requests WHERE gmail_thread_id IN ({marks})"
)


class ProvisioningStore:
    """Fingerprint lookups against another project's provisioning ledger."""

    def __init__(self, path: Path | str | None) -> None:
        self.path = Path(path) if path else None

    @property
    def available(self) -> bool:
        return self.path is not None and self.path.exists()

    def fingerprint_for(self, csp_code: str) -> str | None:
        """The stored Developer Key fingerprint for a partner, if there is one."""
        rows = self._query(_BY_CODE, (csp_code,))
        for _code, value in rows:
            if value:
                return value
        return None

    def edges_for(self, csp_code: str) -> str:
        """The visible ends of the Developer Key this pipeline harvested.

        ``443a5…8622``, or ``""``. This is what lets a partner's *redacted* key
        be judged: the fingerprint beside it answers "is this whole value the
        right one?", and a redaction is not a whole value.

        Empty for a row provisioned before that column existed, and that is not
        recoverable -- the key was never persisted, so the ends cannot be
        derived after the fact. Those partners keep getting "could not check
        it", which is the honest answer.
        """
        for row in self._query(_EDGES_BY_CODE, (csp_code,)):
            if row and row[0]:
                return str(row[0])
        return ""

    def codes_for_fingerprint(self, value: str) -> tuple[str, ...]:
        """Every CSP code whose Developer Key fingerprints to ``value``.

        Returns a tuple rather than one code because more than one is a real
        possibility the caller has to handle -- and silently picking the first
        would attribute a request to an arbitrary partner, which is exactly the
        guess this system refuses to make.
        """
        return tuple(code for code, _fp in self._query(_BY_FINGERPRINT, (value,)) if code)

    def stages_for_threads(self, thread_ids: list[str]) -> dict[str, str]:
        """Phase 1's stage per approval thread: `COMPLETED`, `FAILED`, ...

        Only threads Phase 1 recorded appear. Read by the dashboard alone, so a
        partner whose credentials Phase 1 mailed reads "Creds shared" there
        rather than "No reply yet" or "Sent to staff".
        """
        found: dict[str, str] = {}
        ids = [thread_id for thread_id in dict.fromkeys(thread_ids) if thread_id]
        # In chunks: SQLite caps bound parameters per statement.
        for start in range(0, len(ids), 500):
            chunk = tuple(ids[start : start + 500])
            sql = _STAGE_BY_THREAD.format(marks=",".join("?" * len(chunk)))
            for thread_id, stage in self._query(sql, chunk):
                if thread_id and stage:
                    found[thread_id] = stage
        return found

    # -- internals ---------------------------------------------------------
    def _query(self, sql: str, params: tuple[str, ...]) -> list[tuple[str, ...]]:
        if not self.available:
            return []
        assert self.path is not None  # `available` guaranteed it
        try:
            connection = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        except sqlite3.Error as exc:
            # Another project's file. Unreadable is a degradation, never fatal:
            # the verdict becomes UNCONFIRMED, which is the honest answer.
            logger.warning("provisioning store at %s is unreadable: %s", self.path, exc)
            return []
        try:
            with connection:
                return [
                    tuple(str(value or "") for value in row)
                    for row in connection.execute(sql, params)
                ]
        except sqlite3.Error as exc:
            logger.warning("provisioning store query failed: %s", exc)
            return []
        finally:
            connection.close()
