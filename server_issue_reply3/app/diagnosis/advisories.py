"""Known problems on our side, keyed by environment and endpoint.

Separate from the documentation registry on purpose. The registry says what an
endpoint *should* do and is regenerated from published docs; this says what is
broken today, is edited by hand, and is expected to be short-lived.

Two sources feed it, and each has its own rule so one outage never reaches a
partner twice. ``config/service_advisories.json`` is the hand-edited half --
somebody looked at the service this week -- and stamps ``BUSINESS_RULE``.
``config/service_advisories.json`` is the only source of these. The Integration Guide
contributed a second, derived half until 2026-09-21; that layer is gone, and the
remaining text below describes the hand-edited file alone. What it used to add was
Working / Not-working table and its ISSUES section, stamps ``GUIDE``, and holds
in both environments: an upstream provider that is down is down for UAT traffic
too, and splitting that per environment would invent a distinction the document
does not make.

An advisory carrying ``our_end`` means the partner cannot fix it by changing
anything in their request. That distinction drives policy: standing rule is that
we never send an automated reply where the problem or the fix is ours, because
such a reply either implies work was done that nobody did, or tells the partner
to retry something that will fail again -- both false, and both carrying the
authority of a support answer.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from app.domain.enums import RuleAuthority
from app.domain.errors import ConfigurationError

DEFAULT_PATH = Path("config/service_advisories.json")


@dataclass(frozen=True, slots=True)
class Advisory:
    endpoint_path: str
    summary: str
    our_end: bool = True
    since: str = ""
    reference: str = ""
    #: Which document this came from. `BUSINESS_RULE` for the hand-edited file
    #: -- somebody's judgement about today, written down nowhere else -- and
    #: `GUIDE` for an entry derived from the Integration Guide's own
    #: Working / Not-working table. Two rules read this registry and each owns
    #: one source, so a partner never receives the same outage twice under two
    #: rule ids.
    source: RuleAuthority = RuleAuthority.BUSINESS_RULE
    #: Where the partner should test instead while staging is down. Production,
    #: in practice -- so the wording is taken verbatim from what the team
    #: already sends, and it names the Integration Guide rather than inventing
    #: an endpoint.
    fallback_name: str = ""
    fallback_method: str = ""
    fallback_url: str = ""
    fallback_note: str = ""
    #: Where the fallback endpoint is written down. Defaults to the Integration
    #: Guide because that is where the first one came from -- but the Guide
    #: documents 27 verification APIs and not every advised endpoint is one of
    #: them, and a reply naming a document that does not carry the endpoint is
    #: a false citation. Mobile/OTP Verification is the case that forced it.
    fallback_reference: str = "our API documentation"
    #: The whole command, hand-written in the config and reviewed by a person.
    #: `fallback_url` alone leaves the partner to assemble the headers, and this
    #: file is the hand-edited half of the registry -- a command a human wrote
    #: and a test validates is better than one this project assembles from a
    #: profile it cannot reach for a per-partner production credential.
    fallback_curl: str = ""

    @property
    def has_fallback(self) -> bool:
        return bool(self.fallback_url and self.fallback_method)


class AdvisoryRegistry:
    def __init__(
        self,
        by_environment: dict[str, dict[str, Advisory]],
        every_environment: dict[str, Advisory] | None = None,
    ) -> None:
        self._by_environment = by_environment
        #: Advisories that hold in **both** environments. The Guide's
        #: availability table is about the upstream provider behind an
        #: endpoint, and an upstream that is down is down for UAT traffic too;
        #: splitting it per environment would be inventing a distinction the
        #: document does not make.
        self._every_environment = every_environment or {}

    @classmethod
    def empty(cls) -> AdvisoryRegistry:
        return cls({})

    @classmethod
    def load(cls, path: Path | str = DEFAULT_PATH) -> AdvisoryRegistry:
        # One file now. The Integration Guide contributed a second, derived
        # half until 2026-09-21, when the MCP bundle became the only source of
        # truth and the Guide layer was removed -- so every advisory here is
        # hand-edited, and there is no longer a snapshot that could disagree.
        parsed: dict[str, dict[str, Advisory]] = {}
        target = Path(path)
        if not target.exists():
            return cls(parsed)
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            # Loud, not silent: a malformed file that quietly became "no
            # advisories" would let us tell partners to retry a dead endpoint.
            raise ConfigurationError(f"{target} is not valid JSON: {exc}") from exc

        for environment, entries in raw.items():
            if environment.startswith("_") or not isinstance(entries, dict):
                continue
            parsed[environment] = {
                _normalise(path_key): Advisory(
                    endpoint_path=_normalise(path_key),
                    summary=entry.get("summary", ""),
                    our_end=bool(entry.get("our_end", True)),
                    since=str(entry.get("since", "")),
                    reference=str(entry.get("reference", "")),
                    fallback_name=str(entry.get("fallback_name", "")),
                    fallback_method=str(entry.get("fallback_method", "")).upper(),
                    fallback_url=str(entry.get("fallback_url", "")),
                    fallback_note=str(entry.get("fallback_note", "")),
                    fallback_reference=str(
                        entry.get("fallback_reference", "our API documentation")
                    )
                    or "our API documentation",
                    fallback_curl=str(entry.get("fallback_curl", "")),
                )
                for path_key, entry in entries.items()
                if isinstance(entry, dict) and entry.get("summary")
            }
        return cls(parsed)

    def for_endpoint(self, environment: str, endpoint_path: str | None) -> Advisory | None:
        if not endpoint_path:
            return None
        key = _normalise(endpoint_path)
        found = self._by_environment.get(environment, {}).get(key)
        return found if found is not None else self._every_environment.get(key)

    def __len__(self) -> int:
        # Distinct advisories, not index entries: a Guide advisory is filed
        # under both the current and the previous path, and `/health` printing
        # twice the real number is a count that stops being read.
        return sum(len(entries) for entries in self._by_environment.values()) + len(
            {advisory.endpoint_path for advisory in self._every_environment.values()}
        )


def _normalise(path: str) -> str:
    path = path.strip().lower()
    if not path.startswith("/"):
        path = f"/{path}"
    return path.rstrip("/") or "/"
