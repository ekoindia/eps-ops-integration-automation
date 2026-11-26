"""The seam between the pipeline and the browser.

Defined before the implementation exists, deliberately.  The pipeline can then be written, tested,
and dry-run in full today, with a fake standing in for the portal -- and when the real Page Objects
land they slot in behind this protocol without the orchestration changing.

The two methods are split along the line that matters: ``provision`` may *write* to the live
tenant, ``harvest_user_key`` never does.  That is why a resume can safely re-run the second one
(the User Key is never persisted, so re-reading it is the only way back) while the first is gated
behind ``Config.require_account_creation()``.
"""

from __future__ import annotations

from typing import Protocol

from ..models import DerivedIdentity, ProvisionedAccount


class ProvisioningPort(Protocol):
    """What the pipeline needs from 3scale."""

    def provision(
        self,
        identity: DerivedIdentity,
        credential_email: str,
        *,
        csp_code: str,
    ) -> ProvisionedAccount:
        """Find or create the account, and return it with its application.

        MUST search the accounts listing first and reuse an existing account rather than creating
        a second one (INV-2).  ``ProvisionedAccount.created`` records which path was taken.
        """
        ...

    def accept_application(self, account: ProvisionedAccount, *, csp_code: str) -> None:
        """Accept a Pending application.  A no-op if it is already live (idempotent)."""
        ...

    def whitelist_ips(
        self,
        account: ProvisionedAccount,
        ips: tuple[str, ...],
        *,
        csp_code: str,
    ) -> None:
        """Register the partner's Indian IPs on the application.  A no-op for an empty tuple."""
        ...

    def harvest_user_key(self, account: ProvisionedAccount, *, csp_code: str) -> str:
        """Read the User Key.  Read-only, so a resume may call this again freely."""
        ...


class WhitelistPort(Protocol):
    """What the *standalone* whitelist path needs — and deliberately nothing more.

    A partner who had no IP ready at onboarding writes in weeks later asking for one to be added.
    Their account is already live, so this path must find it and add a Referrer Filter, and must
    never do anything else.

    **Creating an account is not refused here, it is unsayable.**  ``ProvisioningPort.provision``
    creates when it finds nothing, and reaching it from a whitelist request would burn a real CSP
    code on the live tenant under INV-2 — for a mail that never asked for an account.  A narrow
    protocol is the same device ``CorpusDraftPort`` uses for sending (INV-9): the dangerous
    operation is absent from the vocabulary rather than guarded inside it, so no future edit to
    this path can reach it by accident.

    ``find_account`` returns ``None`` rather than creating, and that ``None`` is an answer: a
    whitelist request naming a partner with no account is a human's problem.
    """

    def find_account(self, csp_code: str) -> ProvisionedAccount | None:
        """The existing account and its application, or ``None``.  Read-only; never creates."""
        ...

    def whitelist_on_request(
        self,
        account: ProvisionedAccount,
        ips: tuple[str, ...],
        *,
        csp_code: str,
    ) -> tuple[str, ...]:
        """Add each IP to the application's Referrer Filters.  Returns the ones actually added.

        Gated on ``Config.require_ip_whitelist()``.  The return value is what *changed*, so an IP
        already present comes back absent from it — that is a success worth recording distinctly,
        not a no-op to hide.
        """
        ...
