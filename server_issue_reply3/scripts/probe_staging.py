#!/usr/bin/env python3
"""Probe staging endpoints and report which are not working.

Sends each documented endpoint its own documented sample request, with the
fixed staging credentials, and classifies the response.

**What "working" means here.** A business rejection is a working endpoint: if
staging answers with a proper EPS envelope saying "PAN not found", the service
is up and our sample data was simply not real. An endpoint is only reported as
broken when it fails to behave like an API at all -- an HTML error page, a 404,
a 5xx, or no response.

**Safety.** Only non-transactional endpoints are probed by default. Nothing here
moves money, creates an account, or sends an SMS; those are listed as skipped
rather than called, because a probe that quietly triggers a real transaction in
a shared environment is a far worse outcome than an incomplete report.

    python scripts/probe_staging.py                 # verification endpoints
    python scripts/probe_staging.py --category util
    python scripts/probe_staging.py --json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.apidocs.registry import EndpointRegistry
from app.config.environments import FORM_ENCODED, JSON
from app.config.settings import Settings
from app.domain.enums import SideEffect
from app.execution.policy import load as load_execution_policy
from app.net import headers as net_headers

#: What this survey may touch is `config/execution_policy.json`'s to say -- the
#: same reviewed file the pipeline's own calls obey -- not a list kept here.
#: This script used to carry its own seven paths plus `/admin/`, a second
#: source of truth that silently let a new side-effecting endpoint through.
POLICY = load_execution_policy(Path(__file__).resolve().parents[1] / "config" / "execution_policy.json")


def survey_skip_reason(spec, policy=POLICY) -> str | None:
    """Why the survey must not call ``spec``, or ``None`` when it may.

    Only ``side_effect: NONE``. That includes CHARGED read-only verifications,
    which are what this owner-run staging survey exists to check (it spends a
    UAT fee, by design) -- and excludes everything that sends an OTP or SMS,
    creates a record, moves money, or has not been classified. An endpoint the
    policy does not list is skipped too: unknown is never safe.
    """
    entry = policy.entry_for(spec.method, spec.path)
    if entry is None:
        return "not in the execution policy"
    if entry.side_effect is not SideEffect.NONE:
        return f"has real-world side effects ({entry.side_effect.lower()})"
    return None

WORKING = "working"
DEGRADED = "DEGRADED"
BROKEN = "BROKEN"
SKIPPED = "skipped"

#: HTTP 200 is not the bar. These replies mean the endpoint is reachable but
#: unusable for evaluation -- the upstream provider is failing, or staging is
#: returning a vendor sandbox placeholder instead of realistic data. A partner
#: cannot test against either, which is what "not working" means to them.
_DEGRADED_MARKERS = (
    "technical difficulties",
    "something went wrong",
    "try after some time",
    "try again after some time",
    "unable to process",
    "test environment",
    "test data",
    "service unavailable",
    "internal error",
)


@dataclass
class Probe:
    slug: str
    name: str
    method: str
    path: str
    verdict: str
    detail: str
    http_status: int | None = None


def build_body(spec, settings: Settings) -> dict:
    """The documented sample request, with staging credentials filled in."""
    body = dict(spec.sample_request or ())
    for param in spec.params:
        if param.name not in body and param.example is not None:
            body[param.name] = param.example
    body["initiator_id"] = settings.staging_credentials["initiator_id"].reveal()
    if any(p.name == "user_code" for p in spec.params):
        body["user_code"] = settings.staging_credentials["user_code"].reveal()
    return body


def _encode_body(body: dict, content_type: str) -> bytes:
    """Pack the sample request the way the caller asked for.

    Q2 exists because this probe only ever spoke JSON, so staging's answer to a
    form-encoded body was never observed and the staging profile ships the
    conservative reading. Sending the same body both ways is the experiment.
    """
    if content_type == FORM_ENCODED:
        # `doseq` so a list-valued example becomes repeated keys rather than
        # the repr of a Python list.
        return urllib.parse.urlencode(body, doseq=True).encode()
    return json.dumps(body).encode()


def classify(status: int | None, raw: bytes, error: str | None) -> tuple[str, str]:
    if error:
        return BROKEN, error
    text = raw.decode("utf-8", errors="replace").strip()
    lowered = text[:200].lower()

    if "<html" in lowered or "<!doctype" in lowered:
        # A servlet error page rather than an API response.
        return BROKEN, f"HTTP {status}: returned an HTML error page, not an API response"
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return BROKEN, f"HTTP {status}: response is not JSON ({text[:80]!r})"

    if isinstance(payload, dict) and (
        "status" in payload or "response_status_id" in payload or "message" in payload
    ):
        message = str(payload.get("message", ""))[:110]
        if status and status >= 500:
            return BROKEN, f"HTTP {status}: {message}"
        lowered_message = message.lower()
        if any(marker in lowered_message for marker in _DEGRADED_MARKERS):
            return DEGRADED, message
        return WORKING, message or "responded"
    if status == 404:
        return BROKEN, "HTTP 404: endpoint not found on staging"
    if status and status >= 500:
        return BROKEN, f"HTTP {status}: server error"
    return BROKEN, f"HTTP {status}: unrecognised response shape"


def probe(
    spec,
    settings: Settings,
    base: str,
    timeout: int,
    context=None,
    content_type: str = JSON,
) -> Probe:
    common = {"slug": spec.slug, "name": spec.name, "method": spec.method,
              "path": spec.path}
    if (reason := survey_skip_reason(spec)) is not None:
        return Probe(**common, verdict=SKIPPED, detail=reason)
    if "{" in spec.path:
        # Requesting the literal "/bank/{bank_code}" returns 404 and would be
        # reported as a broken endpoint. It is untested, which is a different
        # thing, and saying so is the only honest option.
        return Probe(
            **common, verdict=SKIPPED, detail="needs a path parameter — not probed"
        )

    creds = settings.staging_credentials
    request = urllib.request.Request(
        f"{base}{spec.path}",
        data=(
            _encode_body(build_body(spec, settings), content_type)
            if spec.method != "GET"
            else None
        ),
        method=spec.method,
        headers=net_headers(**{
            "developer_key": creds["developer_key"].reveal(),
            "secret-key": creds["secret_key"].reveal(),
            "secret-key-timestamp": creds["secret_key_timestamp"].reveal(),
            "content-type": content_type,
        }),
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            verdict, detail = classify(response.status, response.read(), None)
            return Probe(**common, verdict=verdict, detail=detail, http_status=response.status)
    except urllib.error.HTTPError as exc:
        verdict, detail = classify(exc.code, exc.read(), None)
        return Probe(**common, verdict=verdict, detail=detail, http_status=exc.code)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        # The type alone ("URLError") hides whether this was a refused
        # connection, a timeout or an expired certificate -- and that
        # distinction is the whole answer.
        return Probe(**common, verdict=BROKEN, detail=f"no response: {reason}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--category", default="verification")
    parser.add_argument("--timeout", type=int, default=20)
    parser.add_argument("--delay", type=float, default=0.3)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="skip TLS verification, to tell a certificate problem apart from a "
        "broken endpoint. Diagnostic only -- never for real traffic",
    )
    parser.add_argument("--env", default=".env")
    parser.add_argument(
        "--content-type",
        choices=("json", "form"),
        default="json",
        help="how to pack the request body. `form` answers Q2: whether staging "
        "accepts application/x-www-form-urlencoded, which production does",
    )
    parser.add_argument(
        "--path",
        action="append",
        default=[],
        help="probe these exact paths instead of a whole category. Repeatable",
    )
    args = parser.parse_args()

    settings = Settings.load(args.env)
    registry = EndpointRegistry.load(settings.bundle_path)
    base = settings.staging_profile().base_url()

    tls = None
    if args.insecure:
        import ssl

        tls = ssl._create_unverified_context()
        # stderr, not stdout: --json output must stay machine-readable.
        print("TLS verification disabled — diagnostic run only.", file=sys.stderr)

    content_type = FORM_ENCODED if args.content_type == "form" else JSON
    if args.path:
        wanted = set(args.path)
        specs = [s for s in registry._endpoints if s.path in wanted]
        missing = wanted - {s.path for s in specs}
        if missing:
            print(f"not in the bundle: {', '.join(sorted(missing))}\n")
    else:
        specs = [
            s
            for s in registry._endpoints
            if s.slug and _category(registry, s) == args.category
        ]
    if not args.json:
        print(f"Content-Type: {content_type}\n")
    results: list[Probe] = []
    for index, spec in enumerate(sorted(specs, key=lambda s: s.path), start=1):
        result = probe(spec, settings, base, args.timeout, tls, content_type)
        results.append(result)
        if not args.json:
            print(f"  [{result.verdict:<7}] {result.method:<5} {result.path:<44} {result.detail}",
                  flush=True)
        time.sleep(args.delay)

    if args.json:
        print(json.dumps([r.__dict__ for r in results], indent=2))
        return 0

    broken = [r for r in results if r.verdict == BROKEN]
    degraded = [r for r in results if r.verdict == DEGRADED]
    print(f"\n{len(broken) + len(degraded)} of {len(results)} probed endpoints are not "
          f"usable on staging ({len(broken)} down, {len(degraded)} degraded).\n")
    if broken:
        print("DOWN — the endpoint does not respond as an API:")
        for r in broken:
            print(f"  - {r.name} ({r.method} {r.path}) — {r.detail}")
    if degraded:
        print("\nDEGRADED — reachable, but cannot be used for evaluation:")
        for r in degraded:
            print(f"  - {r.name} ({r.method} {r.path}) — {r.detail}")
    skipped = [r for r in results if r.verdict == SKIPPED]
    if skipped:
        print(f"\nNot probed ({len(skipped)}, real-world side effects): "
              + ", ".join(r.path for r in skipped))
    return 0


def _category(registry, spec) -> str:
    return getattr(spec, "category", "")


if __name__ == "__main__":
    raise SystemExit(main())
