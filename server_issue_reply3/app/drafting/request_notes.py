"""What a composed answer says about the partner's own request (added 2026-10-12).

The first live composed answers (2026-10-12, Web Horizon) were true but thin:
every line was a verified doc quote, yet none of them said what was plainly
wrong with the request in the mail. Claude saw it -- its staff summary noted
the production host -- but since 2026-10-11 Claude writes no sentence a partner
reads. So these notes are ours: fixed templates filled from the partner's URL,
the partner's own words and the pinned bundle. No model.

* `address_note`: the mail calls a production address "staging"/"UAT", or the
  other way round. A partner testing UAT against production gets production's
  answers to UAT credentials, which looks exactly like "the API is not
  responding".
* `path_note`: the request calls a path that is not the documented one for the
  endpoint answered -- typically an old ``/v2/`` path. Stated as "the documented
  path is", never "your path is wrong": production still serves some older
  versions (`UrlApiVersionRule`), and `path_aliases` deliberately never tells a
  partner a path is dead.
* `relevant`: a general doc unit (FAQ or topic) is only quoted when the mail is
  about what it says. A quote from the right page can still be beside the point
  ("Self-serve credentials available immediately on signup" to a partner whose
  call returns nothing).

Pure: no I/O, no clock.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urlsplit

from app.apidocs.models import EndpointSpec
from app.config.environments import EnvironmentProfile
from app.drafting.doc_units import Unit, normalise

_STAGING_WORDS = re.compile(r"\b(?:staging|uat|sandbox|test(?:ing)? environment)\b", re.IGNORECASE)
_URL = re.compile(r"(?:https?://)?[\w.-]+\.eko\.in\S*", re.IGNORECASE)
_PRODUCTION_WORDS = re.compile(r"\b(?:production|prod|live)\b", re.IGNORECASE)

#: A topic is about these things; the mail must be too before it is quoted.
#: Keys are the bundle's topic keys. Missing keys fall back to `_TERMS`.
_TOPIC_SIGNALS: dict[str, re.Pattern[str]] = {
    "auth": re.compile(
        r"\b(?:401|403|forbidden|unauthori[sz]ed|authenticat\w*|secret[ -_]?key|timestamp"
        r"|signature|developer[ _]?key|epoch)\b",
        re.IGNORECASE,
    ),
    "security": re.compile(
        r"\b(?:ip|whitelist\w*|ssl|tls|certificate|secret[ -_]?key|developer[ _]?key)\b",
        re.IGNORECASE,
    ),
    "errors": re.compile(r"\b(?:[45]\d\d|status(?: code)?|error code)\b", re.IGNORECASE),
}

#: Words that carry meaning in this domain. A FAQ or a topic without its own
#: signal is relevant when its quote and the mail share one of them.
_TERMS = re.compile(
    r"\b(?:credential\w*|keys?|staging|uat|production|live|sandbox|ip|whitelist\w*|"
    r"pric\w+|charge\w*|commission\w*|rate[ -]limit\w*|timeout\w*|signup|sign[ -]up|"
    r"onboard\w*|kyc|ekyc|aadhaar|pan|bbps|aeps|dmt|biometric|otp|settlement\w*|"
    r"refund\w*|callback\w*|webhook\w*|[45]\d\d)\b",
    re.IGNORECASE,
)


# -- the address ---------------------------------------------------------------
def address_note(
    url: str,
    partner_text: str,
    *,
    staging: EnvironmentProfile,
    production: EnvironmentProfile,
) -> str:
    """A sentence naming what the address really is, or ``""``.

    Only when the partner's own label sits next to the address -- on the same
    line or the line before ("Staging Endpoint:" above the URL). A mail that
    says "staging" somewhere and pastes a production URL elsewhere may be
    describing two different things.
    """
    host = (urlsplit(url).hostname or "").lower() if url else ""
    if host and host == production.base_host.lower():
        actual, other = production, staging
        actual_label, other_label = "production", "UAT (staging)"
        claimed, true_words = _STAGING_WORDS, _PRODUCTION_WORDS
    elif host and host == staging.base_host.lower():
        actual, other = staging, production
        actual_label, other_label = "UAT (staging)", "production"
        claimed, true_words = _PRODUCTION_WORDS, _STAGING_WORDS
    else:
        return ""

    lines = partner_text.splitlines()
    labelled = any(
        claimed.search(near) and not true_words.search(near)
        for index, line in enumerate(lines)
        if host in line.lower()
        # The address itself is not a label: staging.eko.in says "staging".
        for near in (_URL.sub(" ", " ".join(lines[max(0, index - 1) : index + 1])),)
    )
    if not labelled:
        return ""
    sentence = (
        f"The address in your mail, {base_url(actual)}, is our {actual_label} server, not "
        f"{other_label}. {other_label[0].upper()}{other_label[1:]} requests go to "
        f"{base_url(other)}, with your {other_label} credentials."
    )
    return sentence


def base_url(profile: EnvironmentProfile) -> str:
    # Business rule `staging_base_port`: UAT is named without :25004, as in the cURL.
    return profile.base_url().replace("staging.eko.in:25004", "staging.eko.in")


# -- the path ------------------------------------------------------------------
def path_note(
    url: str,
    spec: EndpointSpec,
    documented: Iterable[EndpointSpec],
    *,
    staging: EnvironmentProfile,
    production: EnvironmentProfile,
) -> str:
    """A sentence naming the documented path, when the request calls another one.

    Silent when the path is any documented endpoint's -- the answered one, or
    another API the partner really called -- and when it is an older version of
    a *different* endpoint. It speaks only for an older version of this
    endpoint's path, or a path no documented endpoint has (a retired one).
    """
    path = _path_of(url)
    # A path with no version prefix is a partner's shorthand, not a different path.
    version = _VERSION_PREFIX.match(path)
    if not version or not spec.path:
        return ""
    rest = path[version.end() :] or "/"
    prefixes = {p.version_prefix.rstrip("/").lower() for p in (production, staging)}
    for other in documented:
        if not other.path or not _template(other.path).fullmatch(rest):
            continue
        if other.slug != spec.slug or version.group(0).lower() in prefixes:
            return ""
        break
    on_staging = (urlsplit(url).hostname or "").lower() == staging.base_host.lower()
    shown = (staging if on_staging else production).version_prefix.rstrip("/") + spec.path
    name = spec.name or spec.slug
    return (
        f"Your request calls {path}. The current documented path for {name} is {shown}, "
        "as in the sample request below."
    )


_VERSION_PREFIX = re.compile(r"^/[A-Za-z][A-Za-z0-9_-]*/v\d+(?=/)", re.IGNORECASE)


def _path_of(url: str) -> str:
    if not url:
        return ""
    raw = url if "://" in url else ("https://x" + url if url.startswith("/") else "")
    return urlsplit(raw).path.rstrip("/") if raw else ""


def _template(path: str) -> re.Pattern[str]:
    escaped = re.escape(path.rstrip("/"))
    return re.compile(re.sub(r"\\\{[^}]*\\\}", "[^/]+", escaped), re.IGNORECASE)


# -- relevance -----------------------------------------------------------------
def relevant(unit: Unit, quote: str, partner_text: str) -> bool:
    """Whether a verified quote is about what the mail is about.

    An endpoint's own units (and its recipe steps) are always relevant: the
    send gate has already proven the endpoint is the one the mail is about.
    """
    if unit.kind not in ("faq", "topic"):
        return True
    if unit.kind == "topic" and (signal := _TOPIC_SIGNALS.get(unit.label)) is not None:
        return bool(signal.search(partner_text))
    mail = {normalise(t) for t in _TERMS.findall(partner_text)}
    said = {normalise(t) for t in _TERMS.findall(quote)}
    return bool(mail & said)
