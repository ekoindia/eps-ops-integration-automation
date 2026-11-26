"""Where per-partner production credentials come from.

The abstraction is the point. Today the only implementation reads a local file;
the credentials really live in MySQL behind two SSH hops, and in 3scale, neither
of which this project reaches yet. Putting the seam here means the rules, the
tests and the golden cases are written once against
:class:`PartnerCredentialRepository` and do not change when the MySQL adapter
lands behind it.

**No raw SQL, and no credential lookup, ever reaches a rule.** A rule receives an
already-resolved :class:`~app.partners.models.PartnerCredentials` on the context.
That is what lets the entire production rule set be tested with no database, no
network and no secret present.
"""

from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from pathlib import Path

from app.config.masking import Secret, register_secret
from app.domain.errors import ConfigurationError
from app.partners.models import PartnerCredentials, PartnerIdentity

logger = logging.getLogger(__name__)


class PartnerCredentialRepository(ABC):
    """Look up a partner, by whichever identifier the ticket actually carried.

    Every method returns a *tuple* of matches rather than one, because "more
    than one partner matches" is a real outcome that must reach the caller
    intact. A repository that returned the first match would decide, silently,
    something only a human should decide.
    """

    @abstractmethod
    def by_csp_code(self, csp_code: str) -> tuple[PartnerIdentity, ...]: ...

    @abstractmethod
    def by_initiator_id(self, initiator_id: str) -> tuple[PartnerIdentity, ...]: ...

    @abstractmethod
    def credentials_for(self, identity: PartnerIdentity) -> PartnerCredentials: ...

    def close(self) -> None:
        """Release anything held open. A no-op for every store but the database one.

        On the ABC rather than only on the implementation that needs it, so the
        pipeline can close whatever it was given without asking what it is.
        """


class NullPartnerRepository(PartnerCredentialRepository):
    """Knows nobody. The default when no store is configured.

    Not an error state: with this in place a production ticket still gets a full
    URL, method, header, payload and response diagnosis, and its credential
    checks report "could not verify" rather than a guess. That is a useful reply,
    and it is what the pipeline does on a machine with no partner store.
    """

    def by_csp_code(self, csp_code: str) -> tuple[PartnerIdentity, ...]:
        return ()

    def by_initiator_id(self, initiator_id: str) -> tuple[PartnerIdentity, ...]:
        return ()

    def credentials_for(self, identity: PartnerIdentity) -> PartnerCredentials:
        return PartnerCredentials()


class LocalFilePartnerRepository(PartnerCredentialRepository):
    """A hand-maintained JSON store, gitignored, under ``data/``.

    Shape -- a list, not a mapping, because ``initiator_id`` is not unique and a
    mapping keyed on it would silently drop a collision, which is the one thing
    the ``MULTIPLE_PARTNERS_MATCHED`` outcome exists to surface::

        [
          {
            "csp_code": "24450001",
            "display_name": "EXAMPLE SERVICES",
            "service_provider": "123456",
            "initiator_id": "9999999999",
            "access_key": "<the Authenticator Key, a UUID>",
            "developer_key_fingerprint": "a1b2c3d4e5f60718"
          }
        ]

    ``access_key`` is the Authenticator Key and is the only secret in the file.
    It is registered with the log redactor on load, so it cannot reach a log line
    even through an unexpected exception message. Supplying
    ``developer_key_fingerprint`` here is optional -- the provisioning store
    supplies it for partners this pipeline provisioned.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._identities: tuple[PartnerIdentity, ...] = ()
        self._credentials: dict[str, PartnerCredentials] = {}
        self._load()

    # -- lookups -----------------------------------------------------------
    def by_csp_code(self, csp_code: str) -> tuple[PartnerIdentity, ...]:
        wanted = csp_code.strip().upper()
        return tuple(i for i in self._identities if i.csp_code.upper() == wanted)

    def by_initiator_id(self, initiator_id: str) -> tuple[PartnerIdentity, ...]:
        wanted = _digits(initiator_id)
        if not wanted:
            return ()
        return tuple(
            i
            for i in self._identities
            if _digits(self._credentials[i.csp_code].initiator_id) == wanted
        )

    def credentials_for(self, identity: PartnerIdentity) -> PartnerCredentials:
        return self._credentials.get(identity.csp_code, PartnerCredentials())

    # -- loading -----------------------------------------------------------
    def _load(self) -> None:
        if not self.path.exists():
            # An absent store is "we know nobody", not a crash. The rules
            # already say UNCONFIRMED for an unverifiable credential.
            logger.info("no partner store at %s; credentials cannot be verified", self.path)
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigurationError(f"partner store at {self.path} is unreadable: {exc}") from exc
        if not isinstance(raw, list):
            raise ConfigurationError(
                f"partner store at {self.path} must be a JSON list of partner objects, "
                f"got {type(raw).__name__}"
            )

        identities: list[PartnerIdentity] = []
        for index, entry in enumerate(raw):
            if not isinstance(entry, dict):
                raise ConfigurationError(
                    f"partner store entry {index} is {type(entry).__name__}, not an object"
                )
            code = str(entry.get("csp_code", "")).strip()
            if not code:
                raise ConfigurationError(f"partner store entry {index} has no csp_code")
            if code in self._credentials:
                # The CSP code is the identity key everywhere else in this
                # system, so two rows sharing one is a broken file rather than
                # an ambiguity to report at diagnosis time.
                raise ConfigurationError(
                    f"partner store has two entries for csp_code {code!r}"
                )

            access_key = Secret(str(entry.get("access_key", "")).strip())
            register_secret(access_key)

            identities.append(
                PartnerIdentity(
                    csp_code=code,
                    display_name=str(entry.get("display_name", "")).strip(),
                    service_provider=str(entry.get("service_provider", "")).strip(),
                )
            )
            # Optional, and absent from every entry unless an operator added it
            # deliberately -- see PartnerCredentials.developer_key.
            developer_key = Secret(str(entry.get("developer_key", "")).strip())
            register_secret(developer_key)

            # Not a secret and not a hash: `443a5…8622`, the visible ends of the
            # Developer Key. The one thing that can judge a partner's *redacted*
            # key, and the operator's answer where the provisioning ledger has no
            # row for that partner.
            developer_key_edges = str(entry.get("developer_key_edges", "")).strip()

            self._credentials[code] = PartnerCredentials(
                initiator_id=str(entry.get("initiator_id", "")).strip(),
                access_key=access_key,
                developer_key_fingerprint=str(
                    entry.get("developer_key_fingerprint", "")
                ).strip().lower(),
                developer_key=developer_key,
                developer_key_edges=developer_key_edges,
            )
        self._identities = tuple(identities)
        logger.info("loaded %d partners from %s", len(self._identities), self.path)


def _digits(value: str) -> str:
    """An initiator ID compared without its formatting.

    Partners write the same mobile number as ``9999999999``, ``+919999999999``
    and ``99999 99999``. Comparing the digits, with an optional country code
    dropped, is what stops a correctly-supplied identifier reading as a
    mismatch -- the same normalisation ``server_creds_share``'s redactor already
    assumes when it matches a labelled number.
    """
    digits = "".join(ch for ch in value if ch.isdigit())
    if len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    return digits
